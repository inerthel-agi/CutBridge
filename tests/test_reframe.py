"""Reframing (lot G): geometry by hand, the solver against exhaustive search, keys checked on every frame, and the tool on FFmpeg clips.

Simulated tests use temporary folders and synthetic focus grids. Media tests generate small clips with FFmpeg (skipped when it is missing).
No VEGAS, no personal media. Clips are written under an accented folder to exercise unicode paths.
"""

import itertools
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
from fractions import Fraction as F
from pathlib import Path
from unittest.mock import patch

from cutbridge import analysis, editorial, reframe
from cutbridge.bridge import Bridge
from cutbridge.schemas import ToolError
from cutbridge.server import MCPServer

INF = float("inf")
HAVE_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
os.environ.pop("CUTBRIDGE_CACHE_DIR", None)


def region(rid, **fields):
    """A region as the request schema gives it (domain source, hard, user, high certainty unless given)."""
    return {"id": rid, "kind": fields.pop("kind", "subject"), "domain": fields.pop("domain", "source"), "hard": fields.pop("hard", True),
            "origin": fields.pop("origin", "user"), "certainty": fields.pop("certainty", "high"), **fields}


def grid(moving=(), static=(), rows=4, cols=6):
    """A focus grid as frame_stats returns it: motion for moving cells, combined share for the rest (static cells are bright)."""
    motion = [[0.0] * cols for _ in range(rows)]
    combined = [[0.0] * cols for _ in range(rows)]
    for r, c in moving:
        motion[r][c], combined[r][c] = 4.0, 0.5
    for r, c in static:
        combined[r][c] = 1.0
    total = sum(sum(row) for row in motion) or 1.0
    return {"motion": motion if any(any(row) for row in motion) else [[0.0] * cols for _ in range(rows)],
            "shares": {"combined": [[v / (sum(sum(r) for r in combined) or 1.0) for v in row] for row in combined],
                       "motion": [[v / total for v in row] for row in motion]}}


def ctx_for(width=1920, height=1080, out=(1080, 1920), fps=30):
    ctx = reframe.frame_window(reframe.geometry(width, height), *out)
    ctx["fps"] = F(fps)
    return ctx


LIMITS = dict(reframe.DEFAULT_LIMITS)


class GeometryTests(unittest.TestCase):
    def test_rotated_and_non_square_pixels_round_trip_exactly(self):
        for rotation in (0, 90, 180, 270):
            g = reframe.geometry(720, 576, rotation, "4/3")
            dw, dh = g["display"]
            self.assertEqual((dw, dh), (F(960), F(576)) if rotation in (0, 180) else (F(576), F(960)))
            for x, y in ((0, 0), (720, 576), (360, 288), (100, 7)):
                X, Y = reframe.to_display(g, x, y)
                self.assertTrue(0 <= X <= dw and 0 <= Y <= dh)
                self.assertEqual(reframe.to_stored(g, X, Y), (F(x), F(y)))

    def test_clockwise_quarter_turn_sends_the_top_left_corner_to_the_top_right(self):
        g = reframe.geometry(720, 576, 90)
        self.assertEqual(reframe.to_display(g, 0, 0), (F(576), F(0)))
        self.assertEqual(reframe.to_display(g, 720, 0), (F(576), F(720)))

    def test_formats_keep_their_aspect_with_even_dimensions(self):
        self.assertEqual(reframe.output_size("16:9", 1920), (1920, 1080))
        self.assertEqual(reframe.output_size("9:16"), (1080, 1920))
        self.assertEqual(reframe.output_size("4:5", 1080), (1080, 1350))
        self.assertEqual(reframe.output_size("1:1"), (1080, 1080))
        self.assertEqual(reframe.output_size("2.39:1", 1920), (1920, 804))     # 1920 * 100 / 239 = 803.3, nearest even
        for name in reframe.FORMATS:
            width, height = reframe.output_size(name, 640)
            self.assertEqual((width % 2, height % 2), (0, 0))

    def test_invalid_sizes_are_refused_with_the_reason(self):
        for call, pattern in ((lambda: reframe.geometry(0, 1080), "not valid"), (lambda: reframe.geometry(1920, 1080, 45), "Rotation 45"),
                              (lambda: reframe.geometry(1920, 1080, 0, "0/1"), "positive"), (lambda: reframe.geometry(1920, 1080, 0, "abc"), "not a ratio"),
                              (lambda: reframe.output_size("9:16", 1081), "even"), (lambda: reframe.output_size("3:1"), "not one of")):
            with self.subTest(pattern=pattern), self.assertRaisesRegex(ToolError, pattern):
                call()

    def test_an_output_whose_height_leaves_the_record_limits_is_refused(self):
        for name, width in (("2.39:1", 16), ("9:16", 8192)):   # heights 6 and 14564 pixels
            with self.subTest(name=name, width=width), self.assertRaisesRegex(ToolError, "pixels high"):
                reframe.output_size(name, width)

    def test_the_window_is_the_largest_of_the_output_aspect_and_never_stretches(self):
        ctx = ctx_for()
        self.assertEqual((ctx["axis"], round(ctx["win"], 3), round(ctx["slack"], 3)), (0, 607.5, 1312.5))
        self.assertEqual(ctx["win"] / ctx["dh"], 1080 / 1920)                  # window aspect equals the output aspect exactly
        self.assertAlmostEqual(ctx_for(out=(1920, 1080))["slack"], 0.0)
        self.assertEqual(ctx_for(out=(1080, 1080))["slack"], 840.0)
        flat = ctx_for(out=(1920, 804))                                        # wider than the display: the window slides vertically
        self.assertEqual((flat["axis"], flat["win"], flat["slack"]), (1, 804.0, 276.0))


class RegionTests(unittest.TestCase):
    def test_source_rects_are_display_units_and_output_rects_stay_fractions(self):
        g = reframe.geometry(1920, 1080)
        source, output = reframe.regions_norm([region("a", rect={"x": 0.5, "y": 0.25, "width": 0.1, "height": 0.5}),
                                               region("b", domain="output", kind="captions", rect={"x": 0, "y": 0.8, "width": 1, "height": 0.2})], g)
        self.assertEqual(source["rect"], (960.0, 270.0, 192.0, 540.0))
        self.assertEqual(output["rect"], (0.0, 0.8, 1.0, 0.2))

    def test_a_hard_region_without_position_is_flagged_for_review(self):
        g = reframe.geometry(1920, 1080)
        self.assertTrue(reframe.regions_norm([region("lost")], g)[0]["unknown"])
        self.assertFalse(reframe.regions_norm([region("soft", hard=False)], g)[0]["unknown"])

    def test_moving_regions_interpolate_and_keep_occlusion(self):
        g = reframe.geometry(1920, 1080)
        moving = reframe.regions_norm([region("m", points=[{"at": 0, "x": 0.0, "y": 0.5, "width": 0.1, "height": 0.1},
                                                          {"at": 2, "x": 0.5, "y": 0.5, "width": 0.1, "height": 0.1, "visible": False},
                                                          {"at": 4, "x": 0.5, "y": 0.5, "width": 0.1, "height": 0.1}])], g)[0]
        rect, visible = reframe.region_at(moving, 1.0)
        self.assertEqual((round(rect[0], 3), visible), (480.0, True))
        self.assertEqual(reframe.region_at(moving, 3.0)[1], False)             # the point at 2 s is hidden until the next point
        self.assertIsNone(reframe.region_at(reframe.regions_norm([region("s", span={"start": 0, "end": 1}, rect={"x": 0, "y": 0, "width": 0.1, "height": 0.1})], g)[0], 1.5))

    def test_malformed_regions_are_refused(self):
        g = reframe.geometry(1920, 1080)
        rect = {"x": 0.1, "y": 0.1, "width": 0.1, "height": 0.1}
        for items, pattern in (([region("x", rect=rect), region("x", rect=rect)], "unique"),
                               ([region("x", rect=rect, points=[{"at": 0, "x": 0, "y": 0}])], "not both"),
                               ([region("x", rect={"x": 0.95, "y": 0, "width": 0.1, "height": 0.1})], "leaves its frame"),
                               ([region("x", rect=rect, span={"start": 2, "end": 1})], "end after"),
                               ([region("x", points=[{"at": 1, "x": 0, "y": 0}, {"at": 1, "x": 0.1, "y": 0}])], "share one time")):
            with self.subTest(pattern=pattern), self.assertRaisesRegex(ToolError, pattern):
                reframe.regions_norm(items, g)


