"""Highlight selection (lot D): candidates, context, dimensions, recipes, duplicates, shortlist, decisions, paging and evaluation.

Observation sets are written the way the index holds them (search tests); duplicate checks run FFmpeg on generated 4 s clips.
Expected values are worked by hand in the comments, never read back from the code under test.
"""

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cutbridge import analysis, clocks, highlights, index
from cutbridge.bridge import Bridge
from cutbridge.direction import Workspace
from cutbridge.schemas import ToolError

FFMPEG = shutil.which("ffmpeg")
HAVE_FFMPEG = bool(FFMPEG and shutil.which("ffprobe"))


def video(rate="25", variable=False):
    return {"stream": 0, "start": "0", "duration": "0", "rate": rate, "variable": variable, "frames": None, "width": 320, "height": 180,
            "par": "1/1", "rotation": 0, "display_width": 320, "display_height": 180}


def clock(duration, audio=True):
    return {"duration": str(duration), "start": "0", "video": video(),
            "audio": [{"stream": 0, "start": "0", "duration": str(duration), "sample_rate": 8000, "channels": 1}] if audio else [], "notes": []}


def shot(a, b, motion=0.2, luma=60.0, detail=2.0, flags=()):
    return {"kind": "shot", "start": a, "end": b, "stream": 0, "origin": "measured", "confidence": "high",
            "value": {"motion": motion, "motion_peak": motion, "detail": detail, "contrast": 30.0, "luma": luma, "luma_low": 10.0,
                      "luma_high": luma + 10, "saturation": 20.0, "palette": None, "frames": int((b - a) * 25), "cadence_seconds": 0.04,
                      "flags": list(flags)}}


def impact(at, strength=0.8, band="mid"):
    return {"kind": "transient", "start": at, "end": at + 0.005, "stream": 0, "origin": "measured", "confidence": "high",
            "value": {"band": band, "strength": strength, "window_strongest_db": -10.0}}


def sound(a, b, peak=-6.0):
    return {"kind": "sound", "start": a, "end": b, "stream": 0, "origin": "measured", "confidence": "high", "value": {"rms_db": peak - 6, "peak_db": peak}}


def speech(a, b, text):
    return {"kind": "speech", "start": a, "end": b, "stream": None, "origin": "user", "confidence": None, "value": {"text": text, "cue": 0}}


def silence(a, b):
    return {"kind": "silence", "start": a, "end": b, "stream": 0, "origin": "measured", "confidence": "high", "value": {"threshold_db": -50.0}}


def label(a, b, text, viewed=True, origin="agent"):
    return {"kind": "label", "start": a, "end": b, "stream": None, "origin": "agent", "confidence": "medium",
            "value": {"labels": [{"text": text, "origin": origin}], "description": "", "actions": [], "observer": "agent", "viewed": viewed}}


