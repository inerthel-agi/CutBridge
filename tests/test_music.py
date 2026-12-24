"""Musical maps (lot F): tempo and beats against sample-exact labels, pins, placements and the export check. Synthetic signal only."""

import json
import math
import os
import random
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import wave
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from cutbridge import analysis, edit_plan, media, music
from cutbridge.bridge import Bridge
from cutbridge.direction import Workspace
from cutbridge.schemas import ToolError
from cutbridge.server import MCPServer

ROOT = Path(__file__).resolve().parents[1]
HAVE_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
RATE = 8000


def grid(bpm, a, b, offset=0.0):
    """Beat times of a constant tempo inside [a, b)."""
    out, k = [], math.ceil((a - offset) * bpm / 60)
    while offset + k * 60 / bpm < b:
        out.append(offset + k * 60 / bpm)
        k += 1
    return out


def pcm(events, seconds, noise=None):
    """Mono 8 kHz samples: a decaying 80 Hz click at each (time, amplitude), and optional noise hits (time, amplitude)."""
    n, out = int(seconds * RATE), [0.0] * int(seconds * RATE)
    for t0, amp in events:
        i0 = int(t0 * RATE)
        for i in range(i0, min(n, i0 + int(0.25 * RATE))):
            t = (i - i0) / RATE
            out[i] += amp * math.sin(2 * math.pi * 80 * t) * math.exp(-t / 0.03)
    if noise:
        import random
        rng = random.Random(11)
        for t0, amp in noise:
            i0 = int(t0 * RATE)
            for i in range(i0, min(n, i0 + int(0.05 * RATE))):
                out[i] += amp * rng.uniform(-1, 1) * math.exp(-((i - i0) / RATE) / 0.008)
    return [int(max(-32767, min(32767, v * 20000))) for v in out]


def ramp_beats(start_bpm, end_bpm, seconds):
    """Beats of a tempo that moves linearly from start_bpm to end_bpm over `seconds`: each beat comes one period of the tempo at its time."""
    out, t = [], 0.0
    while t < seconds:
        out.append(t)
        t += 60 / (start_bpm + (end_bpm - start_bpm) * t / seconds)
    return out


def truth_between(beats, a, b):
    return [t for t in beats if a <= t < b]


def analyse(low, full=None, bpm_min=60, bpm_max=200):
    return music._analysis(low, low if full is None else full, bpm_min, bpm_max)


def doc_of(core, seconds):
    return {"segments": core["segments"], "gaps": core["gaps"], "pins": [], "sections": core["sections"], "accents": core["accents"],
            "start": 0.0, "end": seconds, "target": {"path": "x", "bytes": 1, "modified_ns": "1", "sha256": "0" * 64}, "audio_stream": 0,
            "recipe": {}}


def detected_beats(core, start, end):
    doc = doc_of(core, end)
    return [row["time"] for row in music.beats_of(doc, start, end)]


def match(truth, found, tolerance=0.04):
    """(recall, precision, signed errors of the matched beats)."""
    errors, hit = [], 0
    for t in truth:
        near = min(found, key=lambda f: abs(f - t)) if found else None
        if near is not None and abs(near - t) <= tolerance:
            hit += 1
            errors.append(near - t)
    precise = sum(1 for f in found if any(abs(f - t) <= tolerance for t in truth))
    return hit / len(truth) if truth else 1.0, precise / len(found) if found else 1.0, errors