class SolverTests(unittest.TestCase):
    def test_the_search_finds_the_cheapest_admissible_path_found_by_exhaustive_enumeration(self):
        rng = random.Random(11)
        for case in range(40):
            n, count = rng.randint(2, 5), rng.randint(2, 4)
            times = [0.0]
            for _ in range(n - 1):
                times.append(times[-1] + rng.choice([0.25, 0.5, 1.0]))
            costs = [[INF if rng.random() < 0.25 else round(rng.random(), 3) for _ in range(count)] for _ in range(n)]
            for row in costs:
                if all(v == INF for v in row):
                    row[0] = 0.5
            hold = [False] + [rng.random() < 0.2 for _ in range(n - 1)]
            lim = None if case % 4 == 0 else {"v": rng.uniform(0.3, 2.0), "a": rng.uniform(0.2, 4.0)}
            best = None
            for path in itertools.product(range(count), repeat=n):
                total = reframe.path_cost(list(path), costs, times, 1.0, 10.0, lim, hold, 0.05)
                if total is not None and (best is None or total < best):
                    best = total
            path, cost = reframe.search(costs, times, 1.0, 10.0, lim, hold, 0.05)
            with self.subTest(case=case):
                if best is None:
                    self.assertIsNone(path)
                else:
                    self.assertAlmostEqual(cost, best, places=9)
                    self.assertAlmostEqual(reframe.path_cost(path, costs, times, 1.0, 10.0, lim, hold, 0.05), cost, places=9)

    def test_a_moving_subject_behind_a_static_scoreboard_is_followed_and_the_scoreboard_does_not_pull(self):
        ctx = ctx_for()
        chunks = [reframe.focus_cells(grid(moving=[(1, 5), (2, 5)], static=[(0, 0), (1, 0)]))] * 4   # subject at the right, scoreboard at the left
        g = reframe.geometry(1920, 1080)
        shot = reframe.build_shot(ctx, g, ("s001", F(0), F(4)), [], chunks, 0.5, LIMITS)
        self.assertEqual(shot["status"], "solved")
        subject = 5.5 / 6 * 1920
        for sample in shot["samples"]:
            offset = sample["u"] * ctx["slack"]
            self.assertTrue(offset <= subject <= offset + ctx["win"] + 1e-6, sample)

    def test_a_static_picture_stays_at_the_centre(self):
        ctx = ctx_for()
        chunks = [reframe.focus_cells(grid())] * 4
        shot = reframe.build_shot(ctx, reframe.geometry(1920, 1080), ("s001", F(0), F(2)), [], chunks, 0.5, LIMITS)
        self.assertEqual({s["u"] for s in shot["samples"]}, {0.5})

    def test_two_hard_regions_that_no_window_holds_are_named_with_alternatives(self):
        ctx = ctx_for()
        g = reframe.geometry(1920, 1080)
        regions = reframe.regions_norm([region("left", rect={"x": 0.02, "y": 0.3, "width": 0.05, "height": 0.3}),
                                        region("right", rect={"x": 0.9, "y": 0.3, "width": 0.05, "height": 0.3})], g)
        shot = reframe.build_shot(ctx, g, ("s001", F(0), F(2)), regions, [reframe.focus_cells(grid())] * 4, 0.5, LIMITS)
        self.assertEqual((shot["status"], shot["conflict"]), ("infeasible", ["left", "right"]))
        choices = {a["choice"]: a for a in shot["alternatives"]}
        self.assertIn("fit_bars", choices)
        self.assertEqual(choices["drop:left"]["status"], "solved")                 # with left a preference, right alone is held

    def test_a_shot_that_needs_more_keys_than_vegas_takes_is_split_and_its_frames_count_as_missed(self):
        ctx = ctx_for()
        g = reframe.geometry(1920, 1080)
        flips = [{"at": 0.5 * k, "x": 0.0 if k % 2 == 0 else 0.9, "y": 0.4, "width": 0.05, "height": 0.2} for k in range(20)]
        regions = reframe.regions_norm([region("flip", points=flips)], g)
        shot = reframe.build_shot(ctx, g, ("s001", F(0), F(10)), regions, [reframe.focus_cells(grid())] * 4, 0.5, LIMITS)
        self.assertEqual(shot["status"], "split")
        self.assertEqual(shot["keys"], [])
        self.assertEqual((shot["measure"]["missed"], shot["measure"]["required"]), (shot["measure"]["required"], shot["measure"]["required"]))
        self.assertGreater(shot["measure"]["keys_needed"], reframe.MAX_KEYS)

    def test_a_hard_region_inside_the_reserved_caption_zone_is_a_named_conflict(self):
        ctx = ctx_for()
        g = reframe.geometry(1920, 1080)
        regions = reframe.regions_norm([region("face", rect={"x": 0.4, "y": 0.85, "width": 0.05, "height": 0.1}),
                                        region("captions", kind="captions", domain="output", hard=False, origin="metadata",
                                               rect={"x": 0, "y": 0.8, "width": 1, "height": 0.2})], g)
        shot = reframe.build_shot(ctx, g, ("s001", F(0), F(2)), regions, [reframe.focus_cells(grid())] * 4, 0.5, LIMITS)
        self.assertEqual((shot["status"], shot["conflict"]), ("infeasible", ["face", "captions"]))

    def test_a_static_hard_region_is_held_in_every_frame(self):
        ctx = ctx_for()
        g = reframe.geometry(1920, 1080)
        regions = reframe.regions_norm([region("edge", rect={"x": 0.8, "y": 0.3, "width": 0.05, "height": 0.3})], g)
        shot = reframe.build_shot(ctx, g, ("s001", F(0), F(3)), regions, [reframe.focus_cells(grid())] * 4, 0.5, LIMITS)
        self.assertEqual((shot["status"], shot["measure"]["missed"], shot["measure"]["required"]), ("solved", 0, 90))
        self.assertLessEqual(len(shot["keys"]), 16)

    def test_occlusion_holds_the_window_for_the_hold_time_and_no_longer(self):
        ctx = ctx_for()
        g = reframe.geometry(1920, 1080)
        regions = reframe.regions_norm([region("m", points=[{"at": 0, "x": 0.1, "y": 0.4, "width": 0.05, "height": 0.2},
                                                          {"at": 1.0, "x": 0.1, "y": 0.4, "width": 0.05, "height": 0.2, "visible": False},
                                                          {"at": 2.5, "x": 0.8, "y": 0.4, "width": 0.05, "height": 0.2}])], g)
        shot = reframe.build_shot(ctx, g, ("s001", F(0), F(3)), regions, [reframe.focus_cells(grid())] * 4, 0.5, LIMITS)
        u = [s["u"] for s in shot["samples"]]
        self.assertEqual((u[2], u[3]), (u[3], u[4]))                             # 1.0, 1.5 and 2.0 s: held
        self.assertNotEqual(u[4], u[5])                                          # after the hold the window moves to the subject again

    def test_a_speed_limit_that_conflicts_with_a_hard_region_is_reported_and_the_region_is_kept(self):
        ctx = ctx_for()
        g = reframe.geometry(1920, 1080)
        regions = reframe.regions_norm([region("jump", points=[{"at": 0, "x": 0.0, "y": 0.4, "width": 0.05, "height": 0.2},
                                                              {"at": 0.5, "x": 0.9, "y": 0.4, "width": 0.05, "height": 0.2}])], g)
        shot = reframe.build_shot(ctx, g, ("s001", F(0), F(1)), regions, [reframe.focus_cells(grid())] * 4, 0.5, LIMITS)
        self.assertIn(shot["status"], ("relaxed", "split"))
        self.assertTrue(any("limit" in note for note in shot["notes"]))
        for sample, region_x in zip(shot["samples"], (0.0, 0.9)):
            offset = sample["u"] * ctx["slack"]
            self.assertTrue(offset - 1e-6 <= region_x * 1920 and region_x * 1920 + 96 <= offset + ctx["win"] + 1e-6, sample)

    def test_a_wide_output_slides_vertically_and_holds_a_lower_region(self):
        ctx = ctx_for(out=(1920, 804))                                           # 2.39:1 from 16:9: the window slides along y
        g = reframe.geometry(1920, 1080)
        low = reframe.regions_norm([region("low", rect={"x": 0.4, "y": 0.8, "width": 0.1, "height": 0.1})], g)
        shot = reframe.build_shot(ctx, g, ("s001", F(0), F(2)), low, [reframe.focus_cells(grid())] * 4, 0.5, LIMITS)
        self.assertEqual((shot["status"], shot["measure"]["missed"]), ("solved", 0))
        for sample in shot["samples"]:
            offset = sample["u"] * ctx["slack"]
            self.assertTrue(offset <= 864 + 1e-6 and 972 <= offset + ctx["win"] + 1e-6, sample)

    def test_a_cut_starts_and_ends_keys_on_the_shot_frames(self):
        ctx = ctx_for()
        g = reframe.geometry(1920, 1080)
        shot = reframe.build_shot(ctx, g, ("s002", F(1), F(2)), [], [reframe.focus_cells(grid())] * 4, 0.5, LIMITS)
        self.assertEqual((shot["keys"][0]["t"], shot["keys"][-1]["t"]), ("1", "59/30"))

    def test_a_review_shot_names_the_unpositioned_region_first(self):
        g = reframe.geometry(1920, 1080)
        regions = reframe.regions_norm([region("hudbox")], g)
        shot = reframe.build_shot(ctx_for(), g, ("s001", F(0), F(1)), regions, [reframe.focus_cells(grid())] * 4, 0.5, LIMITS)
        self.assertEqual(shot["status"], "review")
        self.assertIn("hudbox", shot["notes"][0])