class HighlightTests(unittest.TestCase):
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
        self.media = self.root / "Media"
        self.media.mkdir()
        self.ws = self.root / "edit" / "direction"
        self.ws.mkdir(parents=True)
        self.bridge.call("cutbridge_direction", {"action": "init", "workspace": str(self.ws)})

    def bridge_ws(self):
        return Workspace(self.ws, self.bridge.home)

    def seed(self, specs):
        """specs: [(name, duration, observations, real_path_or_None)]. Sources, paths and observations as the index holds them; returns ids."""
        ids = []
        with index.open_index(self.bridge_ws(), create=True) as idx, idx.write() as conn:
            for number, (name, duration, observations, real) in enumerate(specs):
                sha = hashlib.sha256(name.encode()).hexdigest()
                sid = index.source_id(sha)
                conn.execute("INSERT INTO sources(id, sha256, bytes, duration, clock, replaced_by, hashed_utc) VALUES(?,?,?,?,?,NULL,?)",
                             (sid, sha, 1, str(duration), json.dumps(clock(duration)), "2026-01-01T00:00:00Z"))
                path = real or str(self.media / f"{name}.mov")
                conn.execute("INSERT INTO paths VALUES(?,?,?,?,?,?,1,'scan',1)", (str(path), sid, 1, "0", 0, number + 1))
                for at, obs in enumerate(observations):
                    index._insert_observation(conn, f"{sid}:{at}", sid, obs, "assembled", "test@1")
                ids.append(sid)
        return ids

    def call(self, action, request=None, **extra):
        request = dict(request or {})
        if action == "rank" and "recipe" not in request and "brief" not in request:
            request["recipe"] = "gaming@1"
        arguments = {"action": action, "workspace": str(self.ws), "request": request, **extra}
        return self.bridge.call("cutbridge_highlights", arguments)

    def rows(self, reply):
        return {row["id"]: row for row in reply["candidates"]}

    # D1 · labelled moments serve several briefs

    def test_one_labelled_interval_serves_three_briefs_and_a_forbidden_range_wins_over_a_pin(self):
        # A reveal (still after motion at 6 s), a joke (a spoken line at 12 s with a laugh label) and a reaction (a hit at 20 s, labelled).
        # The observations are written once and read by every brief; the user pins the reaction, and a forbidden range covers it.
        self.seed([("annotated", 30, [shot(0, 6, motion=3.0), shot(6, 30, motion=0.2), speech(12.0, 14.0, "Ça marche."), label(12.0, 14.0, "rire"),
                                      impact(20.0, 0.9), label(19.5, 21.0, "reaction")], None)])
        sid = index.source_id(hashlib.sha256(b"annotated").hexdigest())
        with index.open_index(self.bridge_ws()) as idx:
            before = sorted(row["id"] for row in idx.observations(source=sid))
        first = self.call("rank", {"recipe": "gaming@1"}, limit=50)
        reaction = next(row["id"] for row in first["candidates"] if row["anchor"] == 20.0)
        self.call("decide", {"candidate": reaction, "decision": "pin", "reason": "the user wants this hit", "by": "user"})
        forbidden = [{"source": sid, "start": 19.0, "end": 21.5}]
        for recipe in ("gaming@1", "cinematic@1", "vlog@1"):
            reply = self.call("rank", {"recipe": recipe, "forbidden": forbidden}, limit=50)
            self.assertNotIn(20.0, [row["anchor"] for row in reply["candidates"]])          # the pin does not bring it back
            excluded = [row for row in reply["excluded"] if row["anchor"] == 20.0]
            self.assertEqual([row["reason"] for row in excluded], ["inside a forbidden range"] * len(excluded))
            self.assertTrue(excluded)
            joke = next(row for row in reply["candidates"] if row["anchor"] == 12.0)
            cand = self.call("inspect", {"candidate": joke["id"]})["candidate"]
            self.assertIn("viewed label: rire", cand["reasons"])                               # provenance: the label is named in the reasons
            self.assertTrue(set(cand["observations"]) <= set(before))                          # and points at stored observations
        with index.open_index(self.bridge_ws()) as idx:
            self.assertEqual(sorted(row["id"] for row in idx.observations(source=sid)), before)   # three briefs wrote no observation

    # D2 · visual candidates

    def test_a_calm_reveal_stays_eligible_and_a_spin_is_not_first_in_a_cinematic_recipe(self):
        spin = [shot(0, 6, motion=0.3), shot(6, 12, motion=9.0, flags=("shaky",)), shot(12, 18, motion=0.2)]
        self.seed([("spin", 18, spin, None)])
        reply = self.call("rank", {"recipe": "cinematic@1"})
        by_anchor = {row["anchor"]: row for row in reply["candidates"]}
        self.assertEqual(sorted(by_anchor), [6.0, 12.0])        # motion change at 6 s, stable reveal after the movement at 12 s
        self.assertEqual(reply["candidates"][0]["anchor"], 12.0)  # the reveal leads: the spin has shake and a lower readability
        gaming = self.call("rank", {"recipe": "gaming@1"})
        self.assertEqual(gaming["candidates"][0]["anchor"], 12.0)  # a spin alone is never first, whatever the recipe
        heard = self.seed([("heard", 18, [*spin, impact(6.0, 0.9)], None)])
        gaming = self.call("rank", {"recipe": "gaming@1", "sources": heard})
        self.assertEqual(gaming["candidates"][0]["anchor"], 6.0)   # a hit heard in the same movement makes it lead: evidence, not shake

    def test_a_menu_like_still_with_fine_detail_is_penalised_when_the_evidence_supports_it(self):
        menu = [shot(0, 4, motion=0.2, detail=2.0), shot(4, 12, motion=0.0, detail=9.0, flags=("still",)), shot(12, 16, motion=0.2, detail=2.0),
                impact(6.0, 0.5)]
        plain = [shot(0, 4, motion=0.2, detail=2.0), shot(4, 12, motion=0.2, detail=9.0), shot(12, 16, motion=0.2, detail=2.0), impact(6.0, 0.5)]
        ids = self.seed([("menu", 16, menu, None), ("plain", 16, plain, None)])
        reply = self.call("rank", {"recipe": "vertical@1"}, limit=50)
        rows = {row["source"]: row for row in reply["candidates"]}
        self.assertIn("menu_like", rows[ids[0]]["flags"])                 # still, fine detail, long hold: static UI evidence
        self.assertNotIn("menu_like", rows[ids[1]]["flags"])              # the same detail while moving is not a menu
        self.assertLess(rows[ids[0]]["dimensions"]["readability"], rows[ids[1]]["dimensions"]["readability"])

    @unittest.skipUnless(HAVE_FFMPEG, "ffmpeg and ffprobe are required")
    def test_under_gaming_a_reveal_leads_a_shake_or_a_menu_never_does_and_a_freeze_is_not_penalised(self):
        # Real clips with known anchors (see CASES): reveal lifts at 10 s, shake 6 to 12 s, menu 8 to 14 s, freeze from 8 s for 2 s.
        cache = self.bridge.media_cache()
        ids = {}
        for name in ("reveal", "shake", "menu", "freeze"):
            path, _ = self.picture_clip(name)
            clk = analysis.clock(Path(path), cache)
            pictures = [analysis.analyse(Path(path), cache, clk, {**unit, "kind": "picture", "stream": 0}) for unit in analysis.windows(clk["duration"])]
            ids[name] = self.seed([(name, float(clocks.exact(clk["duration"])), analysis.assemble_shots(clk, pictures), path)])[0]
        rows = self.call("rank", {"recipe": "gaming@1", "sources": list(ids.values())}, limit=200)["candidates"]
        by_source = {name: [row for row in rows if row["source"] == sid] for name, sid in ids.items()}
        self.assertEqual(rows[0]["source"], ids["reveal"])                                      # the reveal leads
        self.assertTrue(by_source["shake"] and all("shaky" in row["flags"] for row in by_source["shake"]))
        reveal = next(row for row in by_source["reveal"] if abs(row["anchor"] - 10.0) <= 0.5)
        self.assertLess(max(row["dimensions"]["readability"] for row in by_source["shake"]), reveal["dimensions"]["readability"])
        self.assertTrue(any("menu_like" in row["flags"] for row in by_source["menu"]))            # static UI with fine detail: penalised as readability
        self.assertTrue(by_source["freeze"])
        self.assertTrue(all("menu_like" not in row["flags"] and "shaky" not in row["flags"] for row in by_source["freeze"]))

    # D3 · sound and speech candidates

    def test_a_quote_ends_at_a_phrase_boundary_and_an_unclassified_transient_stays_an_acoustic_cue(self):
        cases = [("pause", [speech(2.0, 3.0, "Ça marche"), silence(3.2, 4.0), shot(0, 20)], 3.2, []),
                 ("stop", [speech(2.0, 3.0, "Ça marche."), shot(0, 20)], 3.0, []),
                 ("open", [speech(2.0, 3.0, "Ça marche"), shot(0, 20)], 3.0, ["phrase_end_unknown"])]
        for name, observations, end, flags in cases:
            for obs in observations:
                obs.setdefault("origin", "user")
            self.seed([(name, 20, observations, None)])
        reply = self.call("rank", {"recipe": "vlog@1", "payoff_seconds": 0.5}, limit=50)
        ends, flagged = {}, {}
        for name, _observations, _end, _flags in cases:
            sid = index.source_id(hashlib.sha256(name.encode()).hexdigest())
            row = next(r for r in reply["candidates"] if r["source"] == sid)
            ends[name], flagged[name] = row["end"], row["flags"]
        self.assertEqual({name: round(ends[name], 3) for name in ends}, {"pause": 3.2, "stop": 3.0, "open": 3.0})
        self.assertIn("phrase_end_unknown", flagged["open"])   # no mark and no pause: the boundary is not known, so it is flagged
        impact_only = self.seed([("hit", 20, [impact(10.0), shot(0, 20)], None)])
        reply = self.call("rank", {"sources": impact_only}, limit=50)
        row = reply["candidates"][0]
        self.assertIsNone(row["dimensions"]["relevance"])      # no label: no semantic claim
        self.assertIsNone(row["dimensions"]["narrative"])      # no transcript: no quote judged
        self.assertIsNotNone(row["dimensions"]["intensity"])   # the impulse is an acoustic cue

    @unittest.skipUnless(HAVE_FFMPEG, "ffmpeg and ffprobe are required")
    def test_a_sound_that_starts_late_in_its_file_is_placed_by_its_stream_start_and_keeps_its_source(self):
        # A 0.1 s tone burst at 1.0 s of the audio's own time; the audio stream starts 1.5 s into the file (-itsoffset), so the hit is at 2.5 s.
        burst = "aevalsrc=exprs=if(lt(abs(t-1)\\,0.05)\\,sin(2*PI*1000*t)\\,0):s=44100:d=4"
        path = self.make_clip("late.mp4", ["-f", "lavfi", "-i", "testsrc2=size=320x180:rate=25:duration=4", "-itsoffset", "1.5",
                                           "-f", "lavfi", "-i", burst, "-map", "0:v", "-map", "1:a", "-c:v", "mpeg4", "-q:v", "2", "-c:a", "aac",
                                           "-shortest"])
        cache = self.bridge.media_cache()
        clk = analysis.clock(Path(path), cache)
        self.assertAlmostEqual(float(clocks.exact(clk["audio"][0]["start"])), 1.5, delta=0.1)   # the clock says where the sound starts
        units = [analysis.analyse(Path(path), cache, clk, {**unit, "kind": "sound", "stream": 0}) for unit in analysis.windows(clk["duration"])]
        transients = [obs for obs in analysis.assemble_sound(units) if obs["kind"] == "transient"]
        self.assertTrue(transients)
        hit = min(transients, key=lambda obs: abs(obs["start"] - 2.5))
        self.assertAlmostEqual(hit["start"], 2.5, delta=0.1)     # file time, not the 1.0 s of its own stream
        self.assertEqual(hit["stream"], 0)
        sid = self.seed([("late", 4, [shot(0, 4), *transients], None)])[0]
        found = self.call("rank", {"recipe": "gaming@1", "sources": [sid]}, limit=50)["candidates"]
        near = [row for row in found if abs(row["anchor"] - 2.5) <= 0.1]
        self.assertEqual(len(near), 1)
        self.assertEqual(near[0]["source"], sid)                 # the moment keeps its source
        self.assertTrue(any("band strength" in reason for reason in self.call("inspect", {"candidate": near[0]["id"]})["candidate"]["reasons"]))

    def test_a_level_change_inside_speech_is_a_vocal_candidate_with_its_own_measure(self):
        # The line starts at 9.0 s, so its anchor fuses only what lies within 1 s of it: the change at 10.6 s is its own moment inside the line.
        level = {"kind": "level_change", "start": 10.6, "end": 11.1, "stream": 0, "origin": "measured", "confidence": "high",
                 "value": {"change_db": 8.0, "before_db": -30.0, "after_db": -22.0}}
        sid = self.seed([("vocal", 20, [shot(0, 20), speech(9.0, 12.0, "Vraiment, c'est ça !"), level], None)])[0]
        rows = [row for row in self.call("rank", {"recipe": "vlog@1", "sources": [sid]}, limit=50)["candidates"] if abs(row["anchor"] - 10.6) <= 0.01]
        self.assertEqual(len(rows), 1)
        cand = self.call("inspect", {"candidate": rows[0]["id"]})["candidate"]
        self.assertTrue(any("level +8.0 dB" in reason for reason in cand["reasons"]))
        self.assertEqual(rows[0]["dimensions"]["narrative"], 1.0)              # the line is whole and ends on its mark: a quote that ends cleanly

    # D4 · fusion

    def test_detectors_of_one_impact_fuse_and_impacts_across_a_cut_survive(self):
        fused = [shot(0, 10.3, motion=0.2), shot(10.3, 20, motion=3.0), impact(10.0, 0.9), sound(0, 20, -3.0)]
        across = [shot(0, 20.2, motion=0.2), shot(20.2, 40, motion=0.2), impact(20.0, 0.8), impact(20.5, 0.8)]
        ids = self.seed([("fused", 20, fused, None), ("cut", 40, across, None)])
        reply = self.call("rank", {"sources": [ids[0]]}, limit=50)
        self.assertEqual(len(reply["candidates"]), 1)
        cand = self.call("inspect", {"candidate": reply["candidates"][0]["id"]})["candidate"]
        self.assertEqual(cand["anchor"], 10.0)
        self.assertTrue(any("impact" in reason for reason in cand["reasons"]) and any("motion" in reason for reason in cand["reasons"]))
        self.assertGreaterEqual(len(cand["observations"]), 2)  # evidence from both detectors
        reply = self.call("rank", {"sources": [ids[1]]}, limit=50)
        self.assertEqual(sorted(row["anchor"] for row in reply["candidates"]), [20.0, 20.5])  # two impacts, a cut between: both survive

    def test_two_impacts_0_6_s_apart_in_one_shot_are_two_moments_and_one_hit_seen_by_two_bands_is_one(self):
        apart = [shot(0, 20), impact(10.0, 0.9), impact(10.6, 0.8)]
        one_hit = [shot(0, 20), impact(10.0, 0.9, band="low"), impact(10.1, 0.5, band="high")]
        ids = self.seed([("apart", 20, apart, None), ("hit", 20, one_hit, None)])
        reply = self.call("rank", {"sources": [ids[0]]}, limit=50)
        self.assertEqual(sorted(row["anchor"] for row in reply["candidates"]), [10.0, 10.6])   # 0.6 s apart: two moments, same shot
        reply = self.call("rank", {"sources": [ids[1]]}, limit=50)
        self.assertEqual([row["anchor"] for row in reply["candidates"]], [10.0])              # 0.1 s apart: one hit, both bands in one candidate

    def test_an_impulse_before_a_sentence_keeps_the_sentence_and_a_later_reaction_is_its_own_moment(self):
        self.seed([("quote", 20, [shot(0, 20), impact(9.8, 0.9), speech(10.0, 12.0, "Ça marche."), silence(12.0, 16.0),
                                  label(13.5, 14.5, "laugh")], None)])
        reply = self.call("rank", {}, limit=50)
        self.assertEqual(sorted(row["anchor"] for row in reply["candidates"]), [9.8, 13.5, 16.0])  # impulse and its sentence: one moment;
        # reaction: another; the 4 s pause after the sentence ends at 16.0, where the sound resumes: a pause anchor of its own
        cid = next(row["id"] for row in reply["candidates"] if row["anchor"] == 9.8)
        cand = self.call("inspect", {"candidate": cid})["candidate"]
        self.assertEqual(cand["payoff"], [9.8, 12.8])                                        # 3 s payoff from the impulse, file seconds
        self.assertNotIn("speech_cut", cand["flags"])                                        # the sentence ends at 12.0, inside the payoff

    # D5 · context

    def test_context_stays_in_the_source_is_flagged_when_clipped_and_never_cuts_speech_mid_utterance(self):
        first = [shot(0, 30), impact(0.5)]
        cut_after = [shot(0, 10.2), shot(10.2, 30), impact(10.0)]
        interrupted = [shot(0, 10.0), shot(10.0, 30), speech(9.5, 11.5, "Je pense que"), impact(9.8)]
        ids = self.seed([("first", 30, first, None), ("cut", 30, cut_after, None), ("talk", 30, interrupted, None)])
        reply = self.call("rank", {}, limit=50)
        rows = {row["source"]: row for row in reply["candidates"]}
        self.assertEqual(rows[ids[0]]["start"], 0.0)                     # first second: no range before the source
        self.assertTrue(all(0 <= row["start"] < row["end"] <= 30 for row in reply["candidates"]))
        self.assertEqual(rows[ids[1]]["end"], 10.2)                       # payoff stops at the cut just after the impact
        flagged = self.call("inspect", {"candidate": rows[ids[1]]["id"]})["candidate"]["flags"]
        self.assertIn("payoff_clipped", flagged)
        talk = self.call("inspect", {"candidate": rows[ids[2]]["id"]})["candidate"]
        self.assertIn("speech_cut", talk["flags"])                        # the cue crosses the shot cut: flagged, not extended

    def test_a_flash_at_an_impact_is_part_of_the_moment_and_the_scenes_beside_it_bound_the_context(self):
        # Hand count: a 0.133 s bright shot at the hit is a flash. Setup reaches 4 s back to 8.0 and payoff 3 s on to 15.0.
        flash = [shot(0, 12, luma=60.0), shot(12.0, 12.133, luma=245.0, flags=("bright", "clipped_high")), shot(12.133, 30, luma=60.0), impact(12.0, 0.9)]
        # The hit 3 ms before its flash: the payoff passes the flash into the scene after it (19.997 + 3 s).
        before = [shot(0, 20.0, luma=60.0), shot(20.0, 20.133, luma=245.0, flags=("bright", "clipped_high")), shot(20.133, 40, luma=60.0),
                  impact(19.997, 0.9), impact(20.003, 0.5)]   # a second detector just after the flash cut is the same hit
        ids = self.seed([("flash", 30, flash, None), ("before", 40, before, None)])
        found = self.call("rank", {}, limit=50)["candidates"]
        self.assertEqual(sum(row["source"] == ids[1] for row in found), 1)
        rows = {row["source"]: row["id"] for row in found}
        cand = self.call("inspect", {"candidate": rows[ids[0]]})["candidate"]
        self.assertEqual((cand["start"], cand["end"]), (8.0, 15.0))
        self.assertEqual((cand["setup"], cand["payoff"]), ([8.0, 12.0], [12.0, 15.0]))
        self.assertFalse({"setup_clipped", "payoff_clipped"} & set(cand["flags"]))
        cand = self.call("inspect", {"candidate": rows[ids[1]]})["candidate"]
        self.assertAlmostEqual(cand["end"], 22.997, places=3)
        self.assertNotIn("payoff_clipped", cand["flags"])

    # D6 · dimensions

    def test_a_label_changes_only_relevance_and_emotion_and_a_missing_one_is_null(self):
        base = [shot(0, 20), impact(10.0), sound(0, 20, -3.0)]
        with_label = [shot(0, 20), impact(10.0), sound(0, 20, -3.0), label(8, 13, "rire", viewed=True)]
        self.seed([("plain", 20, base, None)])
        plain = self.rows(self.call("rank", {}, limit=50))
        second = self.seed([("labelled", 20, with_label, None)])
        labelled = self.rows(self.call("rank", {}, limit=50))
        a = next(iter(plain.values()))
        b = next(row for row in labelled.values() if row["source"] == second[0])
        self.assertIsNone(a["dimensions"]["relevance"])
        self.assertIsNone(a["dimensions"]["emotion"])          # missing is null, not zero
        self.assertEqual(b["dimensions"]["relevance"], 1.0)
        self.assertEqual(b["dimensions"]["emotion"], 1.0)
        impact_row = next(row for row in labelled.values() if row["source"] == second[0] and row["anchor"] == 10.0)
        self.assertEqual(impact_row["dimensions"]["readability"], a["dimensions"]["readability"])   # the picture is the same
        self.assertEqual(impact_row["dimensions"]["quality"], a["dimensions"]["quality"])
        self.assertEqual(impact_row["dimensions"]["narrative"], a["dimensions"]["narrative"])      # no transcript in either
        self.assertEqual(impact_row["dimensions"]["novelty"], 0.5)   # the label is a second candidate in the same shot: a legitimate change
        self.assertEqual(impact_row["dimensions"]["relevance"], 1.0)  # the label overlaps this candidate's range, so it describes it

    def test_the_absolute_intensity_is_stored_beside_the_pool_rank(self):
        # Intensity is the mean of the impact strength and the motion term (motion 0 counts 0): 0.9 gives 0.45 raw, 0.4 gives 0.2 raw.
        # Two candidates in the pool rank 0.75 and 0.25 (the midpoint rule), so the raw values are what keeps the two comparable.
        ids = self.seed([("hard", 20, [shot(0, 20, motion=0.0), impact(10.0, 0.9)], None), ("soft", 20, [shot(0, 20, motion=0.0), impact(10.0, 0.4)], None)])
        rows = {row["source"]: row for row in self.call("rank", {"recipe": "gaming@1"}, limit=50)["candidates"]}
        stored = {sid: self.call("inspect", {"candidate": rows[sid]["id"]})["candidate"] for sid in ids}
        self.assertEqual((stored[ids[0]]["intensity_raw"], stored[ids[1]]["intensity_raw"]), (0.45, 0.2))
        self.assertEqual((rows[ids[0]]["dimensions"]["intensity"], rows[ids[1]]["dimensions"]["intensity"]), (0.75, 0.25))

    # D7 · recipes

    def test_a_focus_only_or_a_sound_only_difference_moves_only_its_own_dimension(self):
        plain = [shot(0, 20, motion=0.2, detail=2.0), impact(10.0, 0.6)]
        focus = [shot(0, 20, motion=0.2, detail=9.0), impact(10.0, 0.6)]
        loud = [shot(0, 20, motion=0.2, detail=2.0), impact(10.0, 0.6), sound(0, 20, -3.0)]
        ids = self.seed([("plain", 20, plain, None), ("focus", 20, focus, None), ("loud", 20, loud, None)])
        reply = self.call("rank", {"recipe": "vlog@1", "sources": ids}, limit=50)
        rows = {row["source"]: row for row in reply["candidates"]}
        base, focused, loudened = rows[ids[0]], rows[ids[1]], rows[ids[2]]
        self.assertEqual(base["dimensions"], focused["dimensions"])                    # detail without a still hold moves no dimension
        self.assertEqual(base["flags"], focused["flags"])
        changed = {name for name in highlights.DIMENSIONS if base["dimensions"][name] != loudened["dimensions"][name]}
        self.assertEqual(changed, {"intensity"})                                       # sound is evidence for intensity only

    def test_each_recipe_lets_a_different_kind_of_moment_lead_the_same_candidates(self):
        impact_source = [shot(0, 20, motion=0.2, flags=("shaky",)), impact(10.0, 0.8), sound(0, 20, -6.0)]
        reveal_source = [shot(0, 6, motion=3.0), shot(6, 20, motion=0.2)]
        spoken = [shot(0, 40, motion=0.2, flags=("shaky",)), speech(30.0, 33.0, "Voilà l'idée complète.")]   # shaky: a spoken idea is not a reveal
        ids = self.seed([("impact", 20, impact_source, None), ("reveal", 20, reveal_source, None), ("spoken", 40, spoken, None)])
        tops = {}
        for recipe in ("gaming@1", "cinematic@1", "vlog@1", "vertical@1"):   # the four genre recipes: each stores the weights it ranked with
            reply = self.call("rank", {"recipe": recipe}, limit=50)
            tops[recipe] = reply["candidates"][0]["source"]
            self.assertEqual(reply["weights"], highlights.RECIPES[recipe])
        self.assertEqual({recipe: tops[recipe] for recipe in ("gaming@1", "cinematic@1", "vlog@1")},
                         {"gaming@1": ids[0], "cinematic@1": ids[1], "vlog@1": ids[2]})

    # D9 · shortlist

    def test_a_shortlist_spreads_over_sources_and_names_an_overfilled_pin_budget(self):
        repeated = [shot(0, 60, motion=0.2), impact(10.0), impact(20.0), impact(30.0), impact(40.0), impact(50.0), sound(0, 60, -6.0)]
        others = [[shot(0, 20, motion=0.2), impact(10.0), sound(0, 20, -6.0)] for _ in range(3)]
        self.seed([("repeat", 60, repeated, None)] + [(f"rare{n}", 20, other, None) for n, other in enumerate(others)])
        self.call("rank", {}, limit=50)
        reply = self.call("shortlist", {"count": 4})
        self.assertEqual(len(reply["picks"]) + len(reply["mandatory"]), 4)
        self.assertEqual(len({row["source"] for row in reply["picks"]}), 4)   # one repetitive source does not take the whole shortlist
        pins = [row["id"] for row in self.call("shortlist", {"count": 4})["picks"]][:3]
        for cid in pins:
            self.call("decide", {"candidate": cid, "decision": "pin", "reason": "must", "by": "user"})
        over = self.call("shortlist", {"seconds": 10})
        self.assertEqual(len(over["mandatory"]), 3)                         # pins are never dropped silently
        self.assertTrue(over["conflict"] and over["conflict"]["excess_seconds"] > 0)
        self.assertEqual(over["misses"][0]["kind"], "over_budget")
        self.assertEqual(over["picks"], [])

    # D10 · decisions

    def test_a_rejected_select_stays_out_after_reranking_and_a_pin_is_kept(self):
        self.seed([("a", 20, [shot(0, 20), impact(5.0, 0.9), sound(0, 20, -3.0)], None),
                   ("b", 20, [shot(0, 20), impact(5.0, 0.4), sound(0, 20, -20.0)], None)])
        first = self.call("rank", {}, limit=50)
        top, second = first["candidates"][0]["id"], first["candidates"][1]["id"]
        self.call("decide", {"candidate": top, "decision": "reject", "reason": "not this one", "by": "user"})
        again = self.call("rank", {}, limit=50)
        self.assertNotIn(top, self.rows(again))
        self.assertEqual(again["pool"]["rejected"], 1)
        self.call("decide", {"candidate": second, "decision": "pin", "reason": "keep", "by": "agent"})
        shortlist = self.call("shortlist", {"count": 1})
        self.assertEqual([row["id"] for row in shortlist["mandatory"]], [second])
        self.assertEqual(len(again["candidates"]), len(first["candidates"]) - 1)

    def test_a_trim_keeps_the_anchor_and_a_changed_source_needs_a_new_rank(self):
        ids = self.seed([("trim", 20, [shot(0, 20), impact(10.0, 0.9)], None)])
        reply = self.call("rank", {}, limit=50)
        cid = reply["candidates"][0]["id"]
        with self.assertRaisesRegex(ToolError, "keep the anchor"):
            self.call("decide", {"candidate": cid, "decision": "trim", "start": 10.5, "end": 12.0, "reason": "too late", "by": "user"})
        self.call("decide", {"candidate": cid, "decision": "trim", "start": 9.0, "end": 12.0, "reason": "tighter", "by": "user"})
        self.assertEqual(self.call("shortlist", {"count": 1})["picks"][0]["start"], 9.0)
        self.call("decide", {"candidate": cid, "decision": "pin", "start": 9.0, "end": 12.0, "reason": "keep", "by": "user"})
        self.assertEqual(self.call("shortlist", {"count": 1})["mandatory"][0]["start"], 9.0)
        with index.open_index(self.bridge_ws()) as idx, idx.write() as conn:
            conn.execute("UPDATE paths SET listed=0 WHERE source_id=?", (ids[0],))   # the file is gone: its candidates are not current
        with self.assertRaisesRegex(ToolError, "rank again"):
            self.call("decide", {"candidate": cid, "decision": "note", "reason": "check", "by": "agent"})
        stale = self.call("shortlist", {"count": 1})
        self.assertEqual(stale["misses"][0]["kind"], "source_not_current")
        self.assertEqual(stale["mandatory"], [])

    def test_a_pin_follows_its_moment_into_another_recipe_by_source_and_anchor(self):
        self.seed([("carry", 20, [shot(0, 20), impact(10.0, 0.9), impact(14.0, 0.5)], None)])
        first = self.call("rank", {"recipe": "gaming@1"}, limit=50)
        old = next(row["id"] for row in first["candidates"] if row["anchor"] == 10.0)
        self.call("decide", {"candidate": old, "decision": "pin", "reason": "lands on the beat", "by": "user"})
        second = self.call("rank", {"recipe": "cinematic@1"}, limit=50)
        new = next(row["id"] for row in second["candidates"] if row["anchor"] == 10.0)
        self.assertNotEqual(new, old)                                  # the candidate id includes the recipe
        self.assertEqual(second["stale_decisions"], [])                # carried by content, so not reported stale
        self.assertEqual([row["id"] for row in self.call("shortlist", {"count": 1})["mandatory"]], [new])
        carried = self.call("inspect", {"candidate": new})["decisions"]
        self.assertEqual([(d["decision"], d["carried_from"]) for d in carried], [("pin", old)])

    def test_decisions_supersede_and_the_older_selection_stays_readable(self):
        self.seed([("h", 20, [shot(0, 20), impact(10.0, 0.9)], None)])
        self.call("rank", {}, limit=50)
        cid = self.call("rank", {}, limit=50)["candidates"][0]["id"]
        before = self.bridge_ws().index()
        result = self.call("decide", {"candidate": cid, "decision": "note", "reason": "a note", "by": "agent"})
        self.assertIn(result["supersedes"], before)
        ws = self.bridge_ws()
        info = ws.index()[result["supersedes"]]
        self.assertEqual(info["superseded_by"], result["selection"])
        self.assertIsNotNone(ws.read(result["supersedes"], info)[0])

    # D11 · paging and inspection

    def test_the_cursor_pages_the_latest_selection_without_ranking_again(self):
        observations = [shot(0, 200)] + [impact(10.0 + 10 * n, 0.5 + n / 100) for n in range(25)]
        self.seed([("many", 200, observations, None)])
        first = self.call("rank", {}, limit=10)
        self.assertEqual(first["total"], 25)
        self.assertEqual(len(first["candidates"]), 10)
        before = len(self.bridge_ws().index())
        second = self.call("rank", {}, limit=10, cursor=first["next_cursor"])
        self.assertEqual(second["selection"], first["selection"])
        self.assertEqual(len(self.bridge_ws().index()), before)              # continuation wrote nothing
        ids = [row["id"] for row in first["candidates"]] + [row["id"] for row in second["candidates"]]
        self.assertEqual(len(set(ids)), 20)
        self.call("decide", {"candidate": first["candidates"][0]["id"], "decision": "note", "reason": "new", "by": "agent"})
        with self.assertRaisesRegex(ToolError, "older state|another query"):
            self.call("rank", {}, limit=10, cursor=second["next_cursor"])

    def test_inspect_names_missing_evidence_and_refuses_an_id_not_in_the_selection(self):
        self.seed([("i", 20, [shot(0, 20), impact(10.0, 0.9)], None)])
        cid = self.call("rank", {}, limit=50)["candidates"][0]["id"]
        found = self.call("inspect", {"candidate": cid})
        self.assertTrue(any(item.startswith("relevance:") for item in found["not_verified"]))
        with self.assertRaisesRegex(ToolError, "not in the latest selection"):
            self.call("inspect", {"candidate": "cand_000000000000"})

    def test_an_empty_index_yields_an_empty_selection_that_says_why(self):
        self.seed([("empty", 20, [], None)])
        reply = self.call("rank", {"recipe": "vlog@1"})
        self.assertEqual(reply["candidates"], [])
        self.assertIn("No candidate", reply["next"])

    def test_rank_refuses_without_a_recipe_or_with_an_unknown_source(self):
        self.seed([("z", 20, [shot(0, 20)], None)])
        with self.assertRaisesRegex(ToolError, "needs a recipe"):
            self.bridge.call("cutbridge_highlights", {"action": "rank", "workspace": str(self.ws), "request": {}})
        with self.assertRaisesRegex(ToolError, "Not current"):
            self.call("rank", {"recipe": "vlog@1", "sources": ["src_000000000000"]})

    def test_a_forbidden_span_is_a_hard_exclusion_even_for_a_pinned_moment(self):
        ids = self.seed([("f", 20, [shot(0, 20), impact(10.0, 0.9)], None), ("g", 20, [shot(0, 20), impact(10.0, 0.4)], None)])
        reply = self.call("rank", {}, limit=50)
        pinned = next(row["id"] for row in reply["candidates"] if row["source"] == ids[0])
        self.call("decide", {"candidate": pinned, "decision": "pin", "reason": "keep", "by": "user"})
        forbidden = self.call("rank", {"forbidden": [{"source": ids[0], "start": 0.0, "end": 20.0}]}, limit=50)
        self.assertEqual(forbidden["pool"]["forbidden"], 1)
        self.assertNotIn(pinned, self.rows(forbidden))
        shortlist = self.call("shortlist", {"count": 2})
        self.assertEqual(shortlist["misses"][0]["kind"], "not_in_selection")   # reported, never silently kept
        self.assertEqual([row["source"] for row in shortlist["picks"]], [ids[1]])

    def test_evaluation_ignores_a_held_row_that_keeps_another_recipes_score(self):
        ids = self.seed([("keep", 20, [shot(0, 20), impact(10.0, 0.9)], None), ("now", 20, [shot(0, 20), impact(10.0, 0.5)], None)])
        first = self.call("rank", {"recipe": "gaming@1"}, limit=50)
        pinned = next(row["id"] for row in first["candidates"] if row["source"] == ids[0])
        self.call("decide", {"candidate": pinned, "decision": "pin", "reason": "keep", "by": "user"})
        again = self.call("rank", {"recipe": "vlog@1", "sources": [ids[1]]}, limit=50)   # the pin's source is outside this ranking: its row is held
        self.assertNotIn(pinned, self.rows(again))                                # the page lists this ranking only
        self.assertTrue(self.call("inspect", {"candidate": pinned})["candidate"]["held"])   # the selection keeps the row, held
        labels = [{"source": ids[0], "start": 6.0, "end": 13.0, "anchor": 10.0, "mandatory": True}]
        reply = self.call("evaluate", {"labels": labels, "split": "calibration", "origin": "synthetic", "k": 10})
        self.assertEqual(reply["systems"]["recipe"]["mandatory_recalled"], 0)   # the held row's gaming score must not answer this vlog ranking

    # D12 · evaluation

    def test_evaluation_matches_one_prediction_per_label_and_reports_its_denominators(self):
        self.seed([("eval", 60, [shot(0, 60), impact(10.0, 0.9), impact(30.0, 0.8), impact(50.0, 0.7)], None)])
        self.call("rank", {}, limit=50)
        sid = index.source_id(hashlib.sha256(b"eval").hexdigest())
        labels = [{"source": sid, "start": 6.0, "end": 13.0, "anchor": 10.0, "mandatory": True},
                  {"source": sid, "start": 40.0, "end": 47.0, "anchor": 43.0, "mandatory": True},
                  {"source": sid, "start": 46.0, "end": 53.0}]
        reply = self.call("evaluate", {"labels": labels, "split": "held_out", "origin": "human", "k": 10})
        recipe = reply["systems"]["recipe"]
        self.assertEqual(recipe["returned"], 3)                          # the denominator is what was returned, not k
        self.assertEqual(recipe["hits"], 2)
        self.assertAlmostEqual(recipe["precision_at_k"], 0.667, places=3)
        self.assertEqual((recipe["mandatory"], recipe["mandatory_recalled"]), (2, 1))
        self.assertEqual(recipe["mandatory_recall"], 0.5)
        self.assertEqual(reply["systems"]["energy"]["returned"], 0)     # no sound measure: the energy baseline has no candidates
        self.assertIsNone(reply["systems"]["energy"]["precision_at_k"])
        self.assertIn("held-out", reply["claim"])

    def test_evaluation_claims_no_quality_from_synthetic_labels(self):
        self.seed([("synthetic", 30, [shot(0, 30), impact(10.0, 0.9)], None)])
        self.call("rank", {}, limit=50)
        sid = index.source_id(hashlib.sha256(b"synthetic").hexdigest())
        reply = self.call("evaluate", {"labels": [{"source": sid, "start": 6.0, "end": 13.0}], "split": "calibration", "origin": "synthetic"})
        self.assertTrue(reply["claim"].startswith("none"))

    def test_evaluation_reports_each_genre_with_its_own_denominators_and_names_the_thin_ones(self):
        self.seed([("genres", 60, [shot(0, 60), impact(10.0, 0.9), impact(30.0, 0.8), impact(50.0, 0.7)], None)])
        self.call("rank", {}, limit=50)
        sid = index.source_id(hashlib.sha256(b"genres").hexdigest())
        labels = [{"source": sid, "start": 6.0, "end": 13.0, "anchor": 10.0, "mandatory": True, "genre": "gaming"},
                  {"source": sid, "start": 40.0, "end": 47.0, "anchor": 43.0, "genre": "vlog"},
                  {"source": sid, "start": 46.0, "end": 53.0}]
        reply = self.call("evaluate", {"labels": labels, "split": "held_out", "origin": "human", "k": 10})
        self.assertEqual({genre: (row["labels"], row["mandatory"]) for genre, row in reply["by_genre"].items()}, {"gaming": (1, 1), "vlog": (1, 0)})
        self.assertEqual(reply["by_genre"]["gaming"]["systems"]["recipe"]["mandatory_recall"], 1.0)   # its one mandatory label is shown
        self.assertEqual(reply["labels_without_genre"], 1)
        self.assertEqual(sorted(reply["genres_insufficient"]), sorted(highlights.GENRE_RECIPE))   # every genre has under 5 labels here

    def test_the_rating_sheet_blinds_the_picks_and_keeps_the_key_in_a_rating_document(self):
        self.seed([("sheet", 60, [shot(0, 60), impact(10.0, 0.9), impact(30.0, 0.8), impact(50.0, 0.7)], None)])
        with self.assertRaisesRegex(ToolError, "rank"):   # no selection yet
            self.call("rating_sheet", {"count": 3})
        self.call("rank", {}, limit=50)
        reply = self.call("rating_sheet", {"count": 3})
        rows = reply["sheet"]
        self.assertTrue(rows)
        self.assertTrue(all(set(row) == {"blind", "source", "start", "end", "anchor"} for row in rows))   # no system, rank, score or reason
        self.assertTrue(all(row["blind"].startswith("rate_") and len(row["blind"]) == 15 for row in rows))
        self.assertEqual(len({row["blind"] for row in rows}), len(rows))
        key = self.bridge.call("cutbridge_direction", {"action": "get", "workspace": str(self.ws), "id": reply["rating"]})["document"]
        self.assertEqual(sorted(item["blind"] for item in key["key"]), sorted(row["blind"] for row in rows))
        self.assertTrue(all(item["systems"] and set(item["systems"]) <= {"recipe", "chronological", "energy"} for item in key["key"]))
        again = self.call("rating_sheet", {"count": 3})
        self.assertNotEqual({row["blind"] for row in again["sheet"]}, {row["blind"] for row in rows})   # a fresh salt each sheet

    def test_a_reported_score_refuses_calibration_labels_and_unreviewed_ones(self):
        ids = self.seed([("report", 30, [shot(0, 30), impact(10.0, 0.9)], None)])
        self.call("rank", {}, limit=50)
        label = {"source": ids[0], "start": 6.0, "end": 13.0, "anchor": 10.0, "mandatory": True}
        for split, origin in (("calibration", "human"), ("held_out", "agent"), ("held_out", "synthetic")):
            with self.assertRaisesRegex(ToolError, "nothing was computed"):
                self.call("evaluate", {"labels": [label], "split": split, "origin": origin, "report": True})
        reply = self.call("evaluate", {"labels": [label], "split": "held_out", "origin": "human", "report": True})
        self.assertIn("recipe", reply["systems"])

    def test_mandatory_recall_counts_only_the_moments_the_k_returned(self):
        # Hand count: the mandatory moment at rank 1 is shown (recall 1 of 2); the one at rank 13 is not, so recall is 0.5 at k=3.
        preds = [{"id": "p1", "source": "s", "start": 100.0, "end": 105.0, "anchor": 102.0, "group": None}]
        preds += [{"id": f"x{n}", "source": "s", "start": 300.0 + 10 * n, "end": 305.0 + 10 * n, "anchor": 302.0 + 10 * n, "group": None} for n in range(11)]
        preds.append({"id": "p12", "source": "s", "start": 200.0, "end": 205.0, "anchor": 201.0, "group": None})
        labels = [{"source": "s", "start": 200.0, "end": 205.0, "anchor": 201.0, "mandatory": True},
                  {"source": "s", "start": 100.0, "end": 105.0, "anchor": 102.0, "mandatory": True}]
        metrics = highlights._metrics(preds, labels, 3)
        self.assertEqual((metrics["mandatory_recalled"], metrics["mandatory_recall"]), (1, 0.5))
        self.assertEqual(highlights._metrics(preds, labels, 13)["mandatory_recall"], 1.0)

    def test_similarity_is_not_transitive_so_a_distant_pair_is_never_grouped_or_both_picked(self):
        # a~b differ in 6 bits, b~c in 6 bits, a~c in 12 bits: both pairs are duplicates, a and c are not.
        case_ids = self.seed([("ta", 20, [shot(0, 20), impact(10.0, 0.9)], None), ("tb", 20, [shot(0, 20), impact(10.0, 0.8)], None),
                              ("tc", 20, [shot(0, 20), impact(10.0, 0.7)], None)])
        cid = {row["source"]: row["id"] for row in self.call("rank", {}, limit=50)["candidates"]}
        bits = {case_ids[0]: 0x0, case_ids[1]: 0x3F, case_ids[2]: 0xFFF}
        sigs = {cid[sid]: {"frames": [bits[sid]] * 10, "envelope": [1.0, 2.0, 1.0, 3.0] * 8, "notes": []} for sid in case_ids}
        with patch.object(highlights, "_signature", side_effect=lambda path, cand: sigs[cand["id"]]):
            result = self.call("duplicates", {"candidates": [cid[sid] for sid in case_ids]})
        states = {frozenset((p["a"], p["b"])): p["state"] for p in result["pairs"]}
        self.assertEqual(states[frozenset((cid[case_ids[0]], cid[case_ids[2]]))], "uncertain")
        self.assertFalse(any({cid[case_ids[0]], cid[case_ids[2]]} <= set(g["members"]) and g["state"] == "duplicate" for g in result["groups"]))
        picks = self.call("shortlist", {"count": 3})
        picked = {row["id"] for row in picks["mandatory"] + picks["picks"]}
        self.assertFalse({cid[case_ids[0]], cid[case_ids[1]]} <= picked)   # a duplicate pair never takes two picks
        self.assertFalse({cid[case_ids[1]], cid[case_ids[2]]} <= picked)

    def test_each_modality_alone_still_makes_its_candidate_and_names_what_is_missing(self):
        self.seed([("no_sound", 20, [shot(0, 20), impact(10.0, 0.9)], None), ("no_picture", 20, [impact(5.0, 0.9), sound(0, 20, -3.0)], None)])
        rows = {row["anchor"]: row for row in self.call("rank", {}, limit=50)["candidates"]}
        self.assertEqual(sorted(rows), [5.0, 10.0])
        silent = self.call("inspect", {"candidate": rows[10.0]["id"]})["candidate"]
        self.assertIsNone(silent["energy_db"])                                  # no sound rows here: no energy, not a zero
        self.assertIsNotNone(silent["dimensions"]["intensity"]["value"])        # the impact is still evidence
        blind = self.call("inspect", {"candidate": rows[5.0]["id"]})["candidate"]
        self.assertIn("picture_unmeasured", blind["flags"])
        self.assertIsNone(blind["dimensions"]["readability"]["value"])

    def test_ten_picks_from_one_repetitive_source_still_take_three_rare_scenes(self):
        repeated = [shot(0, 130, motion=0.2)] + [impact(10.0 + 10 * n, 0.9) for n in range(12)] + [sound(0, 130, -4.0)]
        rare = [[shot(0, 20, motion=0.2), impact(10.0, 0.6), sound(0, 20, -8.0)] for _ in range(3)]
        ids = self.seed([("repeat", 130, repeated, None)] + [(f"rare{n}", 20, other, None) for n, other in enumerate(rare)])
        self.call("rank", {}, limit=50)
        picks = self.call("shortlist", {"count": 10})
        chosen = [row["source"] for row in picks["picks"] + picks["mandatory"]]
        self.assertEqual(len(chosen), 10)
        self.assertTrue(set(ids[1:]) <= set(chosen))            # each rare scene is kept
        self.assertEqual(chosen.count(ids[0]), 7)              # the repetitive source keeps its seven best, spread over its anchors

    def test_fast_cuts_do_not_collapse_into_one_candidate(self):
        # Hand count: a motion change or reveal every 0.5 s (0.5, 1.0, ... 19.5). A group opens at its first anchor and takes the anchors
        # within 1 s of it, so the groups open at 0.5 + 1.5 k: 13 candidates in 20 s. The first three are anchored at 1.0, 2.0 and 4.0.
        obs = [shot(n * 0.5, n * 0.5 + 0.5, motion=(0.2 if n % 2 else 3.0)) for n in range(40)]
        self.seed([("fast", 20, obs, None)])
        anchors = sorted(row["anchor"] for row in self.call("rank", {}, limit=50)["candidates"])
        self.assertEqual(len(anchors), 13)
        self.assertEqual(anchors[:3], [1.0, 2.0, 4.0])
        self.assertTrue(all(b - a >= highlights.FUSE_SECONDS for a, b in zip(anchors, anchors[1:])))

    def test_two_similar_pictures_with_different_sound_are_uncertain_and_both_stay_pickable(self):
        ids = self.seed([("left", 20, [shot(0, 20), impact(10.0, 0.9)], None), ("right", 20, [shot(0, 20), impact(10.0, 0.9)], None)])
        cid = {row["source"]: row["id"] for row in self.call("rank", {}, limit=50)["candidates"]}
        same_picture = [0x0F0F0F0F0F0F0F0F] * 10
        sigs = {cid[ids[0]]: {"frames": same_picture, "envelope": [1.0, 2.0, 1.0, 3.0] * 8, "notes": []},
                cid[ids[1]]: {"frames": same_picture, "envelope": [3.0, 1.0, 2.0, 1.0] * 8, "notes": []}}
        with patch.object(highlights, "_signature", side_effect=lambda path, cand: sigs[cand["id"]]):
            result = self.call("duplicates", {"candidates": [cid[ids[0]], cid[ids[1]]]})
        self.assertEqual([group["state"] for group in result["groups"]], ["uncertain"])   # same picture, other sound: not a duplicate
        picks = self.call("shortlist", {"count": 2})
        self.assertEqual(len(picks["picks"]) + len(picks["mandatory"]), 2)

    def test_equal_scores_keep_one_order_across_reranks_and_the_tie_breaker_is_the_source_id(self):
        self.seed([("tie_a", 20, [shot(0, 20), impact(10.0, 0.9), sound(0, 20, -6.0)], None),
                   ("tie_b", 20, [shot(0, 20), impact(10.0, 0.9), sound(0, 20, -6.0)], None)])
        first = [row["id"] for row in self.call("rank", {}, limit=50)["candidates"]]
        second = [row["id"] for row in self.call("rank", {}, limit=50)["candidates"]]
        self.assertEqual(first, second)
        sources = [row["source"] for row in self.call("rank", {}, limit=50)["candidates"]]
        self.assertEqual(sources, sorted(sources))

    # D2 · picture moments inside a shot (FFmpeg on generated clips whose event times are known by construction)

    GRADIENT = "gradients=s=320x180:r=30:d={d}:speed=0.02:c0=0x203018:c1=0x304828:c2=0x182838:n=3:seed=2"
    MOVER = "color=0xc06020:s=40x40:r=30:d={d}"
    BUSY = "testsrc2=s=320x180:r=30:d={d}"
    CASES = {   # name: (filter graph ending in [v], seconds). Events: reveal 10 s, slow reveal 12 s (fade midpoint), shake 6 s, menu 8 s, freeze 8 s, fast 6 s
        "reveal": (f"{GRADIENT.format(d=20)}[g];{MOVER.format(d=20)}[m];[g][m]overlay=x='mod(t*60,320)':y=60,"
                   "drawbox=x=0:y=0:w=iw:h=ih:color=0x101828:t=fill:enable='between(t,8,10)'[v]", 20.0),
        "slow_reveal": (f"color=black:s=320x180:r=30:d=10[b];{GRADIENT.format(d=14)}[g];{MOVER.format(d=14)}[m];"
                        "[g][m]overlay=x='mod(t*60,320)':y=60,fade=t=in:st=0:d=4[f];[b][f]concat=n=2:v=1:a=0[v]", 24.0),
        "shake": (f"{BUSY.format(d=20)},scale=360:200,crop=320:180:x='20+20*sin(t*47)*between(t,6,12)':y='10+10*cos(t*61)*between(t,6,12)'[v]", 20.0),
        "menu": (BUSY.format(d=20) + "," + ",".join(
            [f"drawbox=x=0:y=0:w=iw:h=ih:color=0x181818:t=fill:enable='between(t,8,14)'"] +
            [f"drawbox=x=60:y={20 + row * 25}:w=200:h=18:color=0x505060:t=fill:enable='between(t,8,14)'" for row in range(6)]) + "[v]", 20.0),
        "freeze": (BUSY.format(d=20) + ",loop=loop=59:size=1:start=239[v]", 21.967),
        "fast": ("color=0x303030:s=320x180:r=30:d=6[a];" + BUSY.format(d=56) + ",setpts=0.25*PTS[b];[a][b]concat=n=2:v=1:a=0[v]", 20.0),
        "none": (f"{GRADIENT.format(d=20)}[g];{MOVER.format(d=20)}[m];[g][m]overlay=x='mod(t*60,320)':y=60[v]", 20.0),
        "menu_exit": (f"{GRADIENT.format(d=20)}[g];{MOVER.format(d=20)}[m];[g][m]overlay=x='mod(t*60,320)':y=60,"
                      "drawbox=x=0:y=0:w=iw:h=ih:color=0x181818:t=fill:enable='between(t,8,14)'," +
                      ",".join(f"drawbox=x=60:y={20 + row * 25}:w=200:h=18:color=0x505060:t=fill:enable='between(t,8,14)'" for row in range(6)) +
                      "[v]", 20.0),   # a static menu from 8 to 14 s, then the game again: leaving a menu is not a reveal
    }

    def picture_clip(self, name):
        graph, seconds = self.CASES[name]
        path = self.media / f"{name}.mp4"
        subprocess.run([FFMPEG, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-filter_complex", graph, "-map", "[v]", "-c:v", "mpeg4",
                        "-q:v", "2", "-pix_fmt", "yuv420p", str(path)], check=True, timeout=120)
        return str(path), seconds

    def moments(self, name):
        path, seconds = self.picture_clip(name)
        found, reason = highlights._picture_moments({"path": path, "duration": seconds}, self.bridge.media_cache())
        self.assertIsNone(reason)
        return found

    def assertMoment(self, found, kind, at, tolerance=0.5):
        times = [m["t"] for m in found if m["kind"] == kind]
        self.assertTrue(any(abs(t - at) <= tolerance for t in times), f"no {kind} within {tolerance} s of {at} s: {found}")

    @unittest.skipUnless(HAVE_FFMPEG, "ffmpeg and ffprobe are required")
    def test_a_reveal_a_shake_a_menu_a_freeze_and_a_fast_change_are_found_to_half_a_second(self):
        # Known by construction: a dark card lifts at 10 s; a fade from black ends at 16 s (midpoint 12 s); shake 6 to 12 s; menu 8 to 14 s;
        # two seconds frozen from 8 s; motion starts after 6 s of still black.
        self.assertMoment(self.moments("reveal"), "light_rise", 10.0)
        self.assertMoment(self.moments("slow_reveal"), "light_rise", 12.0)
        self.assertMoment(self.moments("shake"), "sustained_motion", 6.0)
        self.assertMoment(self.moments("menu"), "static_screen", 8.0)
        self.assertMoment(self.moments("freeze"), "frozen_picture", 8.0)
        self.assertMoment(self.moments("fast"), "motion_onset", 6.0)

    @unittest.skipUnless(HAVE_FFMPEG, "ffmpeg and ffprobe are required")
    def test_the_picture_the_index_measured_gives_the_same_moments_as_a_decode_of_its_own(self):
        names = ("reveal", "shake", "menu", "freeze", "fast", "none")
        own = {}
        for name in names:
            own[name] = self.moments(name)
        call = lambda action, **request: self.bridge.call("cutbridge_index", {"action": action, "workspace": str(self.ws), "request": request}, default_wait=60)
        call("scan", roots=[str(self.media)])
        call("analyze", kinds=["picture"])
        with index.open_index(Workspace(self.ws, self.bridge.home)) as idx:
            signals = {Path(item["path"]).stem: idx.picture_signal(item["id"], highlights.PICTURE_STEP) for item in idx.sources()}
        for name in names:
            with self.subTest(clip=name):
                found, reason = highlights._picture_moments({}, None, signals[name])
                self.assertIsNone(reason)
                self.assertEqual([m["kind"] for m in found], [m["kind"] for m in own[name]])
                for a, b in zip(found, own[name]):
                    self.assertAlmostEqual(a["t"], b["t"], delta=highlights.PICTURE_STEP)

    @unittest.skipUnless(HAVE_FFMPEG, "ffmpeg and ffprobe are required")
    def test_leaving_a_static_menu_brightens_but_is_not_a_reveal(self):
        found = self.moments("menu_exit")
        self.assertMoment(found, "static_screen", 8.0)
        self.assertEqual([m for m in found if m["kind"] == "light_rise"], [])   # the game returns brighter at 14 s: the menu's own exit

    @unittest.skipUnless(HAVE_FFMPEG, "ffmpeg and ffprobe are required")
    def test_a_clip_with_none_of_these_gives_no_picture_moment(self):
        self.assertEqual(self.moments("none"), [])

    @unittest.skipUnless(HAVE_FFMPEG, "ffmpeg and ffprobe are required")
    def test_the_picture_signal_is_decoded_once_per_window_and_then_read_from_the_cache(self):
        path, seconds = self.picture_clip("reveal")
        cache = self.bridge.media_cache()
        with patch.object(highlights, "_signal_window", wraps=highlights._signal_window) as window:
            first, _ = highlights._picture_moments({"path": path, "duration": seconds}, cache)
            second, _ = highlights._picture_moments({"path": path, "duration": seconds}, cache)
        self.assertEqual(window.call_count, 1)   # one window of 600 s: one FFmpeg decode, then the stored result
        self.assertEqual(first, second)

    def test_a_shake_is_a_readability_cost_and_never_intensity(self):
        # Fails if a shake counts toward intensity: a 2 s shake alone has no sound, impact or other motion evidence to give intensity.
        lanes = {name: ([], [], 0.0) for name in ("shot", "label", "sound", "transient", "speech", "unreadable", "silence")}
        ctx = {"start": 0.0, "end": 8.0, "flags": [], "notes": [], "setup": None, "payoff": None}

        def raw(*moments):
            return highlights._raw("src_" + "a" * 12, {"audio": True}, 5.0, [], ctx, lanes, None, None, None, "gaming@1", list(moments), True)

        shake = {"t": 4.0, "end": 6.0, "kind": "sustained_motion", "strength": 1.0, "text": "shake"}
        self.assertIsNone(raw(shake)["dims"]["intensity"][0])
        onset = {"t": 4.0, "end": 6.0, "kind": "motion_onset", "strength": 0.6, "text": "onset"}
        self.assertAlmostEqual(raw(onset)["dims"]["intensity"][0], 0.6)

    def test_no_candidate_names_the_counts_that_emptied_the_shortlist(self):
        pool = {"not_probed": 0, "picture_not_measured": 0, "anchors": 3, "anchors_dropped": 0, "candidates": 3, "rejected": 2, "forbidden": 0,
                "outside_length": 1, "below_cut": 0}
        self.assertEqual(highlights._none_kept(pool), "No candidate kept: 3 anchor(s) found; 3 candidate(s) built; 2 rejected by a decision; "
                         "1 longer than the recipe keeps. See coverage in cutbridge_index.")
        self.assertIn("found no anchor", highlights._none_kept({key: 0 for key in pool}))

    def test_a_missing_picture_is_not_measured_and_is_never_a_zero(self):
        found, reason = highlights._picture_moments({"path": str(self.media / "gone.mp4"), "duration": 20.0}, self.bridge.media_cache())
        self.assertIsNone(found)                                  # no list, so no moment is claimed
        self.assertIn("not measured", reason)
        found, reason = highlights._picture_moments({"path": None, "duration": 20.0}, self.bridge.media_cache())
        self.assertIsNone(found)
        self.seed([("gone", 20, [shot(0, 20), impact(10.0, 0.9)], str(self.media / "gone.mp4"))])
        reply = self.call("rank", {"recipe": "gaming@1"}, limit=50)
        self.assertEqual(reply["pool"]["picture_not_measured"], 1)
        self.assertTrue(reply["picture_reasons"][0].startswith("picture signal not measured: "))

    @unittest.skipUnless(HAVE_FFMPEG, "ffmpeg and ffprobe are required")
    def test_a_calm_reveal_is_eligible_in_gaming_and_cinematic_and_competes_in_vlog(self):
        path, _ = self.picture_clip("reveal")
        cache = self.bridge.media_cache()
        clk = analysis.clock(Path(path), cache)
        pictures = [analysis.analyse(Path(path), cache, clk, {**unit, "kind": "picture", "stream": 0}) for unit in analysis.windows(clk["duration"])]
        sid = self.seed([("calm", float(clocks.exact(clk["duration"])), analysis.assemble_shots(clk, pictures), path)])[0]
        for recipe, need in (("gaming@1", 0.5), ("cinematic@1", 0.5), ("vlog@1", None)):
            rows = [row for row in self.call("rank", {"recipe": recipe, "sources": [sid]}, limit=50)["candidates"] if abs(row["anchor"] - 10.0) <= 0.5]
            self.assertEqual(len(rows), 1, recipe)                         # the reveal is a candidate in every recipe
            self.assertIsNotNone(rows[0]["score"], recipe)
            self.assertIn("light_rise", " ".join(self.call("inspect", {"candidate": rows[0]["id"]})["candidate"]["reasons"]), recipe)
            if need is not None:
                self.assertGreaterEqual(rows[0]["coverage"], need, recipe)   # eligible for the shortlist

    @unittest.skipUnless(HAVE_FFMPEG, "ffmpeg and ffprobe are required")
    def test_a_shaky_stretch_never_outranks_a_calm_reveal(self):
        calm_path, _ = self.picture_clip("reveal")
        shaky_path, _ = self.picture_clip("shake")
        cache = self.bridge.media_cache()
        ids = []
        for name, path in (("calm2", calm_path), ("shaky", shaky_path)):
            clk = analysis.clock(Path(path), cache)
            pictures = [analysis.analyse(Path(path), cache, clk, {**unit, "kind": "picture", "stream": 0}) for unit in analysis.windows(clk["duration"])]
            ids += self.seed([(name, float(clocks.exact(clk["duration"])), analysis.assemble_shots(clk, pictures), path)])
        for recipe in ("cinematic@1", "gaming@1", "vlog@1", "vertical@1"):
            rows = self.call("rank", {"recipe": recipe, "sources": ids}, limit=200)["candidates"]
            reveal = next(row for row in rows if row["source"] == ids[0] and abs(row["anchor"] - 10.0) <= 0.5)
            shaky = [row["score"] for row in rows if row["source"] == ids[1] and "shaky" in row["flags"]]
            self.assertTrue(shaky)
            self.assertGreater(reveal["score"], max(shaky), recipe)      # the motion of a shake is a readability cost, never intensity

    def test_a_moment_the_user_places_is_a_candidate_with_its_own_anchor_even_without_measures(self):
        placed = {"kind": "label", "start": 7.25, "end": 7.75, "stream": None, "origin": "agent", "confidence": None,   # as index observe stores it
                  "value": {"labels": [], "description": "the hit I want to keep", "actions": [], "observer": "user", "viewed": False,
                            "user_words": "keep that hit", "reported_by": "agent"}}
        self.seed([("placed", 20, [placed], None)])                     # no shot, no sound, no picture measure: only the user's word
        rows = self.call("rank", {"recipe": "vlog@1"}, limit=50)["candidates"]
        self.assertEqual([row["anchor"] for row in rows], [7.25])
        cid = rows[0]["id"]
        cand = self.call("inspect", {"candidate": cid})["candidate"]
        self.assertEqual(cand["dimensions"]["relevance"]["value"], 1.0)
        self.assertIn("named by the user", cand["dimensions"]["relevance"]["why"])
        self.call("decide", {"candidate": cid, "decision": "pin", "reason": "user", "by": "user"})
        self.assertEqual([row["anchor"] for row in self.call("shortlist", {"count": 1})["mandatory"]], [7.25])

    # D8 · duplicates (FFmpeg)

    def make_clip(self, name, command):
        path = self.media / name
        subprocess.run([FFMPEG, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", *command, str(path)], check=True, timeout=120)
        return str(path)

    @unittest.skipUnless(HAVE_FFMPEG, "ffmpeg and ffprobe are required")
    def test_a_transcode_is_a_duplicate_a_reversal_is_not_and_a_replay_stays_listed(self):
        # Beeps every second: a steady tone has no envelope pattern to match, so the audio check would be noise.
        beeps = "aevalsrc=exprs=sin(2*PI*440*t)*if(lt(mod(t\\,1)\\,0.5)\\,0.6\\,0.05):s=44100:d=4"
        base = self.make_clip("base.mp4", ["-f", "lavfi", "-i", "testsrc2=size=320x180:rate=25:duration=4", "-f", "lavfi", "-i", beeps,
                                           "-c:v", "mpeg4", "-q:v", "2", "-c:a", "aac", "-shortest"])
        transcode = self.make_clip("transcode.mp4", ["-i", base, "-c:v", "mpeg4", "-q:v", "12", "-c:a", "aac", "-b:a", "64k"])
        reverse = self.make_clip("reverse.mp4", ["-i", base, "-vf", "reverse", "-af", "areverse"])
        ids = self.seed([("base", 4, [shot(0, 4), impact(1.0, 0.9)], base),
                         ("transcode", 4, [shot(0, 4), impact(1.0, 0.9)], transcode),
                         ("reverse", 4, [shot(0, 4), impact(1.0, 0.9)], reverse)])
        reply = self.call("rank", {"recipe": "gaming@1"}, limit=50)
        cid = {row["source"]: row["id"] for row in reply["candidates"]}
        result = self.call("duplicates", {"candidates": [cid[ids[0]], cid[ids[1]], cid[ids[2]]],
                                          "relations": [{"a": cid[ids[0]], "b": cid[ids[2]], "kind": "replay"}]})
        states = {(pair["a"], pair["b"]): pair["state"] for pair in result["pairs"]}
        self.assertEqual(states[(cid[ids[0]], cid[ids[1]])], "duplicate")
        self.assertNotEqual(states[(cid[ids[0]], cid[ids[2]])], "duplicate")
        kinds = sorted((group["state"], len(group["members"])) for group in result["groups"])
        self.assertIn(("duplicate", 2), kinds)
        self.assertIn(("replay", 2), kinds)                               # an explicit replay is kept, never dropped
        shortlist = self.call("shortlist", {"count": 2})
        picked = {row["id"] for row in shortlist["mandatory"] + shortlist["picks"]}
        self.assertFalse({cid[ids[0]], cid[ids[1]]} <= picked)           # the duplicate does not take a second pick

    # Audit fixes (lot D): groups, decisions and exclusions survive a later check or ranking

    SAME_PICTURE = {"frames": [0] * 10, "envelope": [1.0, 2.0, 1.0, 3.0] * 8, "notes": []}

    def test_a_duplicate_pair_checked_earlier_still_blocks_a_second_pick_after_a_later_check(self):
        ids = self.seed([("da", 20, [shot(0, 20), impact(10.0, 0.9)], None), ("db", 20, [shot(0, 20), impact(10.0, 0.8)], None),
                         ("dc", 20, [shot(0, 20), impact(10.0, 0.7)], None)])
        cid = {row["source"]: row["id"] for row in self.call("rank", {}, limit=50)["candidates"]}
        with patch.object(highlights, "_signature", return_value=self.SAME_PICTURE):
            self.call("duplicates", {"candidates": [cid[ids[0]], cid[ids[1]]]})
            self.call("duplicates", {"candidates": [cid[ids[0]], cid[ids[2]]]})
        picks = self.call("shortlist", {"count": 3})
        picked = {row["id"] for row in picks["mandatory"] + picks["picks"]}
        self.assertFalse({cid[ids[0]], cid[ids[1]]} <= picked)
        self.assertFalse({cid[ids[0]], cid[ids[2]]} <= picked)

    def test_a_duplicate_group_and_a_replay_survive_a_ranking_of_other_sources(self):
        ids = self.seed([("rv", 20, [shot(0, 20), impact(5.0, 0.9), impact(15.0, 0.9)], None), ("other", 20, [shot(0, 20), impact(10.0, 0.9)], None)])
        cid = {row["anchor"]: row["id"] for row in self.call("rank", {"sources": [ids[0]]}, limit=50)["candidates"]}
        with patch.object(highlights, "_signature", return_value=self.SAME_PICTURE):
            self.call("duplicates", {"candidates": [cid[5.0], cid[15.0]]})
        self.call("rank", {"sources": [ids[1]]}, limit=50)
        self.call("rank", {"sources": [ids[0]]}, limit=50)
        vertical = self.call("rank", {"recipe": "vertical@1", "sources": [ids[0]]}, limit=50)   # new candidate ids, same moments
        cid = {row["anchor"]: row["id"] for row in vertical["candidates"]}
        picks = self.call("shortlist", {"count": 2})
        picked = {row["id"] for row in picks["mandatory"] + picks["picks"]}
        self.assertEqual(len(picks["picks"]) + len(picks["mandatory"]), 1)   # the group carried: one of the two moments, not both
        self.assertFalse({cid[5.0], cid[15.0]} <= picked)

    def test_an_explicit_replay_relation_is_carried_to_another_recipe_and_not_dropped(self):
        ids = self.seed([("rp", 20, [shot(0, 20), impact(5.0, 0.9), impact(15.0, 0.9)], None), ("rq", 20, [shot(0, 20), impact(10.0, 0.9)], None)])
        cid = {row["anchor"]: row["id"] for row in self.call("rank", {"sources": [ids[0]]}, limit=50)["candidates"]}
        with patch.object(highlights, "_signature", return_value=self.SAME_PICTURE):
            self.call("duplicates", {"candidates": [cid[5.0], cid[15.0]], "relations": [{"a": cid[5.0], "b": cid[15.0], "kind": "replay"}]})
        self.call("rank", {"sources": [ids[1]]}, limit=50)
        vertical = self.call("rank", {"recipe": "vertical@1", "sources": [ids[0]]}, limit=50)
        self.assertEqual(vertical["pool"]["groups_not_carried"], 0)
        selection = self.bridge.call("cutbridge_direction", {"action": "get", "workspace": str(self.ws), "id": vertical["selection"]})["document"]
        kinds = [(relation["kind"], len(relation["places"])) for relation in selection["relations"]]
        self.assertEqual(kinds, [("replay", 2)])   # the relation names the same two moments under the new recipe's ids

    def test_a_pin_on_a_source_outside_this_ranking_stays_mandatory_and_is_not_reported_stale(self):
        ids = self.seed([("pin_rv", 20, [shot(0, 20), impact(10.0, 0.9)], None), ("pin_other", 20, [shot(0, 20), impact(10.0, 0.9)], None)])
        pinned = self.call("rank", {"sources": [ids[0]]}, limit=50)["candidates"][0]["id"]
        self.call("decide", {"candidate": pinned, "decision": "pin", "reason": "keep", "by": "user"})
        reply = self.call("rank", {"sources": [ids[1]]}, limit=50)
        self.assertEqual(reply["stale_decisions"], [])
        shortlist = self.call("shortlist", {"count": 1})
        self.assertEqual([row["id"] for row in shortlist["mandatory"]], [pinned])
        self.assertEqual(shortlist["misses"], [])

    def test_rank_names_each_excluded_candidate_and_its_reason(self):
        ids = self.seed([("ex", 20, [shot(0, 20), impact(10.0, 0.9)], None)])
        reply = self.call("rank", {"forbidden": [{"source": ids[0], "start": 9.0, "end": 11.0}]}, limit=50)
        self.assertEqual(reply["candidates"], [])
        self.assertEqual(reply["excluded"][0]["reason"], "inside a forbidden range")
        self.assertEqual(reply["excluded"][0]["source"], ids[0])

    def test_a_silence_after_an_impact_bounds_its_aftermath_and_a_long_pause_is_an_anchor(self):
        ids = self.seed([("quiet", 20, [shot(0, 20), impact(10.0, 0.9), silence(12.0, 14.0)], None),
                         ("pause", 20, [shot(0, 20), silence(5.0, 8.0)], None)])
        reply = self.call("rank", {"sources": ids}, limit=50)
        self.assertIn(8.0, [row["anchor"] for row in reply["candidates"] if row["source"] == ids[1]])
        impact_row = next(row for row in reply["candidates"] if row["source"] == ids[0] and row["anchor"] == 10.0)
        aftermath = self.call("inspect", {"candidate": impact_row["id"]})["candidate"]["aftermath"]
        self.assertEqual(aftermath, [10.0, 12.0])

    def test_a_candidate_longer_than_the_recipe_allows_is_excluded_and_counted(self):
        self.seed([("long", 80, [shot(0, 80), impact(40.0, 0.9)], None)])
        reply = self.call("rank", {"recipe": "gaming@1", "setup_seconds": 30, "payoff_seconds": 30}, limit=50)
        self.assertEqual(reply["candidates"], [])
        self.assertEqual(reply["pool"]["outside_length"], 1)
        self.assertEqual(reply["constraints"], {"max_length_seconds": 45.0})
        self.assertIn("at most 45 s", reply["excluded"][0]["reason"])

    def test_the_reply_names_what_is_not_measured_for_composition_and_for_human_preference(self):
        self.seed([("nm", 20, [shot(0, 20), impact(10.0, 0.9)], None)])
        reply = self.call("rank", {}, limit=50)
        self.assertTrue(any("composition" in text for text in reply["not_measured"]))
        labels = [{"source": reply["candidates"][0]["source"], "start": 6.0, "end": 13.0}]
        evaluation = self.call("evaluate", {"labels": labels, "split": "held_out", "origin": "synthetic", "k": 10})
        self.assertIn("human preference by genre", evaluation["not_verified"])


if __name__ == "__main__":
    unittest.main()