class SignalTests(unittest.TestCase):
    def test_constant_tempo_is_found_and_its_beats_match_the_labels(self):
        for bpm in (90, 120):
            with self.subTest(bpm=bpm):
                truth = grid(bpm, 0, 30)
                core = analyse(pcm([(t, 1.0) for t in truth], 30))
                self.assertEqual(len(core["segments"]), 1)
                seg = core["segments"][0]
                self.assertLess(abs(seg["bpm"] / bpm - 1), 0.005)
                recall, precision, errors = match(grid(bpm, 1, 29), detected_beats(core, 1, 29))
                self.assertGreaterEqual(recall, 0.98)
                self.assertGreaterEqual(precision, 0.98)
                self.assertLess(abs(sorted(errors)[len(errors) // 2]), 0.015)

    def test_sixty_against_one_twenty_keeps_the_other_as_an_explicit_alternative(self):
        core = analyse(pcm([(t, 1.0) for t in grid(120, 0, 30)], 30))
        seg = core["segments"][0]
        self.assertAlmostEqual(seg["bpm"], 120, delta=0.6)
        self.assertIn("half", [item["relation"] for item in seg["alternatives"]])
        self.assertTrue(any(abs(item["bpm"] - 60) < 0.6 for item in seg["alternatives"]))

    def test_a_sixty_track_is_read_at_sixty_and_is_never_a_silent_one_twenty(self):
        truth = grid(60, 0, 30)
        core = analyse(pcm([(t, 1.0) for t in truth], 30))
        self.assertTrue(core["segments"])
        for seg in core["segments"]:
            self.assertLess(abs(seg["bpm"] / 60 - 1), 0.01, seg)   # a double reading needs off-beats, which this track does not have
        recall, precision, _ = match(truth_between(truth, 1, 29), detected_beats(core, 1, 29))
        self.assertGreaterEqual(recall, 0.95)
        self.assertGreaterEqual(precision, 0.95)

    def test_abrupt_change_from_ninety_to_one_twenty_gives_two_tempi(self):
        truth = grid(90, 0, 15) + grid(120, 15, 30)
        core = analyse(pcm([(t, 1.0) for t in truth], 30))
        early = [s for s in core["segments"] if s["start"] <= 5 <= s["end"]]
        late = [s for s in core["segments"] if s["start"] <= 20 <= s["end"]]
        self.assertTrue(early and abs(early[0]["bpm"] / 90 - 1) < 0.01, core["segments"])
        self.assertTrue(late and abs(late[0]["bpm"] / 120 - 1) < 0.01, core["segments"])
        self.assertTrue(all(abs(s["bpm"] - 100) > 5 for s in core["segments"]), "no averaged tempo between the two")
        self.assertLess(abs(late[0]["start"] - 15), 1.5)

    def test_silence_and_irregular_hits_give_no_stable_pulse(self):
        import random
        rng = random.Random(3)
        events = [(t, 1.0) for t in grid(120, 0, 10)] + [(t, 1.0) for t in grid(120, 16, 20)]
        noise = [(rng.uniform(20, 29), 1.0) for _ in range(40)]
        core = analyse(pcm(events, 30, noise=noise))
        for seg in core["segments"]:
            self.assertFalse(seg["start"] >= 20.5 and seg["end"] <= 29.5, seg)
            self.assertFalse(seg["start"] < 10.5 and seg["end"] > 10.5 and seg["end"] - seg["start"] > 4, seg)
        silence = [g for g in core["gaps"] if g["reason"] == "silence" and g["start"] <= 10.5 and g["end"] >= 15.5]
        self.assertTrue(silence, core["gaps"])
        unstable = [g for g in core["gaps"] if g["reason"] in ("no_stable_pulse", "too_short") and g["end"] > 21 and g["start"] < 29.5]
        covered = sum(min(g["end"], 29.5) - max(g["start"], 21) for g in unstable)
        self.assertGreaterEqual(covered, 8.0, core["gaps"])

    def test_delayed_start_places_the_first_beat_in_file_time(self):
        truth = grid(120, 0, 25, offset=0.35)
        core = analyse(pcm([(t, 1.0) for t in truth], 30))
        first = core["segments"][0]["first_beat"]
        self.assertLess(abs(first - 0.35), 0.02)

    def test_a_weak_downbeat_claims_no_bar_without_support(self):
        truth = grid(120, 0, 30)
        amps = [[0.45, 1.0, 0.7, 1.0][k % 4] for k in range(len(truth))]
        core = analyse(pcm(list(zip(truth, amps)), 30))
        seg = core["segments"][0]
        self.assertEqual(seg["beats_per_bar"], 4)
        self.assertNotIn("downbeat", seg)

    def test_an_accent_on_the_first_beat_is_the_downbeat_and_equal_clicks_claim_no_bar(self):
        """The beat at 0 s has no envelope step before it: unmeasured, it used to count as silence and gave 3 beats a bar."""
        truth = grid(90, 0, 8)
        accented = analyse(pcm([(t, 1.0 if k % 4 == 0 else 0.45) for k, t in enumerate(truth)], 8))
        self.assertEqual((accented["segments"][0]["beats_per_bar"], accented["segments"][0].get("downbeat")), (4, 0), accented["segments"][0])
        equal = analyse(pcm([(t, 1.0) for t in truth], 8))
        self.assertNotIn("downbeat", equal["segments"][0], equal["segments"][0])
        self.assertIn("accent", equal["segments"][0]["bars_unknown"])        # the bar length beside it is a default, and says so
        self.assertNotIn("bars_unknown", accented["segments"][0])

    def test_a_ramp_is_never_one_constant_tempo(self):
        times, t = [], 0.0
        while t < 30:
            times.append(t)
            t += 60 / (100 + 20 * t / 30)
        core = analyse(pcm([(x, 1.0) for x in times], 30))
        long = [seg for seg in core["segments"] if seg["end"] - seg["start"] >= 4]
        self.assertTrue(long or core["gaps"], "the ramp is either described or reported as unstable")
        for seg in long:
            self.assertEqual(seg["confidence"], "low", seg)
        self.assertNotIn("high", [seg["confidence"] for seg in core["segments"]])

    def test_segments_and_gaps_tile_the_range_without_overlap(self):
        times, t = [], 0.0
        while t < 30:
            times.append(t)
            t += 60 / (100 + 20 * t / 30)
        signals = {"abrupt": grid(90, 0, 15) + grid(120, 15, 30), "ramp": times, "silence": grid(120, 0, 10) + grid(120, 16, 20)}
        for name, truth in signals.items():
            with self.subTest(signal=name):
                core = analyse(pcm([(t, 1.0) for t in truth], 30))
                items = sorted([(s["start"], s["end"], "segment") for s in core["segments"]] + [(g["start"], g["end"], g["reason"]) for g in core["gaps"]])
                for (a0, a1, _k), (b0, _b1, _j) in zip(items, items[1:]):
                    self.assertLessEqual(a1, b0 + 1e-6, items)
                self.assertAlmostEqual(sum(e - s for s, e, _ in items), items[-1][1] - items[0][0], delta=0.05)
                self.assertLess(abs(items[0][0]), 0.05)
                self.assertLess(abs(items[-1][1] - 30), 0.05)

    def test_empty_and_flat_input_yield_gaps_not_tempi(self):
        core = analyse([0] * (RATE * 12))
        self.assertEqual(core["segments"], [])
        self.assertTrue(core["gaps"])
        self.assertTrue(all(g["reason"] == "silence" for g in core["gaps"]), core["gaps"])

    def test_a_ramp_is_followed_beat_by_beat_within_forty_ms(self):
        truth = ramp_beats(100, 120, 30)
        core = analyse(pcm([(t, 1.0) for t in truth], 30))
        recall, precision, errors = match(truth_between(truth, 1, 29), detected_beats(core, 1, 29))
        self.assertGreaterEqual(recall, 0.95, core["gaps"])
        self.assertGreaterEqual(precision, 0.95)
        self.assertLess(max(abs(e) for e in errors), 0.04)

    def test_a_gradual_drift_is_followed_beat_by_beat(self):
        truth = ramp_beats(110, 115, 30)
        core = analyse(pcm([(t, 1.0) for t in truth], 30))
        recall, precision, errors = match(truth_between(truth, 1, 29), detected_beats(core, 1, 29))
        self.assertGreaterEqual(recall, 0.95)
        self.assertGreaterEqual(precision, 0.95)
        self.assertLess(max(abs(e) for e in errors), 0.04)

    def test_a_tempo_change_inside_one_unstable_span_is_followed_on_both_sides(self):
        from cutbridge import media
        truth = grid(90, 0, 12) + grid(120, 12, 30)
        samples = pcm([(t, 1.0) for t in truth], 30)
        env = media._onsets(samples)
        raw = [0.6 * a + 0.4 * b for a, b in zip(env, env)]
        items = music._tracked([("gap", {"start": 0.0, "end": 30.0, "reason": "no_stable_pulse"})], raw, music._rises(raw), env, env, 60, 200)
        segments = [item[0] for kind, item in items if kind == "segment"]
        doc = {"start": 0, "end": 30, "segments": segments, "gaps": [], "pins": [], "sections": [], "accents": [], "recipe": {}}
        found = [row["time"] for row in music.beats_of(doc, 14, 29)]
        recall, precision, errors = match(truth_between(truth, 14, 29), found)
        self.assertGreaterEqual(recall, 0.95, segments)
        self.assertLess(max(abs(e) for e in errors), 0.04)

    def test_irregular_hits_at_a_dense_rate_make_no_pulse(self):
        import random
        rng = random.Random(2)
        times, t = [], 0.0
        while True:
            t += rng.expovariate(2.5)
            if t >= 30:
                break
            times.append(t)
        core = analyse(pcm([(x, 1.0) for x in times], 30))
        self.assertLessEqual(sum(s["end"] - s["start"] for s in core["segments"]), 1.0, core["segments"])

    def test_subdivisions_only_offer_the_double_tempo_as_an_alternative(self):
        core = analyse(pcm([(t, 1.0) for t in grid(240, 0, 30)], 30))
        self.assertTrue(core["segments"])
        for seg in core["segments"]:
            self.assertEqual(seg["confidence"], "low")
            self.assertIn("double", [item["relation"] for item in seg["alternatives"]], seg)

    def test_a_syncopated_pattern_keeps_its_pulse(self):
        truth = grid(120, 0, 30)
        hits = [(t if k % 4 != 1 else t + 0.25, 1.0) for k, t in enumerate(truth)]
        core = analyse(pcm(hits, 30))
        recall, precision, errors = match(truth_between(truth, 1, 29), detected_beats(core, 1, 29))
        self.assertGreaterEqual(recall, 0.95, core["gaps"])
        self.assertGreaterEqual(precision, 0.95)
        self.assertLess(max(abs(e) for e in errors), 0.04)


class PureTests(unittest.TestCase):
    def test_align_reference_case_is_frame_484_minus_six_point_six_seven_ms(self):
        result = music.align(2.36, 18.5, "30/1")
        self.assertEqual(result["start_exact"], "807/50")
        self.assertEqual(result["frame"], 484)
        self.assertEqual(result["snapped"]["residual_ms"], -6.67)

    def test_align_with_in_point_and_speed(self):
        self.assertAlmostEqual(music.align(2.36, 18.5, "30/1", source_in=1.0, speed=0.5)["start"], 15.78)
        self.assertAlmostEqual(music.align(2.36, 18.5, "30/1", source_in=0.0, speed=2)["start"], 17.32)
        self.assertEqual(music.align(2.36, 18.5, "30/1", source_in=1.0, speed=0.5)["frame"], 473)

    def test_align_refuses_an_action_before_the_kept_range_and_a_short_source(self):
        for at in (1, 3):
            with self.assertRaises(ToolError):
                music.align(at, 8, "30/1", frames=30, source_duration=6)
        music.align(0.99, 8, "30/1", frames=30)
        with self.assertRaises(ToolError):
            music.align(3.002, 8, "30000/1001", source_in=1, speed=2, frames=30)
        with self.assertRaises(ToolError):
            music.align(2, 8, "30/1", source_duration=2)
        with self.assertRaisesRegex(ToolError, "before the kept range"):
            music.align(0.5, 10, "30/1", source_in=1.0)
        with self.assertRaisesRegex(ToolError, "past the end"):
            music.align(9, 10, "30/1", source_duration=5)
        with self.assertRaisesRegex(ToolError, "too short"):
            music.align(2.36, 18.5, "30/1", source_duration=4, frames=300)

    def test_align_offers_trim_and_retime_that_remove_the_residual(self):
        result = music.align(2.5, 18.52, "30/1", handles={"before": 0.1, "after": 0.2})
        self.assertEqual(result["frame"], 481)
        kinds = {item["kind"]: item for item in result["alternatives"]}
        self.assertEqual(kinds["trim"]["residual_ms"], 0.0)
        self.assertTrue(kinds["trim"]["usable"])
        self.assertAlmostEqual(kinds["trim"]["delta_in_ms"], 13.33, delta=0.01)
        self.assertAlmostEqual(kinds["retime"]["speed"], 2.5 / (18.52 - 481 / 30), delta=1e-4)
        far = music.align(2.36, 18.5, "30/1", handles={"before": 0.1, "after": 0.1})
        self.assertFalse(far["alternatives"][0]["usable"], "a trim to a negative in point is not offered as usable")

    def test_ramp_keeps_the_action_source_moment_for_every_curve(self):
        for curve in music.CURVES:
            with self.subTest(curve=curve):
                result = music.ramp(3.0, 1.2, 1, curve, "30/1", "muted")
                self.assertEqual(result["anchor"]["residual_ms"], 0.0)
                self.assertTrue(all(p["curve"] == "linear" for p in result["points"]))
                self.assertEqual(result["points"][0]["time"], 0.0)
                times = [p["time"] for p in result["points"]]
                self.assertEqual(times, sorted(set(times)))
        self.assertAlmostEqual(music.ramp(3.0, 1.2, 1, "constant", "30/1", "muted")["consumed_source_seconds"], 3.0)

    def test_ramp_consumption_is_the_exact_integral(self):
        points = music.ramp_points(Fraction(2), Fraction(1), Fraction(1), "slow_in")
        self.assertEqual(points, [(0, Fraction(3, 2)), (1, Fraction(1, 2)), (2, 1)])
        self.assertEqual(music._integral(points), Fraction(7, 4))
        self.assertEqual(music._cumulative(points, Fraction(1)), 1)

    def test_a_protected_peak_keeps_its_time_and_a_refusal_names_the_fix(self):
        kept = music.ramp(3.0, 1.2, 1, "anticipation", "30/1", "muted", protected=True)
        self.assertEqual(kept["anchor"]["residual_ms"], 0.0)
        with patch.object(music, "_cumulative", return_value=Fraction(0)):
            with self.assertRaisesRegex(ToolError, "protected action peak"):
                music.ramp(3.0, 1.2, 1, "constant", "30/1", "muted", protected=True)

    def test_ramp_refusals(self):
        with self.assertRaisesRegex(ToolError, "too short"):
            music.ramp(3.0, 1.2, 1, "constant", "30/1", "muted", source_in=0, source_duration=2)
        with self.assertRaisesRegex(ToolError, "grouped dialogue"):
            music.ramp(3.0, 1.2, 1, "constant", "30/1", "separate_audio", grouped=True)
        with self.assertRaisesRegex(ToolError, "anchor must lie"):
            music.ramp(3.0, 4.0, 1, "constant", "30/1", "muted")
        self.assertIn("separate_audio", music.ramp(3.0, 1.2, 1, "recovery", "30/1", "separate_audio")["sound"])

    def test_each_ramp_guard_runs_on_its_own_path_and_the_allowed_ones_pass(self):
        kept = music.ramp(3.0, 1.2, 1, "slow_in", "30/1", "muted", grouped=True)            # a grouped clip is allowed only when muted
        self.assertIn("muted", kept["sound"])
        self.assertIn("native_preview", kept)                                              # a non-linear VEGAS curve still needs a preview
        self.assertIn("never moves the sound", music.ramp(3.0, 1.2, 1, "constant", "30/1", "separate_audio")["sound"])
        music.ramp(3.0, 1.2, 1, "constant", "30/1", "muted", source_duration=3.0)          # exactly the source: allowed
        with self.assertRaisesRegex(ToolError, "too short"):
            music.ramp(3.0, 1.2, 1, "constant", "30/1", "muted", source_in=1.0, source_duration=3.5)   # 4.0 s of source needed
        self.assertEqual(music.ramp(3.0, 1.2, 1, "anticipation", "30/1", "muted", protected=True)["anchor"]["residual_frames"], 0.0)

    def test_speech_is_mapped_through_kept_ranges_and_split_at_cuts(self):
        pieces, omitted = music.speech_to_timeline([("a", 1.0, 3.0), ("b", 8.0, 9.0), ("c", 20, 21)],
                                                   [(0, 5, 10), (7, 10, 14)], shift=0.5)
        self.assertEqual(pieces[0], ("a", 11.0 + 0.5, 13.0 + 0.5))
        self.assertEqual([p for p in pieces if p[0] == "b"], [("b", 15.5, 16.5)])
        self.assertEqual(omitted, ["c"])

    def test_mix_merges_overlaps_declares_touches_and_refuses_silent_replacement(self):
        plan = music.mix("30/1", [{"id": "s1", "start": 1.0, "end": 3.0}, {"id": "s2", "start": 3.1, "end": 4.0}],
                         [{"source_start": 0, "source_end": 10, "timeline_start": 0}], length=20, attack=0.2, release=0.5)
        self.assertEqual(plan["spans"], 1)
        self.assertEqual(plan["duck"]["speech"], [{"start": 1.0, "end": 4.0}])
        self.assertEqual(plan["plan_duck"]["speech"], [{"start": 30, "end": 120}])
        self.assertEqual(plan["touched"], [[0.8, 4.5]])
        self.assertFalse(plan["balance"]["verified"])
        self.assertTrue(plan["track_wide"])
        withheld = music.mix("30/1", [{"id": "s1", "start": 1.0, "end": 2.0}], [{"source_start": 0, "source_end": 10, "timeline_start": 0}],
                             existing_automation=True)
        self.assertIsNone(withheld["duck"])
        self.assertIn("withheld", withheld["replaces"])
        cut = music.mix("30/1", [{"id": "s1", "start": 1.0, "end": 8.0}],
                        [{"source_start": 0, "source_end": 4, "timeline_start": 0}, {"source_start": 6, "source_end": 10, "timeline_start": 4}],
                        length=20, stems=True)
        self.assertEqual(cut["clipped_cues"], ["s1"])
        self.assertTrue(cut["balance"]["verified"])
        self.assertEqual(cut["release_crosses_edit"], [4.0])

    def test_mix_clips_speech_to_the_project_bounds(self):
        plan = music.mix("30/1", [{"id": "s1", "start": 8.0, "end": 9.0}], [{"source_start": 0, "source_end": 10, "timeline_start": 0}], length=8.5)
        self.assertEqual(plan["duck"]["speech"], [{"start": 8.0, "end": 8.5}])

    def test_a_spoken_ending_past_the_kept_range_is_cut_and_an_omitted_clip_is_named(self):
        kept = [{"source_start": 0, "source_end": 10, "timeline_start": 0}]
        plan = music.mix("30/1", [{"id": "tail", "start": 9.0, "end": 12.0}, {"id": "gone", "start": 30.0, "end": 31.0}], kept, length=10.5)
        self.assertEqual(plan["duck"]["speech"], [{"start": 9.0, "end": 10.0}])
        self.assertEqual(plan["omitted"], ["gone"])
        self.assertEqual(plan["clipped_cues"], ["tail"])
        self.assertEqual(plan["touched"], [[8.85, 10.8]])
        short = music.mix("30/1", [{"id": "tail", "start": 9.0, "end": 12.0}], kept, length=9.5)
        self.assertEqual(short["duck"]["speech"], [{"start": 9.0, "end": 9.5}])

    def test_measure_fit_reports_a_constant_delay_and_a_drift_separately(self):
        planned = [(f"a{k}", 2.0 + 4 * k) for k in range(6)]
        constant = music.fit(planned, sorted(p + 0.044 for _i, p in planned), 0.25)
        self.assertAlmostEqual(constant["intercept"], 0.044, places=6)
        self.assertAlmostEqual(constant["slope"], 0.0, places=6)
        drift = music.fit(planned, sorted(p + 0.001 * p / 10 for _i, p in planned), 0.25)
        self.assertAlmostEqual(drift["slope"], 0.001 / 10, places=6)
        self.assertAlmostEqual(drift["intercept"], 0.0, places=6)

    def test_measure_fit_marks_repeated_pulses_as_ambiguous(self):
        result = music.fit([("a1", 2.0), ("a2", 6.0)], [1.95, 2.02, 6.0], 0.1)
        self.assertEqual(result["ambiguous"], ["a1"])
        self.assertEqual([row[0] for row in result["rows"]], ["a2"])
        self.assertEqual(music.fit([("a1", 2.0)], [], 0.1)["unmatched"], ["a1"])

    def test_nearest_and_beats_use_the_segments_grid(self):
        doc = {"start": 0, "end": 10, "segments": [{"id": "s001", "start": 0, "end": 10, "bpm": 120, "first_beat": 0.5, "beats_per_bar": 4,
                                                     "downbeat": 0, "confidence": "high", "origin": "measured", "alternatives": []}],
               "accents": [{"time": 2.7, "strength": 0.9, "band": "low"}], "sections": []}
        rows = music.beats_of(doc, 0, 3)
        self.assertEqual([r["time"] for r in rows], [0.5, 1.0, 1.5, 2.0, 2.5])
        self.assertEqual([r["bar_position"] for r in rows], [0, 1, 2, 3, 0])
        self.assertTrue(rows[0]["downbeat"])
        near = music.nearest(doc, 2.6)
        self.assertEqual(near["beat"]["time"], 2.5)
        self.assertEqual(near["accent"]["time"], 2.7)
        self.assertIsNone(near["section"])

    def test_a_tempo_pin_recalculates_only_its_span_and_distant_segments_stay_identical(self):
        segs = [{"id": "s001", "start": 0, "end": 10, "bpm": 90, "first_beat": 0.0, "beats_per_bar": 4, "confidence": "high", "origin": "measured",
                 "alternatives": []},
                {"id": "s002", "start": 10, "end": 30, "bpm": 120, "first_beat": 10.0, "beats_per_bar": 4, "confidence": "high", "origin": "measured",
                 "alternatives": []}]
        doc = {"start": 0, "end": 30, "segments": segs, "gaps": [], "pins": [], "sections": [], "accents": []}
        new = music._apply_pin(doc, {"id": "tp1", "kind": "tempo", "time": 4.0, "end": 6.0, "bpm": 180, "by": "user"})
        self.assertEqual(new["segments"][-1], segs[1])
        self.assertEqual(new["segments"][0]["end"], 4.0)
        self.assertEqual(new["segments"][0], {**segs[0], "end": 4.0, "first_beat": 0.0})
        middle = [s for s in new["segments"] if s["id"] == "p_tp1"]
        self.assertEqual(len(middle), 1)
        self.assertEqual(middle[0]["bpm"], 180)

    def test_a_contradictory_beat_is_refused_and_the_map_is_unchanged(self):
        seg = {"id": "s001", "start": 0, "end": 20, "bpm": 120, "first_beat": 0.0, "beats_per_bar": 4, "confidence": "high", "origin": "measured",
               "alternatives": []}
        doc = {"start": 0, "end": 20, "segments": [seg], "gaps": [], "pins": [{"id": "b1", "kind": "beat", "time": 5.0, "by": "user"}],
               "sections": [], "accents": []}
        before = json.dumps(doc, sort_keys=True)
        with self.assertRaisesRegex(ToolError, "contradicts pin b1"):
            music._apply_pin(doc, {"id": "b2", "kind": "beat", "time": 5.25, "by": "user"})
        self.assertEqual(json.dumps(doc, sort_keys=True), before)
        ok = music._apply_pin(doc, {"id": "b3", "kind": "beat", "time": 5.5, "by": "user"})
        self.assertEqual(ok["segments"][0]["first_beat"], 0.0)

    def test_a_downbeat_pin_sets_the_bar_and_conflicting_downbeats_are_refused(self):
        seg = {"id": "s001", "start": 0, "end": 20, "bpm": 120, "first_beat": 0.0, "beats_per_bar": 4, "confidence": "high", "origin": "measured",
               "alternatives": []}
        doc = {"start": 0, "end": 20, "segments": [seg], "gaps": [], "pins": [], "sections": [], "accents": []}
        moved = music._apply_pin(doc, {"id": "d1", "kind": "downbeat", "time": 2.5, "by": "user"})
        bars = {row["time"]: row["downbeat"] for row in music.beats_of(moved, 0, 10)}
        self.assertTrue(bars[2.5], "the pinned beat starts the bar")
        self.assertFalse(bars[0.0] or bars[2.0] or bars[3.0], "only the beats of one bar around the pin change")
        self.assertNotIn("downbeat", moved["segments"][0], "a bar away from the pin keeps its own grid")
        with self.assertRaisesRegex(ToolError, "no pulse"):
            music._apply_pin({**doc, "segments": []}, {"id": "d2", "kind": "beat", "time": 1.0, "by": "user"})
        with self.assertRaisesRegex(ToolError, "contradicts downbeat"):
            music._apply_pin({**moved, "pins": [{"id": "d1", "kind": "downbeat", "time": 2.5, "by": "user"}]},
                             {"id": "d3", "kind": "downbeat", "time": 3.0, "by": "user"})

    def test_a_user_label_outranks_the_guess_and_an_agent_label_does_not_override_it(self):
        doc = {"sections": [{"id": "sec001", "start": 0, "end": 10, "label": "section", "confidence": "low", "origin": "inferred", "candidates": []}],
               "pins": [{"id": "l1", "kind": "section", "time": 0, "end": 10, "label": "verse", "by": "agent"},
                        {"id": "l2", "kind": "section", "time": 0, "end": 10, "label": "chorus", "by": "user"}]}
        row = music._labelled(doc)[0]
        self.assertEqual((row["label"], row["origin"], row["confidence"]), ("chorus", "user", "high"))
        with self.assertRaisesRegex(ToolError, "contradicts user label"):
            music._apply_pin({"segments": [], "gaps": [], "pins": doc["pins"][1:], "sections": []},
                             {"id": "l3", "kind": "section", "time": 0, "end": 5, "label": "drop", "by": "user"})

    def test_assign_gives_the_strongest_cue_the_accent_and_keeps_deliberate_off_beats(self):
        seg = {"id": "s001", "start": 0, "end": 10, "bpm": 120, "first_beat": 0.0, "beats_per_bar": 4, "downbeat": 0, "confidence": "high",
               "origin": "measured", "alternatives": []}
        doc = {"start": 0, "end": 10, "segments": [seg], "gaps": [], "pins": [], "sections": [],
               "accents": [{"time": 4.0, "strength": 0.9, "band": "low"}]}
        request = {"cues": [{"id": "weak", "kind": "peak", "time": 4.1}, {"id": "strong", "kind": "section", "time": 3.95, "priority": 0},
                            {"id": "keep", "kind": "fine", "time": 2.3, "off_beat": True}]}
        out = music.assign(doc, request)
        by_id = {row["id"]: row for row in out["assignments"]}
        self.assertEqual(by_id["keep"]["time"], 2.3)
        self.assertIn("deliberate off-beat", by_id["keep"]["reason"])
        self.assertEqual(by_id["strong"]["time"], 4.0)
        self.assertNotIn("weak", by_id)
        self.assertEqual([u["id"] for u in out["unassigned"]], ["weak"])
        self.assertIn("held by a stronger cue (strong)", out["unassigned"][0]["reason"])

    def test_a_cue_is_held_to_the_window_of_its_own_tempo(self):
        segs = [{"id": "s001", "start": 0, "end": 4, "bpm": 120, "first_beat": 0.0, "beats_per_bar": 4, "confidence": "high", "origin": "measured", "alternatives": []},
                {"id": "s002", "start": 4, "end": 12, "bpm": 90, "first_beat": 4.0, "beats_per_bar": 4, "confidence": "high", "origin": "measured", "alternatives": []}]
        doc = {"start": 0, "end": 12, "segments": segs, "gaps": [], "pins": [], "sections": [], "accents": [{"time": 1.0, "strength": 0.9, "band": "low"}]}
        out = music.assign(doc, {"cues": [{"id": "p", "kind": "peak", "time": 1.27}]})
        self.assertEqual(out["assignments"], [])                     # 0.27 s is outside the 0.25 s window of a 120 BPM beat
        self.assertIn("no peak point within 0.25 s", out["unassigned"][0]["reason"])

    def test_a_key_cut_on_a_map_with_no_bar_says_there_is_no_bar(self):
        segs = [{"id": "s001", "start": 0, "end": 12, "bpm": 120, "first_beat": 0.0, "beats_per_bar": 4, "confidence": "high", "origin": "measured",
                 "alternatives": []}]
        doc = {"start": 0, "end": 12, "segments": segs, "gaps": [], "pins": [], "sections": [], "accents": []}
        out = music.assign(doc, {"cues": [{"id": "k", "kind": "key_cut", "time": 4.0}]})
        self.assertIn("no bar", out["unassigned"][0]["reason"])

    def test_an_ambiguous_downbeat_keeps_four_beats_and_claims_no_bar(self):
        self.assertEqual(music._bars([1.0, 0.95, 0.7] * 8)[:2], (4, None))

    def test_a_speech_span_shifted_before_the_timeline_start_is_clipped_at_zero(self):
        pieces, omitted = music.speech_to_timeline([("a", 0.5, 2.0), ("b", 0.2, 0.5)], [(0.0, 10.0, 0.0)], shift=-1.0)
        self.assertEqual(pieces, [("a", 0.0, 1.0)])
        self.assertEqual(omitted, ["b"])

    def test_a_tempo_pin_reply_lists_each_changed_segment_once(self):
        seg = {"id": "s001", "start": 0, "end": 10, "bpm": 120, "first_beat": 0.0, "beats_per_bar": 4, "confidence": "high", "origin": "measured",
               "alternatives": []}
        doc = {"start": 0, "end": 10, "segments": [seg], "gaps": [], "pins": [], "sections": [], "accents": []}

        class Call:
            def document(self, _id, _kind):
                return doc, {}

            def put(self, _kind, fields, supersedes=None):
                return {"id": "m2"}

        reply = music._pin(Call(), {"map": "m1", "pin": {"id": "tp1", "kind": "tempo", "time": 2.0, "end": 6.0, "bpm": 180, "by": "user"}})
        self.assertEqual(reply["changed_segments"], ["s001", "p_tp1"])
        self.assertEqual(reply["unchanged_segments"], 0)

    def test_a_protected_peak_passes_on_every_built_in_curve_because_their_residual_is_zero(self):
        for curve in music.CURVES:
            with self.subTest(curve=curve):
                kept = music.ramp(3.0, 1.2, 1, curve, "30/1", "muted", protected=True)
                self.assertEqual(kept["anchor"]["residual_frames"], 0.0)

    def test_ramp_consumption_agrees_with_the_native_curve_law(self):
        from cutbridge import clocks
        for curve in music.CURVES:
            with self.subTest(curve=curve):
                points = music.ramp_points(Fraction(3), Fraction(12, 10), Fraction(1), curve)
                native = [(float(t), float(s), "linear") for t, s in points]
                self.assertAlmostEqual(clocks.consumed(native, 3.0), float(music._integral(points)), places=9)
                for at in (0.5, 1.2, 2.0):
                    self.assertAlmostEqual(clocks.consumed(native, at), float(music._cumulative(points, Fraction(at).limit_denominator(1000))), places=6)

    def test_a_phrase_pin_moves_no_grid_and_a_beat_pin_moves_one_bar(self):
        seg = {"id": "s001", "start": 0, "end": 30, "bpm": 120, "first_beat": 0.0, "beats_per_bar": 4, "confidence": "high", "origin": "measured",
               "alternatives": []}
        doc = {"start": 0, "end": 30, "segments": [seg], "gaps": [], "pins": [], "sections": [], "accents": []}
        phrase = music._apply_pin(doc, {"id": "ph1", "kind": "phrase", "time": 10.1, "by": "user"})
        self.assertEqual(phrase["segments"], doc["segments"])
        beat = music._apply_pin(doc, {"id": "b9", "kind": "beat", "time": 10.1, "by": "user"})
        self.assertEqual(music.beats_of(beat, 0, 8), music.beats_of(doc, 0, 8), "beats before the pin's bar are unchanged")
        self.assertEqual(music.beats_of(beat, 12.2, 30), music.beats_of(doc, 12.2, 30), "beats after the pin's bar are unchanged")
        moved = [s for s in beat["segments"] if s["start"] <= 10.1 < s["end"]][0]
        self.assertEqual(moved["first_beat"], 8.1, "the piece starts on the new grid at the bar's first beat")
        self.assertIn(10.1, [row["time"] for row in music.beats_of(beat, 9, 11)])


def make_wav(path, samples, rate=16000):
    """A 16-bit mono WAV of samples given at 8 kHz (upsampled by repetition for the file only)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    factor = rate // RATE
    frames = b"".join(int(v).to_bytes(2, "little", signed=True) for v in samples for _ in range(factor))
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(frames)


@unittest.skipUnless(HAVE_FFMPEG, "FFmpeg and FFprobe are needed for media tests")
class MediaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.mkdtemp()
        cls.root = Path(cls.temp)
        cls.folder = cls.root / "Pièce musicale"          # a unicode folder name
        cls.track = cls.folder / "tempo 120.wav"
        truth = grid(120, 0, 24) + grid(90, 24, 40)
        make_wav(cls.track, pcm([(t, 1.0) for t in truth], 40))
        cls.truth = truth

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.temp, ignore_errors=True)

    def setUp(self):
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        for name in ("CUTBRIDGE_CACHE_DIR", "CUTBRIDGE_OUTPUT_ROOT", "CUTBRIDGE_MEMORY"):
            os.environ.pop(name, None)
        self.bridge = Bridge(Path(tempfile.mkdtemp()) / "bridge")
        self.workspace = Path(tempfile.mkdtemp()) / "edit"
        self.bridge.call("cutbridge_direction", {"action": "init", "workspace": str(self.workspace)})

    def call(self, action, **request):
        return self.bridge.call("cutbridge_music_map", {"action": action, "workspace": str(self.workspace), "request": request})

    def test_analyze_stores_a_map_with_the_file_hash_and_it_reads_back(self):
        reply = self.call("analyze", path=str(self.track))
        self.assertGreaterEqual(reply["segments"], 2, reply)
        got = self.call("get", map=reply["map"], view="segments")
        self.assertEqual(len(got["summary"]["target"]["sha256"]), 64)
        first = got["segments"][0]
        self.assertLess(abs(first["bpm"] - 120), 1.0)
        beats = self.call("beats", map=reply["map"], start=1, end=5)
        self.assertGreater(len(beats["beats"]), 3)

    def test_a_pin_makes_a_new_version_and_the_old_id_is_still_readable(self):
        first = self.call("analyze", path=str(self.track))
        pinned = self.call("pin", map=first["map"], pin={"id": "tp1", "kind": "tempo", "time": 2, "end": 6, "bpm": 120, "by": "user"})
        self.assertEqual(pinned["supersedes"], first["map"])
        self.assertNotEqual(pinned["map"], first["map"])
        self.bridge.call("cutbridge_music_map", {"action": "get", "workspace": str(self.workspace), "request": {"map": first["map"]}})
        with self.assertRaisesRegex(ToolError, "contradicts tempo pin"):
            self.call("pin", map=pinned["map"], pin={"id": "tp2", "kind": "tempo", "time": 3, "end": 5, "bpm": 90, "by": "user"})

    def test_a_map_edited_outside_cutbridge_is_refused(self):
        reply = self.call("analyze", path=str(self.track))
        stored = self.workspace / "documents" / f"{reply['map']}.json"
        data = json.loads(stored.read_text(encoding="utf-8"))
        data["segments"][0]["bpm"] = 60.0
        stored.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaisesRegex(ToolError, "modified outside CutBridge"):
            self.call("get", map=reply["map"])

    def test_analysis_refuses_a_missing_stream_and_a_short_range(self):
        with self.assertRaisesRegex(ToolError, "stream 5 does not exist"):
            self.call("analyze", path=str(self.track), stream=5)
        with self.assertRaisesRegex(ToolError, "at least 10 s"):
            self.call("analyze", path=str(self.track), start=0, end=5)

    def test_measure_finds_a_constant_delay_of_an_impulse_track(self):
        delayed = self.root / "delayed" / "pulses.wav"
        pulses = [t + 0.044 for t in grid(60, 0, 20, offset=1.0)]
        make_wav(delayed, pcm([(t, 1.0) for t in pulses], 20))
        anchors = [{"id": f"a{k}", "time": 1.0 + k} for k in range(1, 10)]
        result = self.bridge.call("cutbridge_music_map", {"action": "measure", "request": {"path": str(delayed), "anchors": anchors}})
        self.assertFalse(result["certified"])
        self.assertGreaterEqual(result["matched"], 5, result)
        self.assertLess(abs(result["delay_ms"] - 44), 15, result)
        self.assertEqual(result["picture"]["verdict"], "no_video")

    def measure(self, path, planned, **extra):
        request = {"path": str(path), "anchors": [{"id": f"a{k}", "time": t} for k, t in enumerate(planned)], **extra}
        return self.bridge.call("cutbridge_music_map", {"action": "measure", "request": request})

    def test_flashes_and_sound_at_ntsc_rates_show_a_fixed_delay_that_the_picture_does_not(self):
        for rate in ("30000/1001", "60000/1001"):
            with self.subTest(rate=rate):
                planned = [2.0 + 2 * k for k in range(29)]
                path = make_clip(self.root / f"fixed {rate.replace('/', '_')}.mkv", rate, 60, planned, [t + 0.044 for t in planned])
                result = self.measure(path, planned)
                self.assertFalse(result["certified"])
                self.assertLess(abs(result["delay_ms"] - 44), 8, result)
                picture = result["picture"]
                self.assertEqual(picture["verdict"], "constant_delay", picture)
                self.assertLessEqual(abs(picture["delay_ms"]), picture["uncertainty_ms"] + 0.5, picture)
                self.assertEqual(result["agreement"]["verdict"], "disagree")
                self.assertLess(abs(result["agreement"]["picture_minus_sound_ms"] + 44), 25, result["agreement"])

    def test_progressive_drift_of_the_sound_is_reported_as_drift(self):
        planned = [2.0 + 2 * k for k in range(29)]
        path = make_clip(self.root / "drift.mkv", "30000/1001", 60, planned, [t + 0.02 + 0.0008 * t for t in planned])
        result = self.measure(path, planned, picture=False)
        self.assertEqual(result["verdict"], "progressive_drift", result)
        self.assertLess(abs(result["drift_ms_per_minute"] - 48), 6, result)

    def test_a_late_starting_audio_stream_is_mapped_in_file_time(self):
        truth = grid(120, 0, 25)
        path = make_clip(self.root / "late audio.mkv", "30000/1001", 30, [], truth, audio_start=0.7)
        reply = self.call("analyze", path=str(path))
        got = [row["time"] for row in self.call("beats", map=reply["map"], start=1.5, end=8)["beats"]]
        want = [t + 0.7 for t in grid(120, 0.8, 7.3)]   # file seconds 1.5 to 8
        recall, precision, errors = match(want, got)
        self.assertGreaterEqual(recall, 0.95, reply)
        self.assertLess(max(abs(e) for e in errors), 0.04)

    def test_repeated_pulses_are_refused_as_ambiguous(self):
        ticks = self.root / "ticks" / "ticks.wav"
        samples = [0] * (20 * RATE)
        for k in range(1, 200):   # clicks 100 ms apart that decay in 4 ms: a 30 ms tail (pcm) would hide the next click from the 40 ms rise
            i0 = int(0.1 * k * RATE)
            for i in range(i0, i0 + int(0.03 * RATE)):
                t = (i - i0) / RATE
                samples[i] = int(20000 * math.sin(2 * math.pi * 80 * t) * math.exp(-t / 0.004))
        make_wav(ticks, samples)
        planned = [2.0 + 0.5 * k for k in range(8)]
        result = self.measure(ticks, planned, picture=False)
        self.assertEqual(result["verdict"], "ambiguous", result)
        self.assertIsNone(result["delay_ms"])


def make_clip(path, rate, seconds, flashes, clicks, audio_start=0.0):
    """An FFmpeg file (FFV1 picture, PCM sound): a 64x36 gray picture, white on the frame nearest each flash time, and a click at each
    click time. Frames are exact at `rate` (a string such as 30000/1001). audio_start delays the sound stream's own start (-itsoffset)."""
    fps = Fraction(rate)
    frames = round(seconds * fps)
    white = {round(t * fps) for t in flashes}
    bright, dark = bytes([255]) * 64 * 36, bytes(64 * 36)
    raw = b"".join(bright if k in white else dark for k in range(frames))
    wav = path.with_suffix(".wav")
    make_wav(wav, pcm([(t, 1.0) for t in clicks], seconds))
    offset = ["-itsoffset", f"{audio_start:.3f}"] if audio_start else []
    subprocess.run([shutil.which("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "gray",
                    "-s", "64x36", "-r", rate, "-i", "-", *offset, "-i", str(wav), "-map", "0:v", "-map", "1:a", "-c:v", "ffv1", "-c:a", "pcm_s16le",
                    str(path)], input=raw, check=True, capture_output=True)
    return path


def structure(sections, seconds):
    """Mono 8 kHz samples: a sine bed at each section's level and clicks on the section's grid. sections: (start, end, bpm, bed, click,
    pattern). Pattern A accents every fourth beat; B also every third one (a second loop)."""
    events, bed = [], [0.0] * int(seconds * RATE)
    for a, b, bpm, level, click, pattern in sections:
        f1, f2, f3 = (1000, 1500, 2000) if pattern == "V" else (220, 330, 440)   # V: a verse with other partials at the same level
        for i in range(int(a * RATE), min(len(bed), int(b * RATE))):
            t = i / RATE
            bed[i] = level * (math.sin(2 * math.pi * f1 * t) + 0.7 * math.sin(2 * math.pi * f2 * t) + 0.5 * math.sin(2 * math.pi * f3 * t))
        for k, t in enumerate(grid(bpm, a, b)):
            events.append((t, click * (1.0 if k % 4 == 0 or pattern == "B" and k % 3 == 0 else 0.6)))
    clicks = pcm(events, seconds)
    return [int(max(-32767, min(32767, c + v * 20000))) for c, v in zip(clicks, bed)]


def section_edges(core):
    return sorted({round(s["start"], 3) for s in core["sections"]} | {round(s["end"], 3) for s in core["sections"]})


class StructureTests(unittest.TestCase):
    def test_a_metre_switch_splits_the_segment_at_the_bar_where_it_happens(self):
        ticks = [(i * 0.5, 1.0 if i % 4 == 0 else 0.5) for i in range(16)] + [(8.0 + i * 0.5, 1.0 if i % 3 == 0 else 0.5) for i in range(24)]
        core = analyse(pcm(ticks, 24))
        segments = core["segments"]
        self.assertEqual(len(segments), 2, segments)
        four, three = segments
        self.assertAlmostEqual(four["end"], three["start"], places=3)
        self.assertLess(abs(three["start"] - 8.0), 0.02, "the cut is at the bar where 3/4 starts (8.0 s)")
        self.assertEqual((four["beats_per_bar"], three["beats_per_bar"]), (4, 3))
        self.assertEqual((four.get("downbeat"), three.get("downbeat")), (0, 0))
        rows = music.beats_of(doc_of(core, 24), 7.6, 9.0)
        self.assertEqual([r["time"] for r in rows if r["downbeat"]], [round(three["first_beat"], 4)])
        self.assertNotIn("high", (four["confidence"], three["confidence"]), "a metre change at the edge is at most medium")

    def test_plain_metres_are_not_split(self):
        for beats, pattern in ((4, [1.0, 0.5, 0.5, 0.5]), (3, [1.0, 0.5, 0.5])):
            with self.subTest(beats=beats):
                ticks = [(i * 0.5, pattern[i % beats]) for i in range(int(30 / 0.5))]
                segments = analyse(pcm(ticks, 30))["segments"]
                self.assertEqual(len(segments), 1, segments)
                self.assertEqual(segments[0]["beats_per_bar"], beats)

    def test_sections_are_scored_against_labelled_boundaries_without_naming_them_from_level(self):
        sections = [(0, 16, 100, 0.02, 0.5, "A"), (16, 32, 100, 0.02, 0.5, "A"), (32, 40, 100, 0.002, 0.05, "A"),
                    (40, 56, 120, 0.05, 0.9, "B"), (56, 72, 120, 0.3, 1.0, "B")]
        core = analyse(structure(sections, 72), structure(sections, 72))
        edges = section_edges(core)
        level_changes = [32, 40, 56]          # boundaries where the level moves by 3 dB or more
        found = [t for t in level_changes if any(abs(e - t) <= 1.0 for e in edges)]
        self.assertEqual(found, level_changes, edges)
        interior = [e for e in edges if 0 < e < 72]
        self.assertTrue(all(any(abs(e - t) <= 1.0 for t in level_changes) for e in interior), f"edges {edges} against {level_changes}")
        for item in core["sections"]:
            self.assertEqual(item["label"], "section")
            self.assertEqual(item["origin"], "inferred")
            self.assertNotEqual(item["confidence"], "high")
        drop = next(item for item in core["sections"] if item["start"] >= 55.5)
        self.assertIn("drop", [c["label"] for c in drop["candidates"]], "a rise is a drop candidate, not a drop")
        self.assertNotIn("drop", [item["label"] for item in core["sections"]])
        # The loop at 16 s has no level change: the map cannot place that boundary, and does not claim it.
        self.assertFalse(any(abs(e - 16) <= 1.0 for e in edges), edges)

    def test_a_verse_at_the_same_level_and_a_false_drop_are_not_named_chorus(self):
        sections = [(0, 16, 100, 0.02, 0.5, "A"), (16, 32, 100, 0.02, 0.5, "V"), (32, 48, 100, 0.05, 0.9, "A"), (48, 64, 100, 0.3, 0.5, "V")]
        core = analyse(structure(sections, 64), structure(sections, 64))
        scored = music.score_boundaries([e for e in section_edges(core) if 0 < e < 64], [16, 32, 48])
        self.assertEqual(scored["hits"], [32, 48], section_edges(core))
        self.assertEqual(scored["misses"], [16], "a boundary with no level change and other content is reported as a miss, not claimed")
        drop = next(item for item in core["sections"] if item["start"] >= 47.5)
        self.assertIn("drop", [c["label"] for c in drop["candidates"]])
        self.assertNotIn("chorus", [c["label"] for item in core["sections"] for c in item["candidates"]])

    def test_a_user_label_outranks_the_guess_over_the_same_range(self):
        sections = [(0, 16, 100, 0.02, 0.5, "A"), (16, 40, 100, 0.05, 0.9, "B")]
        core = analyse(structure(sections, 40), structure(sections, 40))
        doc = doc_of(core, 40)
        doc["pins"] = [{"id": "lab1", "kind": "section", "time": 16.0, "end": 40.0, "label": "chorus", "by": "user"}]
        row = next(item for item in music._labelled(doc) if item["start"] >= 15.5)
        self.assertEqual((row["label"], row["origin"], row["confidence"]), ("chorus", "user", "high"))

    def test_beats_are_continuous_across_every_analysis_window_without_double_counting(self):
        truth = grid(120, 0, 60)
        core = analyse(pcm([(t, 1.0) for t in truth], 60))
        found = detected_beats(core, 0.5, 59.5)
        recall, precision, errors = match(truth_between(truth, 0.5, 59.5), found)
        self.assertGreaterEqual(recall, 0.98)
        self.assertGreaterEqual(precision, 0.98)
        self.assertTrue(all(b - a > 0.4 for a, b in zip(found, found[1:])), "two beats closer than 0.4 s: one pulse counted twice")
        for border in range(4, 57, 4):   # the 8 s analysis windows start every 4 s
            pair = [(a, b) for a, b in zip(found, found[1:]) if a < border < b]
            self.assertEqual(len(pair), 1, border)
            self.assertLess(abs((pair[0][1] - pair[0][0]) - 0.5), 0.02, border)

    def test_a_half_time_reading_is_corrected_by_a_tempo_pin_and_distant_beats_stay(self):
        clicks = [(float(k), 1.0) for k in range(30)]      # one kick every second: read as 60 bpm, the pulse is 120
        core = analyse(pcm(clicks, 30))
        before = [s for s in core["segments"] if s["start"] <= 10 < s["end"]]
        self.assertTrue(before and abs(before[0]["bpm"] - 60) < 0.6, core["segments"])
        doc = doc_of(core, 30)
        pinned = music._apply_pin(doc, {"id": "tp1", "kind": "tempo", "time": 4.0, "end": 28.0, "bpm": 120, "by": "user"})
        inside = [r["time"] for r in music.beats_of(pinned, 4.0, 28.0)]
        recall, precision, errors = match(grid(120, 4.0, 28.0), inside)
        self.assertGreaterEqual(recall, 0.98)
        self.assertGreaterEqual(precision, 0.98)
        self.assertLess(max(abs(e) for e in errors), 0.02)
        self.assertEqual(music.beats_of(pinned, 0, 3.9), music.beats_of(doc, 0, 3.9), "beats before the pin are unchanged")
        self.assertEqual(music.beats_of(pinned, 28.1, 30), music.beats_of(doc, 28.1, 30), "beats after the pin are unchanged")

    def test_a_beat_pin_moves_only_its_bar_of_an_analysed_segment(self):
        core = analyse(pcm([(t, 1.0) for t in grid(120, 0, 30)], 30))
        doc = doc_of(core, 30)
        moved = music._apply_pin(doc, {"id": "d1", "kind": "downbeat", "time": 12.5, "by": "user"})
        self.assertEqual(music.beats_of(moved, 0, 9), music.beats_of(doc, 0, 9), "bars far from the pin keep their beats")
        self.assertTrue(any(r["downbeat"] and abs(r["time"] - 12.5) < 0.01 for r in music.beats_of(moved, 10, 15)))


class EdgeTests(unittest.TestCase):
    """Confidence at a tempo or metre edge (F3) and the boundary score of sections (F6): pure rules with known answers."""

    @staticmethod
    def seg(start, end, bpm, beats=4, confidence="high"):
        return {"start": start, "end": end, "bpm": bpm, "beats_per_bar": beats, "confidence": confidence}

    def test_confidence_falls_at_a_tempo_or_metre_edge_and_not_inside_a_steady_pulse(self):
        segments = [self.seg(0, 8, 120), self.seg(8, 16, 60), self.seg(16, 24, 60, beats=3), self.seg(24, 32, 60, beats=3)]
        music._edge_caps(segments)
        self.assertEqual([s["confidence"] for s in segments], ["medium", "medium", "medium", "high"])

    def test_a_near_tempo_change_is_not_an_edge(self):
        segments = [self.seg(0, 8, 120), self.seg(8, 16, 123)]
        music._edge_caps(segments)
        self.assertEqual([s["confidence"] for s in segments], ["high", "high"])

    def test_boundaries_are_scored_as_hits_misses_and_extra(self):
        scored = music.score_boundaries([16.2, 32.5, 60.0], [16, 32, 48], tolerance=1.0)
        self.assertEqual(scored, {"hits": [16, 32], "misses": [48], "extra": [60.0]})
        self.assertEqual(music.score_boundaries([10.0, 10.2], [10.0])["extra"], [10.2], "one edge matches one boundary")


class ScaleTests(unittest.TestCase):
    """Long material: the time of a ten-minute file, and a background analysis that is cancelled."""

    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.mkdtemp()
        cls.long = Path(cls.temp) / "ten minutes.wav"
        make_wav(cls.long, pcm([(t, 1.0) for t in grid(120, 0, 600)], 600), rate=RATE)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.temp, ignore_errors=True)

    def setUp(self):
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        for name in ("CUTBRIDGE_CACHE_DIR", "CUTBRIDGE_OUTPUT_ROOT", "CUTBRIDGE_MEMORY"):
            os.environ.pop(name, None)
        self.bridge = Bridge(Path(tempfile.mkdtemp()) / "bridge")
        self.workspace = Path(tempfile.mkdtemp()) / "edit"
        self.bridge.call("cutbridge_direction", {"action": "init", "workspace": str(self.workspace)})

    def call(self, action, **request):
        return self.bridge.call("cutbridge_music_map", {"action": action, "workspace": str(self.workspace), "request": request})

    def all_pages(self, action, key, **request):
        rows, cursor = [], None
        while True:
            arguments = {"action": action, "workspace": str(self.workspace), "request": request, "limit": 200, **({"cursor": cursor} if cursor else {})}
            reply = self.bridge.call("cutbridge_music_map", arguments)
            rows += reply[key]
            cursor = reply["next_cursor"]
            if not cursor:
                return rows

    @unittest.skipUnless(HAVE_FFMPEG, "FFmpeg and FFprobe are needed for media tests")
    def test_a_ten_minute_file_is_analysed_within_the_time_budget(self):
        started = time.perf_counter()
        reply = self.call("analyze", path=str(self.long))
        seconds = time.perf_counter() - started
        self.assertLess(seconds, 40, f"analysis took {seconds:.1f} s")
        beats = [row["time"] for row in self.all_pages("beats", "beats", map=reply["map"], start=30, end=570)]
        recall, precision, errors = match(grid(120, 30, 570), beats)
        self.assertGreaterEqual(recall, 0.98, reply)
        self.assertGreaterEqual(precision, 0.98)
        self.assertEqual(reply["segments"], 1, reply)

    @unittest.skipUnless(HAVE_FFMPEG, "FFmpeg and FFprobe are needed for media tests")
    def test_a_background_analysis_stops_when_cancelled_and_stores_no_map(self):
        started = self.call("analyze", path=str(self.long), background=True)
        job = started.get("job_id") or started.get("id")
        self.assertIn(started["state"], ("pending", "running"), started)
        self.bridge.cancel_analysis(job)
        deadline = time.monotonic() + 60
        status = self.bridge.job_status(job)
        while status["state"] == "running" and time.monotonic() < deadline:
            time.sleep(0.2)
            status = self.bridge.job_status(job)
        self.assertEqual(status["state"], "failed", status)
        self.assertIn("cancelled before the map was stored", status.get("error", ""), status)
        self.assertFalse(any(info.get("type") == "music_map" for info in Workspace(self.workspace, self.bridge.home).index().values()))

    @unittest.skipUnless(HAVE_FFMPEG, "FFmpeg and FFprobe are needed for media tests")
    def test_a_video_only_file_is_refused_with_the_reason(self):
        silent = Path(self.temp) / "picture only.mkv"
        subprocess.run([shutil.which("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "color=c=gray:s=64x36:d=2",
                        "-an", "-c:v", "ffv1", str(silent)], check=True, capture_output=True)
        with self.assertRaisesRegex(ToolError, "audio"):
            self.call("analyze", path=str(silent))


class PackageTests(unittest.TestCase):
    """The same request through the CLI and the MCP server, a changed music file or anchor, and a per-band measure."""

    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.mkdtemp()
        cls.root = Path(cls.temp)
        cls.track = cls.root / "structure.wav"
        cls.sections = [(0, 16, 100, 0.02, 0.5, "A"), (16, 32, 100, 0.02, 0.5, "A"), (32, 40, 100, 0.002, 0.05, "A"),
                        (40, 56, 120, 0.05, 0.9, "B"), (56, 72, 120, 0.3, 1.0, "B")]
        make_wav(cls.track, structure(cls.sections, 72), rate=RATE)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.temp, ignore_errors=True)

    def setUp(self):
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        for name in ("CUTBRIDGE_CACHE_DIR", "CUTBRIDGE_OUTPUT_ROOT", "CUTBRIDGE_MEMORY"):
            os.environ.pop(name, None)
        self.bridge = Bridge(Path(tempfile.mkdtemp()) / "bridge")
        self.workspace = Path(tempfile.mkdtemp()) / "edit"
        self.bridge.call("cutbridge_direction", {"action": "init", "workspace": str(self.workspace)})

    def call(self, action, **request):
        return self.bridge.call("cutbridge_music_map", {"action": action, "workspace": str(self.workspace), "request": request})

    @unittest.skipUnless(HAVE_FFMPEG, "FFmpeg and FFprobe are needed for media tests")
    def test_the_cli_and_the_mcp_server_return_the_same_chorus(self):
        mapped = self.call("analyze", path=str(self.track))
        labelled = self.call("label", map=mapped["map"], start=40.0, end=56.0, label="chorus", by="user")["map"]
        arguments = {"action": "get", "workspace": str(self.workspace), "request": {"map": labelled, "view": "sections"}}
        request_file = self.root / "request.json"
        request_file.write_text(json.dumps(arguments), encoding="utf-8")
        env = {**os.environ, "PYTHONPATH": str(ROOT), "CUTBRIDGE_MEMORY": str(self.root / "memory")}
        done = subprocess.run([sys.executable, "-m", "cutbridge", "--home", str(self.bridge.home), "--call", "cutbridge_music_map",
                               "--arguments-file", str(request_file)], capture_output=True, text=True, env=env, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        cli = [row for row in json.loads(done.stdout)["sections"] if row["label"] == "chorus"]
        server = MCPServer(self.bridge)
        server.initialized = True
        server.presence = SimpleNamespace(touch=lambda *args, **kwargs: None, data={"model": None, "model_source": None, "client_label": "test",
                                                                                     "client_name": "test"})
        answer = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "cutbridge_music_map", "arguments": arguments}})
        self.assertFalse(answer["result"]["isError"], answer)
        mcp = [row for row in json.loads(answer["result"]["content"][0]["text"])["sections"] if row["label"] == "chorus"]
        self.assertEqual(len(cli), 1, cli)
        self.assertEqual(cli, mcp)
        self.assertLess(abs(cli[0]["start"] - 40.0), 1.0)
        self.assertEqual((cli[0]["origin"], cli[0]["confidence"]), ("user", "high"))

    @unittest.skipUnless(HAVE_FFMPEG, "FFmpeg and FFprobe are needed for media tests")
    def test_a_changed_anchor_or_music_file_makes_a_plan_that_names_the_map_stale(self):
        track = self.root / "changing.wav"
        make_wav(track, structure(self.sections, 72), rate=RATE)
        first = self.call("analyze", path=str(track))["map"]
        ws = Workspace(self.workspace, self.bridge.home)
        body = {"inputs": {"music_map": first}, "sources": []}
        self.assertEqual(edit_plan.stale(ws, body), [])
        pinned = self.call("pin", map=first, pin={"id": "tp1", "kind": "tempo", "time": 2, "end": 6, "bpm": 100, "by": "user"})["map"]
        found = edit_plan.stale(Workspace(self.workspace, self.bridge.home), body)
        self.assertEqual([row["input"] for row in found], ["music_map"], found)
        body["inputs"]["music_map"] = pinned
        self.assertEqual(edit_plan.stale(Workspace(self.workspace, self.bridge.home), body), [])
        make_wav(track, structure(self.sections, 60), rate=RATE)
        reasons = edit_plan.stale(Workspace(self.workspace, self.bridge.home), body)
        self.assertEqual([row["input"] for row in reasons], ["music_map"], reasons)
        self.assertIn("changed", reasons[0]["why"])

    @unittest.skipUnless(HAVE_FFMPEG, "FFmpeg and FFprobe are needed for media tests")
    def test_a_per_band_measure_finds_each_band_and_names_the_hats_that_leak_into_mid(self):
        rate, rng = 16000, random.Random(5)
        seconds = 24.0
        out = [0.0] * int(seconds * rate)
        truth = {"low": [], "mid": [], "high": []}

        def burst(t0, freq, decay, amp, noise=False):
            i0 = int(t0 * rate)
            for i in range(i0, min(len(out), i0 + int(0.4 * rate))):
                u = (i - i0) / rate
                out[i] += amp * (rng.uniform(-1, 1) if noise else math.sin(2 * math.pi * freq * u)) * math.exp(-u / decay)
        for k, t in enumerate(grid(120, 0.25, seconds - 0.5)):
            if k % 4 in (0, 2):
                burst(t, 60, 0.12, 0.9)
                truth["low"].append(t)
            if k % 4 in (1, 3):
                burst(t, 800, 0.06, 0.5)
                truth["mid"].append(t)
            for hat in (t, t + 0.25):
                burst(hat, 0, 0.02, 0.25, noise=True)
                truth["high"].append(hat)
        track = self.root / "bands.wav"
        track.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(track), "wb") as w:
            w.setnchannels(1), w.setsampwidth(2), w.setframerate(rate)
            w.writeframes(b"".join(int(max(-1, min(1, v)) * 32000).to_bytes(2, "little", signed=True) for v in out))
        found = media.transients(track, self.bridge.media_cache())
        hats = truth["high"]
        for band in ("low", "mid", "high"):
            times = [row["time"] for row in found["hits"][band]]
            recall, precision, errors = match(truth[band], times, tolerance=0.03)
            self.assertGreaterEqual(recall, 0.95, band)
            self.assertLess(max(abs(e) for e in errors), 0.03, band)
            if band != "mid":
                self.assertGreaterEqual(precision, 0.95, band)
        unmatched = [t for t in (row["time"] for row in found["hits"]["mid"]) if not any(abs(t - s) <= 0.03 for s in truth["mid"])]
        explained = sum(1 for t in unmatched if any(abs(t - h) <= 0.03 for h in hats))
        self.assertGreater(len(unmatched), 0)
        self.assertGreaterEqual(explained / len(unmatched), 0.9, "mid hits that are not snares should be the hats that leak into the band")