class KeyTests(unittest.TestCase):
    def test_keys_stay_exact_on_every_frame_at_24_30_and_60_fps(self):
        for fps in (24, 30, 60):
            frames = 4 * fps
            values = [0.3 + 0.1 * math.sin(k / fps * 0.7) for k in range(frames)]
            keys, worst = reframe.reduce_keys(values, {0, frames - 1}, lambda k, v: True, 0.001)
            expanded = reframe.expand(keys, [values[k] for k in keys], frames)
            with self.subTest(fps=fps):
                self.assertEqual((keys[0], keys[-1]), (0, frames - 1))
                self.assertLessEqual(max(abs(a - b) for a, b in zip(expanded, values)), 0.001 + 1e-12)
                self.assertLessEqual(worst, 0.001)
                self.assertLess(len(keys), frames)

    def test_a_straight_move_needs_two_keys_and_a_mandatory_frame_is_always_a_key(self):
        values = [0.1 * k for k in range(11)]
        self.assertEqual(reframe.reduce_keys(values, set(), lambda k, v: True, 0.001)[0], [0, 10])
        keys = reframe.reduce_keys(values, {5}, lambda k, v: True, 0.001)[0]
        self.assertIn(5, keys)

    def test_a_cut_inside_an_event_is_never_interpolated_across(self):
        values = [0.2] * 10 + [0.6] * 10
        keys = reframe.reduce_keys(values, {9, 10}, lambda k, v: True, 0.001)[0]
        self.assertEqual((9 in keys, 10 in keys), (True, True))
        expanded = reframe.expand(keys, [values[k] for k in keys], 20)
        self.assertEqual((expanded[9], expanded[10]), (0.2, 0.6))

    def test_every_frame_of_a_moving_hard_region_is_held_by_its_keys(self):
        for fps in (24, 30, 60):
            ctx = ctx_for(fps=fps)
            g = reframe.geometry(1920, 1080)
            regions = reframe.regions_norm([region("walk", points=[{"at": 0, "x": 0.2, "y": 0.4, "width": 0.05, "height": 0.2},
                                                                  {"at": 4, "x": 0.6, "y": 0.4, "width": 0.05, "height": 0.2}])], g)
            shot = reframe.build_shot(ctx, g, ("s001", F(0), F(4)), regions, [reframe.focus_cells(grid())] * 4, 0.5, LIMITS)
            with self.subTest(fps=fps):
                self.assertEqual((shot["status"], shot["measure"]["missed"]), ("solved", 0))
                indexes = [round(float(F(k["t"]) * ctx["fps"])) for k in shot["keys"]]
                offsets = [reframe.to_display(g, k["x"], k["y"])[0] for k in shot["keys"]]
                values = reframe.expand(indexes, offsets, shot["measure"]["frames"])
                for frame, value in enumerate(values):
                    rect, _ = reframe.region_at(regions[0], frame / fps)
                    self.assertTrue(value - 1e-6 <= rect[0] and rect[0] + rect[2] <= value + ctx["win"] + 1e-6, (fps, frame))

    def test_a_stored_key_never_drops_a_pixel_the_window_covers(self):
        ctx = ctx_for()
        g = reframe.geometry(1920, 1080)
        for offset in (0.0004, 12.3456, 1199.9996, 1199.0005):
            x, y, w, h = reframe._stored_key(g, ctx, offset)                 # rotation 0, square pixels: stored equals display
            with self.subTest(offset=offset):
                self.assertLessEqual(x, offset + 1e-9)
                self.assertGreaterEqual(x + w, offset + ctx["win"] - 1e-9)
                self.assertEqual(round(w, 3), w)