def make_vfr_clip(path, seconds, flash_frames):
    """An FFmpeg file (FFV1 picture, PCM sound) on a 30 fps frame grid whose frames sit at irregular times: frame k is shown at
    (k + 0.4 * (k mod 2)) / 30 s. A white frame at each index of flash_frames, a click at its time. Returns the flash times."""
    def at(k):
        return (k + 0.4 * (k % 2)) / 30
    frames = round(seconds * 30)
    bright, dark = bytes([255]) * 64 * 36, bytes(64 * 36)
    raw = b"".join(bright if k in flash_frames else dark for k in range(frames))
    wav = path.with_suffix(".wav")
    make_wav(wav, pcm([(at(k), 1.0) for k in flash_frames], seconds))
    subprocess.run([shutil.which("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "gray",
                    "-s", "64x36", "-r", "30", "-i", "-", "-i", str(wav), "-map", "0:v", "-map", "1:a", "-vf", "setpts=(N+0.4*mod(N\\,2))/(30*TB)",
                    "-fps_mode", "passthrough", "-c:v", "ffv1", "-c:a", "pcm_s16le", str(path)], input=raw, check=True, capture_output=True)
    return [at(k) for k in flash_frames]


class SyncTests(unittest.TestCase):
    """Progressive drift at 60000/1001 and a variable frame clock, measured against planned flashes and clicks."""

    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.mkdtemp()
        cls.root = Path(cls.temp)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.temp, ignore_errors=True)

    def setUp(self):
        self.bridge = Bridge(Path(tempfile.mkdtemp()) / "bridge")

    def measure(self, path, planned, **extra):
        request = {"path": str(path), "anchors": [{"id": f"a{k}", "time": t} for k, t in enumerate(planned)], **extra}
        return self.bridge.call("cutbridge_music_map", {"action": "measure", "request": request})

    @unittest.skipUnless(HAVE_FFMPEG, "FFmpeg and FFprobe are needed for media tests")
    def test_progressive_drift_at_59_94_is_reported_as_drift_while_the_picture_stays_put(self):
        planned = [2.0 + 2 * k for k in range(29)]
        path = make_clip(self.root / "drift 60.mkv", "60000/1001", 60, planned, [t + 0.02 + 0.0008 * t for t in planned])
        result = self.measure(path, planned)
        self.assertFalse(result["certified"])
        self.assertEqual(result["verdict"], "progressive_drift", result)
        self.assertLess(abs(result["drift_ms_per_minute"] - 48), 6, result)
        picture = result["picture"]
        self.assertEqual(picture["verdict"], "constant_delay", picture)
        self.assertLessEqual(abs(picture["delay_ms"]), picture["uncertainty_ms"] + 0.5, picture)
        self.assertEqual(result["agreement"]["verdict"], "disagree", result["agreement"])

    @unittest.skipUnless(HAVE_FFMPEG, "FFmpeg and FFprobe are needed for media tests")
    def test_an_irregular_frame_clock_is_measured_on_its_own_times(self):
        path = self.root / "irregular.mkv"
        planned = make_vfr_clip(path, 30, set(range(30, 900, 60)))
        result = self.measure(path, planned)
        # Each flash is read at its own frame time (ffprobe's pts through showinfo): a constant 30 fps reading would miss by up to 13 ms.
        self.assertEqual(result["picture"]["verdict"], "constant_delay", result["picture"])
        self.assertLess(abs(result["picture"]["delay_ms"]), 2, result["picture"])
        self.assertLess(result["picture"]["residual_spread_ms"], 2, result["picture"])
        self.assertEqual(result["verdict"], "constant_delay", result)
        self.assertLess(abs(result["delay_ms"]), 5, result)
        self.assertEqual(result["agreement"]["verdict"], "agree", result["agreement"])


class GridTests(unittest.TestCase):
    """The variable map against the constant grid (media.beat_grid) on a gradual drift and an abrupt 90-to-120 change."""

    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.mkdtemp()
        cls.root = Path(cls.temp)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.temp, ignore_errors=True)

    def setUp(self):
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        for name in ("CUTBRIDGE_CACHE_DIR", "CUTBRIDGE_OUTPUT_ROOT", "CUTBRIDGE_MEMORY"):
            os.environ.pop(name, None)
        self.bridge = Bridge(Path(tempfile.mkdtemp()) / "bridge")
        self.workspace = Path(tempfile.mkdtemp()) / "edit"
        self.bridge.call("cutbridge_direction", {"action": "init", "workspace": str(self.workspace)})

    def scores(self, found, truth):
        recall, precision, errors = match(truth_between(truth, 1, 29), [t for t in found if 1 <= t < 29])
        return {"recall": round(recall, 3), "precision": round(precision, 3), "max_ms": round(max(abs(e) for e in errors) * 1000, 1) if errors else None}

    @unittest.skipUnless(HAVE_FFMPEG, "FFmpeg and FFprobe are needed for media tests")
    def test_the_map_follows_the_drift_and_the_abrupt_change_where_the_constant_grid_cannot(self):
        cases = {"drift": ramp_beats(110, 115, 30), "abrupt": grid(90, 0, 15) + grid(120, 15, 30)}
        for name, truth in cases.items():
            with self.subTest(case=name):
                path = self.root / f"{name}.wav"
                make_wav(path, pcm([(t, 1.0) for t in truth], 30), rate=RATE)
                mapped = self.bridge.call("cutbridge_music_map", {"action": "analyze", "workspace": str(self.workspace), "request": {"path": str(path)}})
                rows = self.bridge.call("cutbridge_music_map", {"action": "beats", "workspace": str(self.workspace),
                                                                "request": {"map": mapped["map"], "start": 1, "end": 29}, "limit": 200})
                map_scores = self.scores([row["time"] for row in rows["beats"]], truth)
                constant = self.bridge.call("cutbridge_beat_grid", {"path": str(path), "start": 0, "end": 30, "bpm_min": 60, "bpm_max": 200})
                grid_scores = self.scores(constant["beats"], truth)
                self.assertGreaterEqual(map_scores["recall"], 0.95, (name, map_scores, grid_scores))
                self.assertGreaterEqual(map_scores["precision"], 0.95, (name, map_scores))
                self.assertLess(map_scores["max_ms"], 40, (name, map_scores, grid_scores))
                self.assertLess(grid_scores["recall"], map_scores["recall"] - 0.3, (name, map_scores, grid_scores))