@unittest.skipUnless(HAVE_FFMPEG, "FFmpeg is not installed")
class MediaTests(unittest.TestCase):
    """Generated clips: 320x180, 30 fps, 4 s. A red subject moves from x = 30 to x = 280 (centre); a white scoreboard stays at the top left."""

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
        self.folder = self.root / "edit" / "reframe"
        self.folder.mkdir(parents=True)
        self.bridge.call("cutbridge_direction", {"action": "init", "workspace": str(self.folder)})
        self.media = self.root / "Médias é"                                       # accented folder: unicode paths
        self.media.mkdir()
        self.clip = self.make_clip(self.media / "gameplay.mp4")
        self.call = editorial.Call(self.bridge, "cutbridge_reframe", {"action": "propose", "workspace": str(self.folder)}, {"agent": "test"}, 0)

    def make_clip(self, path, width=320, height=180, seconds=4, fps=30, subject=True):
        hud = "drawbox=x=10:y=10:w=110:h=30:color=white:t=fill"
        command = [shutil.which("ffmpeg"), "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"color=c=black:s={width}x{height}:r={fps}:d={seconds}"]
        if subject:   # drawbox ignores t in this build; an overlay takes its position from t
            command += ["-f", "lavfi", "-i", f"color=c=red:s=40x40:r={fps}:d={seconds}", "-filter_complex",
                        f"[0:v]{hud}[base];[base][1:v]overlay=x='10+62.5*t':y=100:shortest=1[v]", "-map", "[v]"]
        else:
            command += ["-vf", hud]
        command += ["-c:v", "mpeg4", "-q:v", "3", "-pix_fmt", "yuv420p", str(path)]
        subprocess.run(command, check=True, timeout=120, stdin=subprocess.DEVNULL)
        return path

    def propose(self, path, fmt="9:16", **extra):
        return self.bridge.call("cutbridge_reframe", {"action": "propose", "workspace": str(self.folder),
                                                      "request": {"path": str(path), "format": {"name": fmt}, "cuts": [], **extra}})

    def document(self, doc_id):
        return self.call.document(doc_id, "reframe")

    def plan(self, width=1080, height=1920, frames=60, rate="30/1", items=None):
        stat = self.clip.stat()
        fields = {"title": "test plan", "purpose": "build", "timeline": {"rate": rate, "length": frames, "width": width, "height": height},
                  "sources": [{"key": "src1", "path": str(self.clip), "bytes": stat.st_size, "modified_ns": str(stat.st_mtime_ns)}],
                  "tracks": [{"key": "v1", "type": "video", "order": 0, "role": "picture"}],
                  "items": items or [{"id": "i1", "kind": "clip", "track": "v1", "source": "src1", "in": "0", "start": 0, "frames": frames, "speed": 1}],
                  "inputs": {}}
        return self.call.put("edit_plan", fields)["id"]

    def subject_at(self, t):
        return 30 + 62.5 * t, 120                                                 # centre of the red box, stored pixels

    def test_an_unregioned_subject_is_followed_and_the_scoreboard_does_not_hold_the_window(self):
        result = self.propose(self.clip)
        self.assertEqual(result["shots"], {"total": 1, "solved": 1})
        doc, _ = self.document(result["proposal"])
        slack = 320 - 180 * 9 / 16
        inside = 0
        for sample in doc["shots"][0]["samples"]:
            t = float(F(sample["t"]))
            offset = sample["u"] * slack
            cx, _ = self.subject_at(t)
            inside += offset <= cx <= offset + 180 * 9 / 16
        self.assertGreaterEqual(inside / len(doc["shots"][0]["samples"]), 0.9)
        self.assertGreater(doc["shots"][0]["samples"][-1]["u"], 0.5)          # the last samples are on the right, where the subject is

    def test_a_pinned_subject_is_held_in_every_frame_and_the_keys_check_out(self):
        points = [{"at": round(0.5 * k, 1), "x": round((10 + 62.5 * 0.5 * k) / 320, 6), "y": 100 / 180, "width": 40 / 320, "height": 40 / 180}
                  for k in range(8)]
        result = self.propose(self.clip, regions=[region("subject", points=points)])
        doc, _ = self.document(result["proposal"])
        shot = doc["shots"][0]
        self.assertEqual(shot["status"], "solved")
        self.assertEqual(shot["measure"]["missed"], 0)
        self.assertGreater(shot["measure"]["required"], 100)
        self.assertLessEqual(len(shot["keys"]), 16)
        frames = shot["measure"]["frames"]
        indexes = [round(float(F(k["t"]) * F(30))) for k in shot["keys"]]
        offsets = [k["x"] for k in shot["keys"]]
        values = reframe.expand(indexes, offsets, frames)
        for frame, value in enumerate(values):
            left = (10 + 62.5 * frame / 30) / 320 * 320
            self.assertTrue(value - 1e-6 <= left and left + 40 <= value + 180 * 9 / 16 + 1e-6, frame)

    def test_a_proposal_that_cannot_hold_two_edges_offers_a_matte_alternative_and_supersedes_only_that_shot(self):
        edges = [region("left", rect={"x": 0.0, "y": 0.3, "width": 0.05, "height": 0.3}), region("right", rect={"x": 0.95, "y": 0.3, "width": 0.05, "height": 0.3})]
        first = self.propose(self.clip, regions=edges)
        doc, _ = self.document(first["proposal"])
        shot = doc["shots"][0]
        self.assertEqual((shot["status"], shot["conflict"]), ("infeasible", ["left", "right"]))
        chosen = self.bridge.call("cutbridge_reframe", {"action": "alternatives", "workspace": str(self.folder),
                                                        "request": {"proposal": first["proposal"], "shot": shot["id"], "choose": "fit_bars"}})
        newer, _ = self.document(chosen["proposal"])
        self.assertEqual(newer["shots"][0]["status"], "matte")
        self.assertEqual(newer["choices"][0]["choice"], "fit_bars")
        self.assertEqual((chosen["measure"]["coverage"], chosen["measure"]["max_move"]), (1.0, 0.0))   # both edges fit the whole picture
        self.assertTrue(0 < chosen["measure"]["picture_share"] <= 1)
        self.assertIn("letterboxed", chosen["measure"]["not_measured"])
        self.assertEqual(self.document(first["proposal"])[1].get("superseded_by"), chosen["proposal"])
        with self.assertRaisesRegex(ToolError, "not an alternative"):
            self.bridge.call("cutbridge_reframe", {"action": "alternatives", "workspace": str(self.folder),
                                                   "request": {"proposal": chosen["proposal"], "shot": shot["id"], "choose": "drop:left"}})

    def test_compiled_keys_hold_the_pinned_subject_on_every_frame_and_the_parent_plan_is_untouched(self):
        points = [{"at": round(0.5 * k, 1), "x": round((10 + 62.5 * 0.5 * k) / 320, 6), "y": 100 / 180, "width": 40 / 320, "height": 40 / 180}
                  for k in range(8)]
        proposal = self.propose(self.clip, regions=[region("subject", points=points)])["proposal"]
        parent = self.plan(width=1080, height=1920)
        parent_before = self.call.document(parent, "edit_plan")[0]
        result = self.bridge.call("cutbridge_reframe", {"action": "compile", "workspace": str(self.folder),
                                                        "request": {"proposal": proposal, "plan": parent}})
        self.assertEqual(result["compiled"][0]["item"], "i1")
        fork, _ = self.call.document(result["plan"], "edit_plan")
        self.assertEqual(self.call.document(parent, "edit_plan")[0], parent_before)
        keys = fork["items"][0]["crop"]
        self.assertLessEqual(len(keys), 16)
        frames = fork["items"][0]["frames"]
        values = reframe.expand([k["frame"] for k in keys], [k["x"] for k in keys], frames)
        for frame, value in enumerate(values):
            left = (10 + 62.5 * frame / 30)
            self.assertTrue(value - 1e-6 <= left and left + 40 <= value + 180 * 9 / 16 + 1e-6, frame)
        self.assertEqual(fork["inputs"]["reframe"], proposal)
        with self.assertRaisesRegex(ToolError, "crop_replaces"):
            self.bridge.call("cutbridge_reframe", {"action": "compile", "workspace": str(self.folder),
                                                   "request": {"proposal": proposal, "plan": result["plan"]}})

    def test_a_clips_own_sound_takes_no_crop(self):
        proposal = self.propose(self.clip, regions=[region("subject", points=[{"at": at, "x": 0.4, "y": 0.4, "width": 0.1, "height": 0.2} for at in (0, 3)])])["proposal"]
        parent = self.call.document(self.plan(width=1080, height=1920), "edit_plan")[0]
        fields = {key: value for key, value in parent.items() if key in ("title", "purpose", "timeline", "sources", "tracks", "items", "inputs")}
        picture = parent["items"][0]
        fields["tracks"] = [*fields["tracks"], {"key": "sound", "type": "audio", "order": 0, "role": "ambience"}]
        fields["items"] = [{**picture, "group": "g1"}, {**{key: picture[key] for key in ("kind", "source", "in", "start", "frames")}, "id": "i1_sound", "track": "sound", "group": "g1"}]
        with_sound = self.call.put("edit_plan", fields)["id"]
        result = self.bridge.call("cutbridge_reframe", {"action": "compile", "workspace": str(self.folder), "request": {"proposal": proposal, "plan": with_sound}})
        self.assertEqual([row["item"] for row in result["compiled"]], ["i1"])
        items = self.call.document(result["plan"], "edit_plan")[0]["items"]
        self.assertEqual(["crop" in item for item in items], [True, False])

    def test_compiled_keys_follow_a_sped_up_item_on_every_frame(self):
        proposal = self.propose(self.clip, regions=[region("subject", points=self.pinned_points())])["proposal"]
        items = [{"id": "i1", "kind": "clip", "track": "v1", "source": "src1", "in": "0", "start": 0, "frames": 60, "speed": 2}]
        result = self.bridge.call("cutbridge_reframe", {"action": "compile", "workspace": str(self.folder),
                                                        "request": {"proposal": proposal, "plan": self.plan(width=1080, height=1920, items=items)}})
        keys = self.call.document(result["plan"], "edit_plan")[0]["items"][0]["crop"]
        values = reframe.expand([k["frame"] for k in keys], [k["x"] for k in keys], 60)
        for frame, value in enumerate(values):
            left = 10 + 62.5 * (frame * 2 / 30)                                  # two source frames per timeline frame
            self.assertTrue(value - 1e-6 <= left and left + 40 <= value + 180 * 9 / 16 + 1e-6, frame)

    def test_formats_fork_the_plan_per_delivery_and_leave_the_parent_size_alone(self):
        parent = self.plan(width=1920, height=1080)
        forks = self.bridge.call("cutbridge_reframe", {"action": "formats", "workspace": str(self.folder),
                                                       "request": {"plan": parent, "formats": [{"name": "9:16"}, {"name": "1:1"}]}})["forks"]
        self.assertEqual([(f["width"], f["height"]) for f in forks], [(1080, 1920), (1080, 1080)])
        self.assertEqual(self.call.document(parent, "edit_plan")[0]["timeline"]["width"], 1920)
        self.assertEqual(self.call.document(forks[0]["plan"], "edit_plan")[0]["inputs"]["variant"], "portrait")

    def test_a_fork_for_another_format_drops_the_parent_crop_keys_and_compile_solves_its_own(self):
        points = self.pinned_points()
        portrait_proposal = self.propose(self.clip, regions=[region("subject", points=points)])["proposal"]
        portrait = self.bridge.call("cutbridge_reframe", {"action": "compile", "workspace": str(self.folder),
                                                          "request": {"proposal": portrait_proposal, "plan": self.plan(width=1080, height=1920)}})["plan"]
        reply = self.bridge.call("cutbridge_reframe", {"action": "formats", "workspace": str(self.folder),
                                                       "request": {"plan": portrait, "formats": [{"name": "16:9"}]}})
        fork = reply["forks"][0]
        self.assertEqual(fork["stripped_crop"], ["i1"])
        self.assertFalse(any("crop" in item for item in self.call.document(fork["plan"], "edit_plan")[0]["items"]))
        self.assertIn("crop", self.call.document(portrait, "edit_plan")[0]["items"][0])          # the parent keeps its keys
        self.assertIn("checked by vegas_preflight", reply["render"])
        landscape_proposal = self.propose(self.clip, fmt="16:9", regions=[region("subject", points=points)])["proposal"]
        solved = self.bridge.call("cutbridge_reframe", {"action": "compile", "workspace": str(self.folder),
                                                        "request": {"proposal": landscape_proposal, "plan": fork["plan"]}})
        self.assertEqual(solved["compiled"][0]["item"], "i1")
        self.assertIn("crop", self.call.document(solved["plan"], "edit_plan")[0]["items"][0])

    def test_verify_projects_a_pinned_subject_onto_a_portrait_render_and_counts_the_safe_area_checks(self):
        points = [{"at": round(0.5 * k, 1), "x": round((10 + 62.5 * 0.5 * k) / 320, 6), "y": 100 / 180, "width": 40 / 320, "height": 40 / 180}
                  for k in range(8)]
        proposal = self.propose(self.clip, regions=[region("subject", points=points)])["proposal"]
        right = self.make_clip(self.media / "portrait_pinned.mp4", width=1080, height=1920, seconds=1, fps=5, subject=False)
        reply = self.bridge.call("cutbridge_reframe", {"action": "verify", "workspace": str(self.folder), "request": {"path": str(right), "proposal": proposal}})
        self.assertTrue(reply["geometry_ok"])
        self.assertIsNone(reply["subject_checks"])                                # no plan: no render pixels were checked
        declared = reply["declared_geometry"]
        self.assertEqual(declared["subject_checks"], 9)                           # nine times across one shot, one hard region
        self.assertLessEqual(declared["problem_count"], 20)                       # so the list shows every problem
        self.assertEqual(declared["subject_outside_safe"], len([p for p in reply["problems"] if p["axis"] == "subject"]))

    def test_verify_checks_the_frames_on_both_sides_of_each_cut_as_well_as_the_sampled_ones(self):
        still = self.make_still(self.media / "cut_still.mp4")
        self.clip = still
        subject = region("subject", rect={"x": 100 / 320, "y": 60 / 180, "width": 40 / 320, "height": 40 / 180})
        proposal = self.propose(still, cuts=[2.0], regions=[subject])["proposal"]
        doc, _ = self.document(proposal)
        self.assertEqual(len(doc["shots"]), 2)
        keys = [shot["keys"][0] for shot in doc["shots"]]
        self.assertEqual(keys[0]["x"], keys[1]["x"], "one window for both shots, so one render covers them")
        render = self.media / "cut_render.mp4"                         # 4 s: render_of cuts to 2 s
        self.ffmpeg("-i", str(still), "-vf", f"crop={keys[0]['width']}:{keys[0]['height']}:{keys[0]['x']}:0,scale=144:256",
                    "-c:v", "mpeg4", "-q:v", "3", "-pix_fmt", "yuv420p", str(render))
        reply = self.verify(render, proposal, self.plan(width=144, height=256, frames=120, rate="30/1"))
        # frames 0, 59 and 60 (the cut, both sides) and 119; the sampled middle frame 60 is the cut itself, so 4 frames, not 3
        self.assertEqual((reply["pixels"]["checked"], reply["pixels"]["located"], reply["pixels"]["not_located"]), (4, 4, []))

    def test_a_file_that_is_not_video_is_refused_with_a_tool_error(self):
        broken = self.media / "broken.mp4"
        broken.write_bytes(b"not a video at all")
        with self.assertRaises(ToolError):
            self.propose(broken)

    def test_a_render_of_the_wrong_size_is_a_geometry_problem(self):
        proposal = self.propose(self.clip, regions=[])["proposal"]
        right = self.make_clip(self.media / "portrait.mp4", width=1080, height=1920, seconds=1, fps=5, subject=False)
        wrong = self.make_clip(self.media / "landscape.mp4", width=320, height=180, seconds=1, fps=5, subject=False)
        good = self.bridge.call("cutbridge_reframe", {"action": "verify", "workspace": str(self.folder), "request": {"path": str(right), "proposal": proposal}})
        bad = self.bridge.call("cutbridge_reframe", {"action": "verify", "workspace": str(self.folder), "request": {"path": str(wrong), "proposal": proposal}})
        self.assertTrue(good["geometry_ok"])
        self.assertEqual((bad["geometry_ok"], bad["problems"][0]["axis"]), (False, "geometry"))
        self.assertIsNone(good["readability"]["measured"])
        self.assertTrue(good["readability"]["human_review"])

    def ffmpeg(self, *args):
        subprocess.run([shutil.which("ffmpeg"), "-y", "-loglevel", "error", *args], check=True, timeout=120, stdin=subprocess.DEVNULL)

    def pinned_points(self):
        return [{"at": round(0.5 * k, 1), "x": round((10 + 62.5 * 0.5 * k) / 320, 6), "y": 100 / 180, "width": 40 / 320, "height": 40 / 180} for k in range(8)]

    def test_a_rotated_file_is_keyed_in_its_display_orientation(self):
        turned = self.media / "turned.mp4"
        self.ffmpeg("-display_rotation:v:0", "270", "-i", str(self.clip), "-c", "copy", str(turned))   # a clockwise quarter turn, as a phone writes it
        reply = self.bridge.call("cutbridge_reframe", {"action": "propose", "workspace": str(self.folder),
                                                       "request": {"path": str(turned), "format": {"name": "16:9", "width": 180}, "cuts": []}})
        doc, _ = self.document(reply["proposal"])
        geo = doc["geometry"]
        self.assertEqual((geo["width"], geo["height"], geo["rotation"]), (320, 180, 90))
        self.assertEqual((float(F(geo["display_width"])), float(F(geo["display_height"]))), (180.0, 320.0))
        shot = doc["shots"][0]
        frames = shot["measure"]["frames"]
        indexes = [round(float(F(k["t"]) * F(30))) for k in shot["keys"]]
        left = reframe.expand(indexes, [k["x"] for k in shot["keys"]], frames)          # the window in stored pixels: a band along x here
        width = reframe.expand(indexes, [k["width"] for k in shot["keys"]], frames)
        inside = sum(left[f] - 1e-6 <= 10 + 62.5 * f / 30 and 10 + 62.5 * f / 30 + 40 <= left[f] + width[f] + 1e-6 for f in range(frames))
        # 0.8, not 0.9: the 6 x 4 focus grid has 80 pixel rows here, so the window can sit a cell off near the clip end (a limit, see G.md).
        # The wrong quarter turn holds the subject in about 0.1 of the frames, so this still tells the two apart.
        self.assertGreaterEqual(inside / frames, 0.8)

    def test_a_non_square_pixel_file_keeps_its_pixel_aspect_in_the_display(self):
        wide = self.media / "sar.mp4"
        self.ffmpeg("-i", str(self.clip), "-vf", "setsar=4/3", "-c:v", "mpeg4", "-q:v", "3", "-pix_fmt", "yuv420p", str(wide))
        doc, _ = self.document(self.propose(wide)["proposal"])
        self.assertEqual(doc["geometry"]["pixel_aspect"], "4/3")
        self.assertAlmostEqual(float(F(doc["geometry"]["display_width"])), 320 * 4 / 3, places=2)
        self.assertEqual(doc["shots"][0]["status"], "solved")

    def test_a_variable_rate_source_is_kept_for_review_and_compile_refuses_it(self):
        real = analysis.clock

        def variable(path, cache):
            clock = real(path, cache)
            clock["video"] = {**clock["video"], "variable": True}
            return clock

        with patch.object(analysis, "clock", variable):
            proposal = self.propose(self.clip, regions=[])["proposal"]
        doc, _ = self.document(proposal)
        self.assertTrue(doc["geometry"]["variable_rate"])
        self.assertTrue(any("variable frame rate" in note for note in doc["review"]))
        with self.assertRaisesRegex(ToolError, "variable frame rate"):
            self.bridge.call("cutbridge_reframe", {"action": "compile", "workspace": str(self.folder), "request": {"proposal": proposal, "plan": self.plan()}})

    def test_a_cancelled_proposal_writes_nothing(self):
        request = {"path": str(self.clip), "format": {"name": "9:16"}, "cuts": []}
        with self.assertRaisesRegex(ToolError, "Cancelled"):
            reframe._store_proposal(self.call, request, lambda *_: None, lambda: True)
        self.assertIsNone(self.call.latest("reframe")[0])

    def test_a_background_proposal_becomes_a_stored_document_when_its_job_completes(self):
        started = self.bridge.call("cutbridge_reframe", {"action": "propose", "workspace": str(self.folder),
                                                         "request": {"path": str(self.clip), "format": {"name": "9:16"}, "cuts": [], "background": True}})
        self.assertEqual(started["state"], "running")
        job = started["job_id"]
        state, deadline = self.bridge.job_status(job), time.monotonic() + 120
        while state["state"] == "running" and time.monotonic() < deadline:
            time.sleep(0.2)
            state = self.bridge.job_status(job)
        self.assertEqual(state["state"], "completed")
        self.assertEqual(self.document(state["result"]["proposal"])[0]["source"]["path"], str(self.clip))

    def test_five_formats_fork_at_once_with_their_own_sizes(self):
        parent = self.plan(width=1920, height=1080)
        names = ["16:9", "9:16", "1:1", "4:5", "2.39:1"]
        reply = self.bridge.call("cutbridge_reframe", {"action": "formats", "workspace": str(self.folder),
                                                       "request": {"plan": parent, "formats": [{"name": name} for name in names]}})
        forks = reply["forks"]
        self.assertIn("vegas_preflight", reply["render"])
        self.assertEqual([(f["format"], f["width"], f["height"]) for f in forks],
                         [("16:9", 1920, 1080), ("9:16", 1080, 1920), ("1:1", 1080, 1080), ("4:5", 1080, 1350), ("2.39:1", 1920, 804)])
        self.assertEqual(len({f["plan"] for f in forks}), 5)
        self.assertEqual(self.call.document(parent, "edit_plan")[0]["timeline"]["width"], 1920)

    def test_inspect_lists_every_unsolved_shot_and_shows_one_shot_in_full(self):
        edges = [region("left", rect={"x": 0.0, "y": 0.3, "width": 0.05, "height": 0.3}), region("right", rect={"x": 0.95, "y": 0.3, "width": 0.05, "height": 0.3})]
        proposal = self.propose(self.clip, regions=edges)["proposal"]
        reply = self.bridge.call("cutbridge_reframe", {"action": "inspect", "workspace": str(self.folder), "request": {"proposal": proposal}})
        self.assertEqual([(u["shot"], u["status"]) for u in reply["unsolved"]], [("s001", "infeasible")])
        row = reply["rows"][0]
        self.assertEqual((reply["total"], row["keys"]), (1, 0))
        self.assertGreater(row["coverage_loss"], 0)                                     # the centre window misses one of the two edges
        self.assertIn("fit_bars", row["alternatives"])
        full = self.bridge.call("cutbridge_reframe", {"action": "inspect", "workspace": str(self.folder), "request": {"proposal": proposal, "shot": "s001"}})
        self.assertEqual((full["shot"]["conflict"], full["shot"]["status"]), (["left", "right"], "infeasible"))
        self.assertTrue(full["shot"]["samples"])
        with self.assertRaisesRegex(ToolError, "has no shot"):
            self.bridge.call("cutbridge_reframe", {"action": "inspect", "workspace": str(self.folder), "request": {"proposal": proposal, "shot": "s009"}})

    def test_a_pinned_subject_is_held_while_a_second_subject_crosses_the_frame(self):
        crossing = self.media / "crossing.mp4"
        self.ffmpeg("-f", "lavfi", "-i", "color=c=black:s=320x180:r=30:d=4", "-f", "lavfi", "-i", "color=c=red:s=40x40:r=30:d=4",
                    "-f", "lavfi", "-i", "color=c=blue:s=40x40:r=30:d=4", "-filter_complex",
                    "[0:v][1:v]overlay=x='10+62.5*t':y=100:shortest=1[a];[a][2:v]overlay=x='250-62.5*t':y=40:shortest=1[v]",
                    "-map", "[v]", "-c:v", "mpeg4", "-q:v", "3", "-pix_fmt", "yuv420p", str(crossing))
        doc, _ = self.document(self.propose(crossing, regions=[region("subject", points=self.pinned_points())])["proposal"])
        shot = doc["shots"][0]
        self.assertEqual((shot["status"], shot["measure"]["missed"]), ("solved", 0))
        self.assertGreater(shot["measure"]["required"], 100)
        self.assertLessEqual(len(shot["keys"]), 16)

    def make_still(self, path, box=True):
        """4 s at 30 fps, 320 x 180: a red 40 x 40 box at x 100, y 60 on black (black alone when box is False)."""
        if box:
            self.ffmpeg("-f", "lavfi", "-i", "color=c=black:s=320x180:r=30:d=4", "-f", "lavfi", "-i", "color=c=red:s=40x40:r=30:d=4",
                        "-filter_complex", "[0:v][1:v]overlay=x=100:y=60:shortest=1[v]", "-map", "[v]", "-c:v", "mpeg4", "-q:v", "3", "-pix_fmt", "yuv420p", str(path))
        else:
            self.ffmpeg("-f", "lavfi", "-i", "color=c=black:s=320x180:r=30:d=4", "-c:v", "mpeg4", "-q:v", "3", "-pix_fmt", "yuv420p", str(path))
        return path

    def render_of(self, source, x, width, height, out):
        """A portrait render of the window (x, 0, width, height) of the source: 2 s at 30 fps, 144 x 256 (what the plan's format is)."""
        self.ffmpeg("-i", str(source), "-t", "2", "-vf", f"crop={width}:{height}:{x}:0,scale=144:256", "-c:v", "mpeg4", "-q:v", "3", "-pix_fmt", "yuv420p", str(out))
        return out

    def verify(self, render, proposal, plan=None):
        return self.bridge.call("cutbridge_reframe", {"action": "verify", "workspace": str(self.folder),
                                                      "request": {"path": str(render), "proposal": proposal, **({"plan": plan} if plan else {})}})

    def static_proposal(self, still, extra=()):
        request = {"path": str(still), "format": {"name": "9:16", "width": 144}, "cuts": [],
                   "regions": [region("subject", rect={"x": 100 / 320, "y": 60 / 180, "width": 40 / 320, "height": 40 / 180}), *extra]}
        return self.bridge.call("cutbridge_reframe", {"action": "propose", "workspace": str(self.folder), "request": request})["proposal"]

    def test_verify_locates_a_declared_subject_in_the_render_and_names_a_caption_past_the_edge(self):
        still = self.make_still(self.media / "still.mp4")
        self.clip = still
        caption = region("captions", kind="captions", domain="output", hard=False, origin="metadata", rect={"x": 0, "y": 0.95, "width": 1, "height": 0.05})
        proposal = self.static_proposal(still, [caption])
        doc, _ = self.document(proposal)
        keys = doc["shots"][0]["keys"]
        self.assertEqual(doc["shots"][0]["status"], "solved")
        self.assertEqual(len({k["x"] for k in keys}), 1)                 # a still subject: one window, held
        render = self.render_of(still, keys[0]["x"], keys[0]["width"], keys[0]["height"], self.media / "portrait.mp4")
        reply = self.verify(render, proposal, self.plan(width=144, height=256, frames=60, rate="30/1"))
        self.assertTrue(reply["geometry_ok"])
        self.assertEqual((reply["pixels"]["checked"], reply["pixels"]["located"], reply["pixels"]["not_located"]), (3, 3, []))   # frames 0, 30, 59
        self.assertTrue(any(p["axis"] == "title" for p in reply["problems"]))
        self.assertFalse(any(p["axis"] == "subject_pixels" for p in reply["problems"]))

    def test_a_render_that_shows_the_subject_elsewhere_or_not_at_all_is_named(self):
        still = self.make_still(self.media / "still.mp4")
        self.clip = still
        proposal = self.static_proposal(still)
        doc, _ = self.document(proposal)
        keys = doc["shots"][0]["keys"]
        plan = self.plan(width=144, height=256, frames=60, rate="30/1")
        moved = self.render_of(still, 200, keys[0]["width"], keys[0]["height"], self.media / "moved.mp4")   # the box (x 100 to 140) is left of the window
        reply = self.verify(moved, proposal, plan)
        self.assertEqual(reply["pixels"]["located"], 0)
        # the predicted place is inside the keyed window, the picture there is not the box: SSIM names it, or the window does not hold it
        self.assertTrue(all(row.get("ssim", 1.0) < 0.5 or "window" in row.get("why", "") for row in reply["pixels"]["not_located"]))
        empty = self.render_of(self.make_still(self.media / "black.mp4", box=False), keys[0]["x"], keys[0]["width"], keys[0]["height"], self.media / "empty.mp4")
        reply = self.verify(empty, proposal, plan)                        # the window is right, the picture shows no box
        self.assertEqual((reply["pixels"]["located"], len(reply["pixels"]["not_located"])), (0, 3))
        self.assertTrue(all(row["ssim"] < 0.5 for row in reply["pixels"]["not_located"]))
        self.assertTrue(any(p["axis"] == "subject_pixels" for p in reply["problems"]))
        reply = self.verify(empty, proposal)                              # without a plan no render time maps to a source time
        self.assertEqual(reply["pixels"]["checked"], 0)
        self.assertIn("plan", reply["pixels"]["reason"])

    def test_a_region_on_flat_background_in_both_pictures_is_no_evidence_not_a_located_subject(self):
        empty = self.make_still(self.media / "empty.mp4", box=False)
        self.clip = empty
        proposal = self.static_proposal(empty)
        keys = self.document(proposal)[0]["shots"][0]["keys"]
        render = self.render_of(empty, keys[0]["x"], keys[0]["width"], keys[0]["height"], self.media / "flat_render.mp4")
        reply = self.verify(render, proposal, self.plan(width=144, height=256, frames=60, rate="30/1"))
        self.assertEqual((reply["pixels"]["checked"], reply["pixels"]["located"], reply["pixels"]["no_structure"]), (0, 0, 3))
        self.assertIn("not_sampled", reply["pixels"])

    def test_verify_without_a_plan_says_its_subject_checks_come_from_the_declared_keys(self):
        still = self.make_still(self.media / "declared.mp4")
        self.clip = still
        reply = self.verify(still, self.static_proposal(still))
        self.assertIn("not the render's pixels", reply["basis"])

    def test_a_moving_crop_covers_held_out_clips_more_than_the_centre_or_a_fixed_crop(self):
        """Two clips the thresholds were not tuned on: a subject moving left and one swinging. Its box is declared (coverage counts the
        frames it is in the window), so the moving crop is compared with the centre window and the best fixed window on the same frames."""
        for name, motion, x_of in (("leftward.mp4", "250-50*t", lambda t: 250 - 50 * t), ("swinging.mp4", "160+90*sin(t)", lambda t: 160 + 90 * math.sin(t))):
            with self.subTest(clip=name):
                path = self.media / name
                self.ffmpeg("-f", "lavfi", "-i", "color=c=black:s=320x180:r=30:d=4", "-f", "lavfi", "-i", "color=c=red:s=40x40:r=30:d=4",
                            "-filter_complex", f"[0:v][1:v]overlay=x='{motion}':y=100:shortest=1[v]", "-map", "[v]",
                            "-c:v", "mpeg4", "-q:v", "3", "-pix_fmt", "yuv420p", str(path))
                points = [{"at": k / 2, "x": round(x_of(k / 2) / 320, 6), "y": 100 / 180, "width": 40 / 320, "height": 40 / 180} for k in range(9)]
                reply = self.propose(path, regions=[region("subject", points=points)])
                moving, centre, fixed = reply["metrics"]["coverage"], reply["baselines"]["coverage_centre"], reply["baselines"]["coverage_fixed"]
                self.assertGreater(moving, centre, reply["baselines"])
                self.assertGreaterEqual(moving, fixed, reply["baselines"])

    def test_the_cli_and_the_mcp_server_give_the_same_proposal_facts(self):
        envelope = {"action": "propose", "workspace": str(self.folder), "request": {"path": str(self.clip), "format": {"name": "9:16"}, "cuts": []}}
        direct = self.bridge.call("cutbridge_reframe", envelope)
        arguments = self.root / "propose.json"
        arguments.write_text(json.dumps(envelope), encoding="utf-8")
        env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1])}
        env.pop("CUTBRIDGE_HOME", None)
        cli = subprocess.run([sys.executable, "-m", "cutbridge", "--home", str(self.root / "bridge"), "--call", "cutbridge_reframe",
                              "--arguments-file", str(arguments)], capture_output=True, text=True, encoding="utf-8", timeout=120, cwd=str(self.root), env=env)
        self.assertEqual(cli.returncode, 0, cli.stderr)
        server = MCPServer(self.bridge)
        self.addCleanup(server.close)
        server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                                                                                     "clientInfo": {"name": "test", "version": "1"}}})
        mcp = server.handle({"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "cutbridge_reframe", "arguments": envelope}})
        self.assertFalse(mcp["result"]["isError"])
        facts = ("format", "shots", "metrics", "baselines", "unsolved_count")
        for reply in (json.loads(cli.stdout), json.loads(mcp["result"]["content"][0]["text"])):
            self.assertEqual({key: reply[key] for key in facts}, {key: direct[key] for key in facts})
        # inspect and compile through the same two processes: the unsolved shots and the refusal are the same facts as the direct call
        inspect = {"action": "inspect", "workspace": str(self.folder), "request": {"proposal": direct["proposal"]}}
        direct_inspect = self.bridge.call("cutbridge_reframe", inspect)
        inspect_file = self.root / "inspect.json"
        inspect_file.write_text(json.dumps(inspect), encoding="utf-8")
        cli_inspect = subprocess.run([sys.executable, "-m", "cutbridge", "--home", str(self.root / "bridge"), "--call", "cutbridge_reframe",
                                      "--arguments-file", str(inspect_file)], capture_output=True, text=True, encoding="utf-8", timeout=120,
                                     cwd=str(self.root), env=env)
        self.assertEqual(cli_inspect.returncode, 0, cli_inspect.stderr)
        mcp_inspect = server.handle({"jsonrpc": "2.0", "id": 8, "method": "tools/call", "params": {"name": "cutbridge_reframe", "arguments": inspect}})
        self.assertFalse(mcp_inspect["result"]["isError"])
        for reply in (json.loads(cli_inspect.stdout), json.loads(mcp_inspect["result"]["content"][0]["text"])):
            self.assertEqual({key: reply[key] for key in ("proposal", "format", "metrics", "unsolved")},
                             {key: direct_inspect[key] for key in ("proposal", "format", "metrics", "unsolved")})
        compile_request = {"action": "compile", "workspace": str(self.folder), "request": {"proposal": direct["proposal"], "plan": "0123456789abcdef"}}
        with self.assertRaises(ToolError):
            self.bridge.call("cutbridge_reframe", compile_request)   # no such plan: refused before any write
        compile_file = self.root / "compile.json"
        compile_file.write_text(json.dumps(compile_request), encoding="utf-8")
        cli_compile = subprocess.run([sys.executable, "-m", "cutbridge", "--home", str(self.root / "bridge"), "--call", "cutbridge_reframe",
                                      "--arguments-file", str(compile_file)], capture_output=True, text=True, encoding="utf-8", timeout=120,
                                     cwd=str(self.root), env=env)
        self.assertNotEqual(cli_compile.returncode, 0, "the CLI must refuse a compile with no plan")
        mcp_compile = server.handle({"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "cutbridge_reframe", "arguments": compile_request}})
        self.assertTrue(mcp_compile["result"]["isError"], "the MCP server must refuse a compile with no plan")

    def test_a_small_slow_subject_is_followed_or_said_to_be_unmeasured_never_silently_centred(self):
        clip = self.media / "small.mp4"   # a 16 px red box moving 20 px/s across a 320x180 black picture
        self.ffmpeg("-f", "lavfi", "-i", "color=c=black:s=320x180:r=30:d=4", "-f", "lavfi", "-i", "color=c=red:s=16x16:r=30:d=4",
                    "-filter_complex", "[0:v][1:v]overlay=x='16+20*t':y=82:shortest=1[v]", "-map", "[v]", "-c:v", "mpeg4", "-q:v", "3",
                    "-pix_fmt", "yuv420p", str(clip))
        doc, _ = self.document(self.propose(clip, regions=[])["proposal"])
        shot = doc["shots"][0]
        self.assertEqual(shot["status"], "solved", shot["notes"])
        if any(note.startswith("no subject measured") for note in shot["notes"]):
            return   # said to be too small or still: the window is the centre and the review names it
        for at in (1.0, 2.0, 3.0):
            x, _y, width, _h = reframe._window_at(shot, at)
            centre = 16 + 20 * at + 8
            self.assertTrue(x <= centre <= x + width, f"the window {x}..{x + width} misses the box centre {centre} at {at} s")

    def test_a_cut_between_frames_moves_to_the_nearest_frame_and_the_review_says_so(self):
        reply = self.bridge.call("cutbridge_reframe", {"action": "propose", "workspace": str(self.folder),
                                                       "request": {"path": str(self.clip), "format": {"name": "9:16"}, "cuts": [1.02]}})
        doc, _ = self.document(reply["proposal"])
        self.assertEqual([s["start"] for s in doc["shots"]], ["0", "31/30"])   # 1.02 s is 30.6 frames at 30 fps: frame 31
        self.assertTrue(any("moved to frame 31/30" in note for note in doc["review"]), doc["review"])


class MotionTests(unittest.TestCase):
    """Motion of one shot on synthetic focus grids (no media): jitter, overshoot and largest movement at 24, 30 and 60 fps against the
    declared limits (G5); crossing subjects, an undeclared occluder and a subject with no measure (G3)."""
    SHOT = ("s001", F(0), F(4))

    @staticmethod
    def track(points, y=0.4, size=0.1):
        return [{"at": at, "x": x, "y": y, "width": size, "height": size} for at, x in points]

    def shot(self, fps, regions, moving=(), static=()):
        g = reframe.geometry(1920, 1080)
        chunks = [reframe.focus_cells(grid(moving=moving, static=static))] * reframe.CHUNKS
        return reframe.build_shot(ctx_for(fps=fps), g, self.SHOT, reframe.regions_norm(regions, g), chunks, 0.5, dict(reframe.DEFAULT_LIMITS))

    def test_a_still_subject_does_not_jitter_at_24_30_or_60_fps(self):
        still = [region("subject", points=self.track([("0", 0.45), ("4", 0.45)]))]
        for fps in (24, 30, 60):
            with self.subTest(fps=fps):
                record = self.shot(fps, still, static=[(1, 3)])
                self.assertEqual(record["status"], "solved", record["notes"])
                self.assertEqual((record["measure"]["jitter"], record["measure"]["max_move"]), (0.0, 0.0))
                self.assertEqual(record["measure"]["missed"], 0)

    def test_a_reversal_stays_within_the_speed_limit_and_one_position_of_its_ideal_path(self):
        swing = [region("subject", points=self.track([("0", 0.1), ("1.5", 0.5), ("3", 0.1), ("4", 0.1)]))]
        for fps in (24, 30, 60):
            with self.subTest(fps=fps):
                record = self.shot(fps, swing, moving=[(1, 3)])
                self.assertEqual(record["status"], "solved", record["notes"])
                self.assertLessEqual(record["measure"]["max_move"], reframe.DEFAULT_LIMITS["max_speed"] + 1e-9)
                self.assertLessEqual(record["measure"]["overshoot"], 1 / (reframe.POSITIONS - 1) + 1e-9)
                self.assertEqual(record["measure"]["missed"], 0)

    def places(self, record, x, width):
        """Where a still source span lies in the output at each key: its left and right edges as shares of the window."""
        return [((x * 1920 - key["x"]) / key["width"], ((x + width) * 1920 - key["x"]) / key["width"]) for key in record["keys"]]

    def test_a_required_region_stays_clear_of_the_margin_that_verify_checks_when_the_motion_is_beside_it(self):
        # Measured in a real export: the window went to the motion and kept the region with 0.3 % of the picture to spare.
        for kind, at in (("subject", 0.45), ("crosshair", 0.485)):
            with self.subTest(kind=kind):
                still = [region("kept", kind=kind, rect={"x": at, "y": 0.47, "width": 0.03, "height": 0.06})]
                record = self.shot(30, still, moving=[(1, 1), (2, 1)])
                self.assertEqual((record["status"], record["measure"]["missed"]), ("solved", 0), record["notes"])
                for left, right in self.places(record, at, 0.03):
                    self.assertGreaterEqual(left, reframe.SAFE - 0.001)
                    self.assertLessEqual(right, 1 - reframe.SAFE + 0.001)
                    if kind == "crosshair":   # where the player looks: near the middle, not only inside
                        self.assertAlmostEqual((left + right) / 2, 0.5, delta=0.05)

    def test_a_second_required_region_still_outranks_the_middle_for_a_crosshair(self):
        both = [region("aim", kind="crosshair", rect={"x": 0.485, "y": 0.47, "width": 0.03, "height": 0.06}),
                region("face", rect={"x": 0.25, "y": 0.4, "width": 0.05, "height": 0.1})]
        record = self.shot(30, both, moving=[(1, 5)])
        self.assertEqual((record["status"], record["measure"]["missed"]), ("solved", 0), record["notes"])

    def test_two_crossing_subjects_are_held_together_or_named_as_a_conflict(self):
        pair = [region("a", points=self.track([("0", 0.35), ("2", 0.40), ("4", 0.45)])),
                region("b", points=self.track([("0", 0.45), ("2", 0.40), ("4", 0.35)]))]
        record = self.shot(30, pair, moving=[(1, 2), (1, 4)])
        if record["status"] == "solved":
            self.assertEqual(record["measure"]["missed"], 0)
        else:
            self.assertTrue(record["conflict"], record["notes"])

    def test_a_subject_with_no_measure_is_reported_as_centred_not_followed(self):
        record = self.shot(30, [])
        self.assertEqual(record["status"], "solved")
        self.assertTrue(any(note.startswith("no subject measured") for note in record["notes"]), record["notes"])

    def test_an_undeclared_moving_occluder_is_followed_as_motion_and_is_not_reported_as_unmeasured(self):
        record = self.shot(30, [], moving=[(1, 1), (1, 2)])
        self.assertEqual(record["status"], "solved", record["notes"])
        self.assertFalse(any(note.startswith("no subject measured") for note in record["notes"]))
        self.assertLessEqual(record["measure"]["max_move"], reframe.DEFAULT_LIMITS["max_speed"] + 1e-9)


class CutTests(unittest.TestCase):
    def test_a_hard_cut_resets_the_path_at_24_30_and_60_fps(self):
        g = reframe.geometry(1920, 1080)
        for fps in (24, 30, 60):
            ctx = ctx_for(fps=fps)
            regions = reframe.regions_norm([region("walk", span={"start": "0", "end": "2"}, points=[
                {"at": 0, "x": 0.1, "y": 0.4, "width": 0.05, "height": 0.2}, {"at": 2, "x": 0.8, "y": 0.4, "width": 0.05, "height": 0.2}]),
                region("stand", span={"start": "2", "end": "4"}, rect={"x": 0.1, "y": 0.4, "width": 0.05, "height": 0.2})], g)
            with self.subTest(fps=fps):
                first = reframe.build_shot(ctx, g, ("s001", F(0), F(2)), regions, [reframe.focus_cells(grid())] * 4, 0.5, LIMITS)
                second = reframe.build_shot(ctx, g, ("s002", F(2), F(4)), regions, [reframe.focus_cells(grid())] * 4, 0.5, LIMITS)
                self.assertEqual((first["status"], second["status"]), ("solved", "solved"))
                self.assertEqual((first["measure"]["missed"], second["measure"]["missed"]), (0, 0))
                self.assertEqual(F(second["keys"][0]["t"]), F(2))                        # the second shot starts its own path
                self.assertEqual(F(first["keys"][-1]["t"]), F(2) - F(1, fps))            # the first ends on its last frame, not across the cut


class SplitTests(unittest.TestCase):
    def test_a_split_shot_names_its_cuts_and_each_piece_solves_on_its_own(self):
        ctx = ctx_for()
        g = reframe.geometry(1920, 1080)
        flips = [{"at": 0.5 * k, "x": 0.0 if k % 2 == 0 else 0.9, "y": 0.4, "width": 0.05, "height": 0.2} for k in range(20)]
        regions = reframe.regions_norm([region("flip", points=flips)], g)
        shot = reframe.build_shot(ctx, g, ("s001", F(0), F(10)), regions, [reframe.focus_cells(grid())] * 4, 0.5, LIMITS)
        self.assertEqual((shot["status"], shot["keys"]), ("split", []))
        cuts = shot["measure"]["split_at"]
        self.assertTrue(cuts and all(F(0) < F(c) < F(10) for c in cuts), cuts)
        self.assertTrue(any(f"cut at {', '.join(cuts)}" in note for note in shot["notes"]), shot["notes"])
        edges = [F(0)] + [F(c) for c in cuts] + [F(10)]
        for a, b in zip(edges, edges[1:]):
            piece = reframe.build_shot(ctx, g, ("p", a, b), regions, [reframe.focus_cells(grid())] * 4, 0.5, LIMITS)
            with self.subTest(piece=(str(a), str(b))):
                self.assertIn(piece["status"], ("solved", "relaxed"))
                self.assertLessEqual(len(piece["keys"]), reframe.MAX_KEYS)
                self.assertEqual(piece["measure"]["missed"], 0)


class TransformTests(unittest.TestCase):
    def test_refused_formats_and_widths_never_reach_the_solver(self):
        with self.assertRaisesRegex(ToolError, "not one of"):
            reframe.output_size("3:2")
        self.assertEqual(reframe.output_size("16:9", 640), (640, 360))


if __name__ == "__main__":
    unittest.main()