class NearestTests(unittest.TestCase):
    def test_nearest_accepts_a_map_without_accents_or_sections(self):
        doc = {"start": 0, "end": 10, "segments": [{"id": "s001", "start": 0, "end": 10, "bpm": 120, "first_beat": 0.5, "beats_per_bar": 4,
                                                     "confidence": "high", "origin": "measured", "alternatives": []}]}
        near = music.nearest(doc, 2.6)
        self.assertEqual(near["beat"]["time"], 2.5)
        self.assertIsNone(near["accent"])
        self.assertIsNone(near["section"])


class TempoAmbiguityTests(unittest.TestCase):
    """F3: the tempo table of the sweep (BPM 60-180, accents, offsets, noise), in its few cases that now hold, and the fixes it needed."""

    def test_a_beat_on_the_cut_stays_on_the_grid(self):
        seg = {"start": 0.0, "end": 16.0, "bpm": 120.001, "first_beat": 0.0075, "beats_per_bar": 4, "score": 1.0, "confidence": "high",
               "origin": "measured", "alternatives": []}
        cut = 0.0075 + 16 * 60 / 120.001   # a beat of the grid, as _beat_times makes it; the period is not exact in binary
        piece = music._cut(seg, cut, 16.0)
        self.assertAlmostEqual(piece["first_beat"], cut, places=3)

    def test_touching_pieces_of_one_grid_are_one_pulse(self):
        a = {"id": "", "start": 0.0, "end": 10.0, "bpm": 65.0, "first_beat": 0.1, "beats_per_bar": 4, "downbeat": 0, "score": 0.9,
             "confidence": "high", "origin": "measured", "alternatives": []}
        b = {**a, "start": 10.0, "end": 20.0, "first_beat": 0.1 + 11 * 60 / 65, "downbeat": 1, "confidence": "medium"}   # 11 beats on: the bar starts on the next one
        segments, gaps = music._join([dict(a), dict(b)], [])
        self.assertEqual(len(segments), 1, segments)
        self.assertEqual((segments[0]["start"], segments[0]["end"], segments[0]["confidence"]), (0.0, 20.0, "medium"))
        self.assertEqual(len(music._join([dict(a), {**b, "downbeat": 0}], [])[0]), 2)       # bars that start on other beats are a cut
        loose = {key: value for key, value in a.items() if key != "downbeat"}
        joined = music._join([{**loose, "bars_unknown": "no accent pattern"}, dict(b)], [])[0]
        self.assertEqual([(seg["downbeat"], "bars_unknown" in seg) for seg in joined], [(0, False)])   # the piece that measured the bars gives them
        other = {**b, "beats_per_bar": 3, "downbeat": 1}   # a metre change is a cut, not one pulse
        self.assertEqual(len(music._join([dict(a), dict(other)], [])[0]), 2)

    def test_a_first_beat_in_the_first_envelope_step_does_not_crash(self):
        ev = [(t, 1.0 if k % 4 == 0 else 0.5) for k, t in enumerate(grid(160, 0, 30, 0.4))]
        core = analyse(pcm(ev, 30))
        self.assertTrue(core["segments"] or core["gaps"])

    def test_the_sweep_cases_that_hold_read_one_tempo_without_a_wrong_high_reading(self):
        # 600 tracks were read when this was written: 95 % as one pulse, none wrong with high confidence. Before the tempo of a window was fitted
        # through its peaks, and an attack measured by its whole rise, 35 % were.
        for bpm, accents, offset in ((60, (1.0,), 0.0), (100, (1.0,), 0.21), (120, (1.0, 0.5, 0.5, 0.5), 0.0), (140, (1.0, 0.5, 0.8, 0.5), 0.4),
                                     (90, (1.0, 0.5, 0.5, 0.5), 0.0), (105, (1.0, 0.5, 0.5, 0.5), 0.4), (80, (1.0, 0.5, 0.5, 0.5), 0.0),
                                     (130, (1.0, 0.4, 0.4), 0.21)):
            with self.subTest(bpm=bpm, accents=accents, offset=offset):
                ev = [(t, accents[k % len(accents)]) for k, t in enumerate(grid(bpm, 0, 30, offset))]
                segments = analyse(pcm(ev, 30))["segments"]
                self.assertEqual(len(segments), 1, segments)
                self.assertLess(abs(segments[0]["bpm"] / bpm - 1), 0.005, segments)
                if accents[1:] and max(accents[1:]) == min(accents[1:]):   # one strong beat a bar: the pattern is the bar, wherever it starts
                    self.assertEqual((segments[0]["beats_per_bar"], segments[0]["downbeat"]), (len(accents), round((offset - segments[0]["first_beat"]) * bpm / 60) % len(accents)), segments)

    def test_one_attack_has_one_strength_wherever_it_falls_between_two_envelope_steps(self):
        core = analyse(pcm([(t, 1.0) for t in grid(105, 0, 20, 0.4)], 20))
        strengths = [item["strength"] for item in core["accents"][1:-1]]
        self.assertGreater(min(strengths), 0.95 * max(strengths), (min(strengths), max(strengths)))


if __name__ == "__main__":
    unittest.main()
