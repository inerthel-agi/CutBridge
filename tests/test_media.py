import math
import os
import random
import struct
import wave
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from cutbridge import analysis, media
from cutbridge.bridge import Bridge, write_json
from cutbridge.schemas import ToolError, validate_tool

FFMPEG = shutil.which("ffmpeg")

os.environ.pop("CUTBRIDGE_CACHE_DIR", None)   # a developer's own cache must not receive test files


def encoders():
    # Builds differ (LGPL builds lack libx264); mpeg4 and aac ship with every build.
    try:
        listing = subprocess.run([FFMPEG, "-hide_banner", "-encoders"], capture_output=True, text=True).stdout
    except (OSError, TypeError):
        return False
    return " mpeg4 " in listing and " aac " in listing


HAVE_MEDIA_TOOLS = bool(FFMPEG and shutil.which("ffprobe") and encoders())
SKIP_REASON = "FFmpeg, FFprobe and the mpeg4 and aac encoders are required"


def ffmpeg(*args):
    subprocess.run([FFMPEG, "-v", "error", "-y", *args], check=True)


def luma(image):
    """First luma byte of an image, decoded by ffmpeg itself (no imaging library needed)."""
    done = subprocess.run([FFMPEG, "-v", "error", "-i", str(image), "-frames:v", "1", "-pix_fmt", "gray", "-f", "rawvideo", "-"],
                          capture_output=True, check=True)
    return done.stdout[0]


@unittest.skipUnless(HAVE_MEDIA_TOOLS, SKIP_REASON)
class MediaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        base = Path(cls.temp.name)
        # Luma steps by 25 every second, so the pixel value proves which second a frame came from.
        cls.video = base / "steps.mp4"
        ffmpeg("-f", "lavfi", "-i", "nullsrc=s=320x180:r=30:d=10,geq=lum='25*floor(T)':cb=128:cr=128,format=yuv420p",
               "-f", "lavfi", "-i", "sine=f=440:r=48000:d=10", "-af", "volume='if(lt(t,3),0.5,0)':eval=frame",
               "-c:v", "mpeg4", "-q:v", "2", "-g", "30", "-c:a", "aac", "-shortest", str(cls.video))
        cls.bridge = Bridge(base / "bridge")
        cls.cache = base / "media-cache"

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def call(self, name, **arguments):
        return self.bridge.call(name, {"path": str(self.video), **arguments})

    def test_info_is_read_from_ffprobe(self):
        meta = self.call("cutbridge_media_info")
        video = next(stream for stream in meta["streams"] if stream["type"] == "video")
        audio = next(stream for stream in meta["streams"] if stream["type"] == "audio")
        self.assertAlmostEqual(meta["duration"], 10, delta=0.1)
        self.assertEqual((video["width"], video["height"], round(video["fps"])), (320, 180, 30))
        self.assertFalse(video["variable_rate"])
        self.assertEqual((audio["channels"], audio["sample_rate"]), (1, 48000))
        self.assertTrue(meta["source"].startswith("ffprobe"))

    def test_frame_is_the_frame_at_the_requested_time(self):
        before = self.call("cutbridge_extract_frame", time=3.9)
        after = self.call("cutbridge_extract_frame", time=4.1)
        mid = self.call("cutbridge_extract_frame", time=3.5)
        self.assertAlmostEqual(before["observed_time"], 3.9, delta=0.04)
        self.assertAlmostEqual(luma(before["path"]), luma(mid["path"]), delta=6)
        self.assertGreater(luma(after["path"]) - luma(before["path"]), 15)  # crossed the 4 s boundary
        self.assertLessEqual(before["width"], 960)

    def test_frame_cache_hit_and_invalidation(self):
        first = self.call("cutbridge_extract_frame", time=1.0, width=200)
        again = self.call("cutbridge_extract_frame", time=1.0, width=200)
        self.assertEqual((first["cached"], again["cached"]), (False, True))
        self.assertEqual(first["path"], again["path"])
        os.utime(self.video, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
        try:
            self.assertFalse(self.call("cutbridge_extract_frame", time=1.0, width=200)["cached"])
        finally:
            os.utime(self.video)

    def test_contact_sheet_reports_observed_times_and_bounded_size(self):
        sheet = self.call("cutbridge_contact_sheet", count=8, columns=4, tile_width=160)
        self.assertEqual(sheet["tiles"], 8)
        self.assertEqual(sheet["width"], 4 * 160)
        self.assertEqual(sheet["times"], sorted(sheet["times"]))
        for expected, observed in zip([i * 10 / 8 for i in range(8)], sheet["times"]):
            self.assertAlmostEqual(observed, expected, delta=0.1)
        self.assertLess(sheet["bytes"], 300_000)
        window = self.call("cutbridge_contact_sheet", start=4, end=6, count=4, columns=2, tile_width=160)
        self.assertGreaterEqual(min(window["times"]), 4)
        self.assertLess(max(window["times"]), 6)

    def test_contact_sheet_can_write_to_an_output_path(self):
        out_dir = Path(self.temp.name) / "sheets"
        out_dir.mkdir(exist_ok=True)
        first_out = out_dir / "contact-1.jpg"
        second_out = out_dir / "contact-2.jpg"
        saved = self.call("cutbridge_contact_sheet", count=4, columns=2, tile_width=120, output=str(first_out))
        self.assertEqual(saved["path"], str(first_out))
        self.assertTrue(first_out.is_file())
        self.assertEqual(first_out.stat().st_size, saved["bytes"])
        with self.assertRaisesRegex(ToolError, "file exists"):
            self.call("cutbridge_contact_sheet", count=4, columns=2, tile_width=120, output=str(first_out))
        again = self.call("cutbridge_contact_sheet", count=4, columns=2, tile_width=120, output=str(second_out))
        self.assertEqual((again["path"], again["cached"]), (str(second_out), True))
        self.assertEqual(second_out.read_bytes(), first_out.read_bytes())

    def test_audio_levels_show_the_silence(self):
        compact = self.call("cutbridge_audio_levels", window=1)
        self.assertNotIn("levels", compact)
        self.assertTrue(compact["silent_windows"] > 0 or compact["rms_db_min"] < -70, compact)
        self.assertTrue(compact["loudest"])
        levels = self.call("cutbridge_audio_levels", window=1, series=True)
        loud = [item["rms_db"] for item in levels["levels"] if item["time"] < 3]
        quiet = [item["rms_db"] for item in levels["levels"] if item["time"] >= 4]
        self.assertTrue(all(value is not None and value > -30 for value in loud), loud)
        self.assertTrue(all(value is None or value < -70 for value in quiet), quiet)
        self.assertLess(max(item["time"] for item in levels["loudest"]), 3.1)

    def test_render_check_finds_black_start_and_loudness(self):
        check = self.call("cutbridge_check_render")
        # Luma 0 then 25 is under blackdetect's 10 % threshold; second 2 (luma 50) is not.
        self.assertEqual(len(check["black_intervals"]), 1, check["black_intervals"])
        self.assertAlmostEqual(check["black_intervals"][0]["start"], 0, delta=0.05)
        self.assertAlmostEqual(check["black_intervals"][0]["end"], 2, delta=0.1)
        self.assertEqual((check["width"], check["height"], round(check["fps"])), (320, 180, 30))
        self.assertTrue(check["has_audio"])
        self.assertLess(check["integrated_lufs"], -5)
        self.assertLess(check["true_peak_dbfs"], 1)

    # CB-06: the real FFmpeg builders, started together on an empty cache.
    def test_concurrent_identical_frames_both_succeed_with_a_complete_image(self):
        cache = Path(self.temp.name) / "concurrent-cache"
        start = threading.Barrier(2)
        results, errors = [], []

        def client():
            start.wait(10)
            try:
                results.append(media.frame(self.video, cache, 2.0, width=160))
            except Exception as error:  # reported below
                errors.append(error)

        threads = [threading.Thread(target=client) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(120)
        self.assertEqual(errors, [])
        self.assertEqual(len({result["path"] for result in results}), 1)
        reference = media.frame(self.video, Path(self.temp.name) / "reference-cache", 2.0, width=160)
        self.assertEqual(Path(results[0]["path"]).read_bytes(), Path(reference["path"]).read_bytes(), "a complete image")
        self.assertEqual([path.name for path in cache.iterdir() if path.name.startswith(".")], [], "no staging file left")

    # CB-07: generated frames and sheets stay inside CUTBRIDGE_OUTPUT_ROOT, cold and cached; unset keeps the old place.
    def test_generated_images_follow_the_output_root(self):
        root = Path(self.temp.name) / "allowed-output"
        root.mkdir(exist_ok=True)
        for name, arguments in (("cutbridge_extract_frame", {"time": 1.5, "width": 120}),
                                ("cutbridge_contact_sheet", {"count": 2, "columns": 2, "tile_width": 80})):
            with self.subTest(name=name), patch.dict(os.environ, {"CUTBRIDGE_OUTPUT_ROOT": str(root)}):
                cold, warm = self.call(name, **arguments), self.call(name, **arguments)
                self.assertEqual((cold["cached"], warm["cached"]), (False, True))
                for result in (cold, warm):
                    self.assertTrue(Path(result["path"]).is_file())
                    self.assertTrue(Path(result["path"]).is_relative_to(root), result["path"])
        os.environ.pop("CUTBRIDGE_OUTPUT_ROOT", None)
        default = self.call("cutbridge_extract_frame", time=1.5, width=120)
        self.assertEqual(Path(default["path"]).parent, self.bridge.home.parent / "media-cache")

    def test_output_root_that_is_missing_or_redirected_is_refused(self):
        base = Path(self.temp.name)
        with patch.dict(os.environ, {"CUTBRIDGE_OUTPUT_ROOT": str(base / "no-such-root")}):
            with self.assertRaises(ToolError):
                self.call("cutbridge_extract_frame", time=1.0, width=100)
            # The format check before import needs the cache too: refused, never silently skipped.
            with self.assertRaisesRegex(ToolError, "CUTBRIDGE_OUTPUT_ROOT"):
                self.bridge.call("vegas_add_clips", {"clips": [{"path": str(self.video), "start": 0, "duration": 1}]})
        self.assertEqual(list((self.bridge.home / "requests").glob("*.json")), [], "nothing was queued")
        self.assertFalse((base / "no-such-root").exists(), "a missing root is never created")
        root, outside = base / "redirected-root", base / "outside"
        root.mkdir(exist_ok=True)
        outside.mkdir(exist_ok=True)
        link = root / "cutbridge-media-cache"
        try:
            if os.name == "nt":
                subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], check=True, capture_output=True)
            else:
                os.symlink(outside, link)
        except (OSError, subprocess.CalledProcessError):
            self.skipTest("cannot create a link or junction here")
        with patch.dict(os.environ, {"CUTBRIDGE_OUTPUT_ROOT": str(root)}), self.assertRaises(ToolError):
            self.call("cutbridge_extract_frame", time=1.0, width=100)
        self.assertEqual(list(outside.iterdir()), [], "nothing was written through the link")

    def test_corrupt_cache_entry_is_rebuilt(self):
        self.call("cutbridge_media_info")
        for store in self.cache.glob("*.json"):
            store.write_text("{not json")
        self.assertFalse(self.call("cutbridge_media_info")["cached"])

    def test_invalid_requests_are_refused_before_ffmpeg(self):
        for name, arguments in [("cutbridge_extract_frame", {"time": 99}), ("cutbridge_contact_sheet", {"start": 5, "end": 5}),
                                ("cutbridge_audio_levels", {"window": 0.05}), ("cutbridge_extract_frame", {"time": 1, "format": "gif"})]:
            with self.subTest(name=name, arguments=arguments), self.assertRaises(ToolError):
                self.call(name, **arguments)
        with self.assertRaises(ToolError):
            validate_tool("cutbridge_media_info", {"path": "relative.mp4"})
        with self.assertRaises(ToolError):
            validate_tool("cutbridge_contact_sheet", {"path": str(self.video), "count": 37})


def pixel(image, x, y):
    done = subprocess.run([FFMPEG, "-v", "error", "-i", str(image), "-vf", f"crop=2:2:{x}:{y}", "-frames:v", "1", "-pix_fmt", "gray", "-f", "rawvideo", "-"],
                          capture_output=True, check=True)
    return done.stdout[0]


@unittest.skipUnless(HAVE_MEDIA_TOOLS, SKIP_REASON)
class RenderCheckTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.base = Path(cls.temp.name)
        cls.cache = cls.base / "media-cache"

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def make(self, name, *inputs, codec=("-c:v", "mpeg4", "-q:v", "2", "-g", "1"), extra=()):
        out = self.base / name
        ffmpeg(*[part for item in inputs for part in ("-f", "lavfi", "-i", item)], *codec, *extra, str(out))
        return out

    def flash(self, name, fps, frames):
        first = 3 * fps // 2
        return self.make(name, f"color=c=white:s=160x90:r={fps}:d=3,drawbox=w=160:h=90:color=black:t=fill:enable='between(n,{first},{first + frames - 1})'")

    def test_default_threshold_sees_one_and_two_frame_flashes(self):
        for fps in (30, 60):
            for frames in (1, 2):
                with self.subTest(fps=fps, frames=frames):
                    check = media.render_check(self.flash(f"flash{fps}_{frames}.mp4", fps, frames), self.cache)
                    self.assertEqual(check["black_intervals_total"], 1, check["black_intervals"])
                    self.assertAlmostEqual(check["black_intervals"][0]["start"], 1.5, delta=0.02)
                    self.assertAlmostEqual(check["thresholds"]["black_min_duration"], 0.5 / fps, places=4)
                    self.assertFalse(check["black_intervals_truncated"])

    def test_explicit_threshold_longer_than_a_frame_is_flagged(self):
        check = media.render_check(self.flash("flash_long_d.mp4", 30, 1), self.cache, black_min_duration=0.1)
        self.assertEqual(check["black_intervals"], [])
        self.assertTrue(any("shorter black flashes" in text for text in check["warnings"]))

    def test_intact_render_decodes_fully(self):
        source = self.make("whole.mp4", "testsrc=s=160x90:r=30:d=4", "sine=d=4", extra=("-c:a", "aac", "-movflags", "+faststart"))
        check = media.render_check(source, self.cache)
        self.assertTrue(check["ok"], check["problems"])
        self.assertEqual(check["decode_errors"], 0)
        self.assertAlmostEqual(check["decoded_seconds"], check["container_duration"], delta=0.25)
        self.assertEqual(check["decoded_frames"], 120)

    def test_stream_endpoints_use_start_times_and_a_configurable_tolerance(self):
        source = self.make("short-audio.mp4", "color=blue:s=160x90:r=60:d=2", "sine=sample_rate=48000:d=1.935", extra=("-c:a", "aac"))
        check = media.render_check(source, self.cache)
        self.assertAlmostEqual(check["av_end_delta_seconds"], -0.065, delta=0.002)
        self.assertTrue(check["ok"], check["problems"])   # VEGAS NVENC exports all end this early: a warning until the plan sets a limit
        self.assertIn("before video", check["warnings"][0])
        strict = media.render_check(source, self.cache, expect={"max_av_end_delta_seconds": 0.04})
        self.assertFalse(strict["ok"])
        self.assertIn("before video", strict["problems"][0])
        self.assertTrue(media.render_check(source, self.cache, expect={"max_av_end_delta_seconds": 0.07})["ok"])
        meta = media.info(source, self.cache)
        video, audio = meta["streams"]
        audio["start_time"] = video["start_time"] + video["duration"] - audio["duration"]
        with patch.object(media, "info", return_value=meta):
            self.assertTrue(media.render_check(source, self.cache, expect={"max_av_end_delta_seconds": 0})["ok"])
            audio["start_time"] += 0.1
            late = media.render_check(source, self.cache, expect={"max_av_end_delta_seconds": 0.05})
            self.assertIn("after video", late["problems"][0])
            audio["duration"] = None
            missing = media.render_check(source, self.cache, expect={"max_av_end_delta_seconds": 0.1})
            self.assertFalse(missing["ok"])
            self.assertIsNone(missing["av_end_delta_seconds"])

    def test_av_end_thresholds_are_inclusive_in_both_directions(self):
        source = self.make("end-limits.mp4", "color=blue:s=160x90:r=60:d=2", "sine=sample_rate=48000:d=2", extra=("-c:a", "aac"))
        meta = media.info(source, self.cache)
        video, audio = meta["streams"]
        with patch.object(media, "info", return_value=meta):
            for sign in (-1, 1):
                for ms in (40, 41, 100, 101):
                    with self.subTest(delta=sign * ms):
                        audio["duration"] = video["duration"] + sign * ms / 1000
                        cache = self.cache / str(sign * ms)
                        result = media.render_check(source, cache)
                        self.assertEqual(result["av_end_delta_seconds"], sign * ms / 1000)
                        self.assertEqual(result["ok"], ms <= 100)
                        self.assertEqual(bool(result["warnings"]), 40 < ms <= 100)
                        if ms == 101:
                            relaxed = media.render_check(source, cache, expect={"max_av_end_delta_seconds": 0.101})
                            self.assertTrue(relaxed["ok"])
                            self.assertEqual(relaxed["warnings"], [])

    def test_truncated_and_corrupt_renders_are_not_reported_clean(self):
        whole = self.make("source.mp4", "testsrc=s=160x90:r=30:d=6", "sine=d=6", extra=("-c:a", "aac", "-movflags", "+faststart"))
        data = whole.read_bytes()
        truncated = self.base / "truncated.mp4"
        truncated.write_bytes(data[:len(data) * 4 // 10])
        corrupt = self.base / "corrupt.mp4"
        damaged = bytearray(data)
        damaged[len(data) // 2:len(data) // 2 + 3000] = bytes(range(256)) * 12
        corrupt.write_bytes(bytes(damaged))
        for target in (truncated, corrupt):
            with self.subTest(target=target.name):
                check = media.render_check(target, self.cache)
                self.assertFalse(check["ok"])
                self.assertTrue(check["problems"])
        self.assertLess(media.render_check(truncated, self.cache)["decoded_seconds"], 4)

    def test_mostly_black_frames_under_a_small_overlay_are_listed_apart(self):
        source = self.make("overlay.mp4", "color=c=black:s=320x180:r=30:d=3,drawbox=x=0:y=0:w=80:h=36:color=white:t=fill")
        check = media.render_check(source, self.cache)
        self.assertEqual(check["black_intervals"], [])
        self.assertEqual(len(check["mostly_black_intervals"]), 1)
        self.assertTrue(any("mostly_black" in text for text in check["warnings"]))

    def test_audio_only_render_is_measured(self):
        check = media.render_check(self.make("tone.m4a", "sine=d=2", codec=("-c:a", "aac")), self.cache)
        self.assertFalse(check["has_video"])
        self.assertIsNone(check["black_seconds"])
        self.assertIsNotNone(check["integrated_lufs"])
        self.assertTrue(check["ok"], check["problems"])

    def test_expectations_become_problems(self):
        source = self.make("expect.mp4", "testsrc=s=160x90:r=30:d=2")
        good = media.render_check(source, self.cache, expect={"width": 160, "height": 90, "fps": 30, "duration": 2, "max_black_seconds": 0.5})
        self.assertTrue(good["ok"], good["problems"])
        bad = media.render_check(source, self.cache, expect={"width": 1920, "duration": 10})
        self.assertFalse(bad["ok"])
        self.assertEqual(len(bad["problems"]), 2)

    def test_allowed_black_covers_a_planned_fade_only(self):
        # White for 3 s with black from 2 s: a fade to black that ends the render.
        source = self.make("fade.mp4", "color=c=white:s=160x90:r=30:d=3,drawbox=w=160:h=90:color=black:t=fill:enable='gte(t,2)'")
        planned = media.render_check(source, self.cache, expect={"allowed_black": [{"start": 1.9, "end": 3.0}]})
        self.assertTrue(planned["ok"], planned["problems"])
        self.assertEqual(planned["unexpected_black"], [])
        self.assertTrue(planned["black_intervals"], "the raw measurement is kept")
        early = media.render_check(source, self.cache, expect={"allowed_black": [{"start": 2.5, "end": 3.0}]})
        self.assertFalse(early["ok"])
        self.assertAlmostEqual(early["unexpected_black"][0]["end"], 2.5)

    def test_background_check_is_a_job_with_the_same_result(self):
        source = self.make("job.mp4", "testsrc=s=160x90:r=30:d=2")
        bridge = Bridge(self.base / "bridge")
        receipt = bridge.call("cutbridge_check_render", {"path": str(source), "background": True, "expect": {"duration": 2}})
        self.assertEqual(receipt["state"], "running")
        reply = bridge.call("cutbridge_job_status", {"job_id": receipt["job_id"], "wait_seconds": 30})
        self.assertEqual((reply["state"], reply["kind"]), ("completed", "render_check"))
        direct = bridge.call("cutbridge_check_render", {"path": str(source), "expect": {"duration": 2}})
        self.assertEqual(reply["result"]["ok"], direct["ok"])
        self.assertEqual(reply["result"]["decoded_frames"], direct["decoded_frames"])
        with self.assertRaises(ToolError):
            bridge.call("cutbridge_check_render", {"path": str(self.base / "missing.mp4"), "background": True})

    def test_outside_subtracts_every_allowed_range(self):
        black = [{"start": 0.0, "end": 10.0, "duration": 10.0}]
        allowed = [{"start": 1.0, "end": 2.0}, {"start": 5.0, "end": 12.0}]
        self.assertEqual([(item["start"], item["end"]) for item in media._outside(black, allowed)], [(0.0, 1.0), (2.0, 5.0)])
        self.assertEqual(media._outside(black, [{"start": 0.0, "end": 10.0}]), [])

    def test_outside_refuses_ranges_without_length_and_stays_linear(self):
        spans = lambda result: [(item["start"], item["end"]) for item in result]
        with self.assertRaises(ToolError):
            media._outside([{"start": 2, "end": 8}], [{"start": 9, "end": 1}] * 12)  # 4096 fragments before the fix
        with self.assertRaises(ToolError):
            media._outside([{"start": 2, "end": 8}], [{"start": 5, "end": 5}])
        black = [{"start": 0.0, "end": 10.0}]
        overlapping = [{"start": 1.0, "end": 4.0}, {"start": 3.0, "end": 6.0}, {"start": 1.0, "end": 4.0}]
        self.assertEqual(spans(media._outside(black, overlapping)), [(0.0, 1.0), (6.0, 10.0)])
        self.assertEqual(len(media._outside(black, [{"start": 4.0, "end": 5.0}] * 50)), 2)
        self.assertLessEqual(len(media._outside(black, [{"start": 0.1 + i * 0.19, "end": 0.2 + i * 0.19} for i in range(50)])), 51)

    def test_an_invalid_allowed_black_starts_no_job(self):
        source = self.make("invalid_range.mp4", "testsrc=s=64x36:r=30:d=1")
        bridge = Bridge(self.base / "bridge-invalid")
        with self.assertRaisesRegex(ToolError, r"allowed_black\[0\]"):
            bridge.call("cutbridge_check_render", {"path": str(source), "background": True,
                                                   "expect": {"allowed_black": [{"start": 9, "end": 1}]}})
        self.assertEqual(list((bridge.home / "responses").iterdir()), [])
        self.assertEqual(bridge._checks, {})

    def test_unexpected_black_is_capped_but_the_verdict_counts_everything(self):
        # One black frame in two for 20 s at 30 fps: about 300 black intervals.
        source = self.make("alternate.mp4", "color=c=white:s=64x36:r=30:d=20,drawbox=w=64:h=36:color=black:t=fill:enable='eq(mod(n,2),0)'")
        early = media.render_check(source, self.cache, expect={"allowed_black": [{"start": 0, "end": 1}]})
        total = early["unexpected_black_total"]
        self.assertGreater(total, media.MAX_BLACK_LISTED)
        self.assertEqual(len(early["unexpected_black"]), media.MAX_BLACK_LISTED)
        self.assertTrue(early["unexpected_black_truncated"])
        self.assertFalse(early["ok"])
        self.assertTrue(any(problem.startswith(f"{total} black interval(s) outside allowed_black") and ", last " in problem
                            for problem in early["problems"]), early["problems"])
        self.assertTrue(any("Only the first" in warning for warning in early["warnings"]))
        late = media.render_check(source, self.cache, expect={"allowed_black": [{"start": 0, "end": 15}]})
        self.assertFalse(late["ok"])
        self.assertFalse(late["unexpected_black_truncated"])
        self.assertEqual(late["unexpected_black_total"], len(late["unexpected_black"]))
        self.assertGreaterEqual(late["unexpected_black"][0]["start"], 15)
        # The listed raw intervals stop before 15 s; the verdict still sees what lies after.
        self.assertTrue(late["black_intervals_truncated"])
        self.assertLess(late["black_intervals"][-1]["end"], 15)

    def test_black_interval_list_reports_its_cap(self):
        flashes = "+".join(f"eq(n,{n})" for n in range(5, 285, 5))
        check = media.render_check(self.make("many.mp4", f"color=c=white:s=64x36:r=30:d=10,drawbox=w=64:h=36:color=black:t=fill:enable='{flashes}'"), self.cache)
        self.assertGreater(check["black_intervals_total"], 50)
        self.assertEqual(len(check["black_intervals"]), min(check["black_intervals_total"], media.MAX_BLACK_LISTED))
        self.assertEqual(check["black_intervals_truncated"], check["black_intervals_total"] > media.MAX_BLACK_LISTED)


@unittest.skipUnless(HAVE_MEDIA_TOOLS, SKIP_REASON)
class MultiStreamTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.base = Path(cls.temp.name)
        cls.cache = cls.base / "media-cache"
        # Stream 0 is silent stereo, stream 1 is a loud mono tone: FFmpeg's own pick is stream 0 (more channels).
        cls.multi = cls.base / "multi.mkv"
        ffmpeg("-f", "lavfi", "-i", "testsrc=s=160x90:r=30:d=4", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-f", "lavfi", "-i", "sine=f=440:r=48000:d=4",
               "-map", "0:v", "-map", "1:a", "-map", "2:a", "-t", "4", "-c:v", "mpeg4", "-c:a", "aac", str(cls.multi))

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def test_audio_levels_default_is_stream_zero_and_warns(self):
        levels = media.audio_levels(self.multi, self.cache, series=True)
        self.assertEqual((levels["audio_stream"], levels["audio_stream_count"]), (0, 2))
        self.assertTrue(levels["warnings"])
        self.assertTrue(all(item["rms_db"] is None or item["rms_db"] < -60 for item in levels["levels"]))

    def test_audio_levels_can_measure_the_other_stream(self):
        levels = media.audio_levels(self.multi, self.cache, audio_stream=1, series=True)
        self.assertTrue(all(item["rms_db"] is not None and item["rms_db"] > -30 for item in levels["levels"][:3]), levels["levels"])
        with self.assertRaises(ToolError):
            media.audio_levels(self.multi, self.cache, audio_stream=2)

    def test_render_check_reports_the_stream_count(self):
        check = media.render_check(self.multi, self.cache)
        self.assertEqual(check["audio_stream_count"], 2)
        self.assertTrue(any("audio streams" in text for text in check["warnings"]))

    def test_info_reports_stream_tags_and_disposition(self):
        for ext, title_key in (("mkv", "title"), ("mp4", "name")):
            tagged = self.base / f"tagged.{ext}"
            ffmpeg("-f", "lavfi", "-i", "color=c=black:s=64x36:r=30:d=1",
                   "-f", "lavfi", "-i", "sine=f=440:d=1", "-f", "lavfi", "-i", "sine=f=880:d=1",
                   "-map", "0:v", "-map", "1:a", "-map", "2:a",
                   "-metadata:s:a:0", "title=Game Audio", "-metadata:s:a:0", "language=eng",
                   "-metadata:s:a:1", "title=Mic", "-metadata:s:a:1", "language=fre",
                   "-disposition:a:0", "default", "-disposition:a:1", "comment",
                   "-c:v", "mpeg4", "-c:a", "aac", str(tagged))
            meta = media.info(tagged, self.cache)
            audio = [stream for stream in meta["streams"] if stream["type"] == "audio"]
            with self.subTest(ext=ext):
                self.assertEqual(audio[0]["tags"].get(title_key), "Game Audio")
                self.assertEqual(audio[0]["tags"].get("language"), "eng")
                self.assertIn("default", audio[0]["disposition"])
                self.assertEqual(audio[1]["tags"].get(title_key), "Mic")
                self.assertEqual(audio[1]["tags"].get("language"), "fre")
                self.assertIn("comment", audio[1]["disposition"])
                if ext == "mp4":
                    self.assertIn("handler_name", audio[0]["tags"])


@unittest.skipUnless(HAVE_MEDIA_TOOLS, SKIP_REASON)
class ContactSheetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.base = Path(cls.temp.name)
        cls.cache = cls.base / "media-cache"
        # 20 s of luma steps with no frames between 8 s and 12 s (a variable frame rate gap).
        cls.gap = cls.base / "gap.mp4"
        ffmpeg("-f", "lavfi", "-i", "nullsrc=s=320x180:r=30:d=20,geq=lum='25*floor(T/2)':cb=128:cr=128,format=yuv420p,select='lt(t,8)+gte(t,12)'",
               "-fps_mode", "vfr", "-c:v", "mpeg4", "-q:v", "2", "-g", "30", str(cls.gap))
        cls.plain = cls.base / "plain.mp4"
        ffmpeg("-f", "lavfi", "-i", "testsrc=s=320x180:r=30:d=10", "-c:v", "mpeg4", "-q:v", "3", str(cls.plain))

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def test_gap_keeps_even_spacing_and_reports_repeats(self):
        sheet = media.contact_sheet(self.gap, self.cache, count=5, columns=5, tile_width=160, labels=False)
        self.assertEqual(sheet["times"], sorted(sheet["times"]))
        self.assertEqual(sheet["times"][0:2], [0.0, 4.0])
        self.assertEqual(sheet["times"][2], sheet["times"][3])  # the 8 s tile falls in the gap and shows the 12 s frame
        self.assertEqual(sheet["repeated_tiles"], 1)
        self.assertIn("warning", sheet)

    def test_unused_cells_are_grey_not_black(self):
        sheet = media.contact_sheet(self.plain, self.cache, count=5, columns=4, tile_width=160, labels=False)
        self.assertEqual((sheet["columns"], sheet["rows"], sheet["tiles"]), (4, 2, 5))
        self.assertEqual(sheet["width"], 640)
        self.assertAlmostEqual(pixel(sheet["path"], 600, sheet["height"] - 10), 128, delta=4)

    def test_columns_never_exceed_count(self):
        sheet = media.contact_sheet(self.plain, self.cache, count=2, columns=8, tile_width=160, labels=False)
        self.assertEqual((sheet["columns"], sheet["rows"], sheet["width"]), (2, 1, 320))

    def test_labels_are_burned_when_the_font_exists(self):
        if not media.FONT.is_file():
            self.skipTest("arial.ttf is not installed")
        sheet = media.contact_sheet(self.plain, self.cache, start=2, end=6, count=2, columns=2, tile_width=160)
        self.assertTrue(sheet["labels_burned"])
        self.assertEqual(len(sheet["times"]), 2)

    def test_command_uses_one_seek_per_tile_on_a_long_media(self):
        meta = {"duration": 10800.0, "streams": [{"type": "video", "width": 1920, "height": 1080, "fps": 60}]}
        commands = []

        def fake_run(command, timeout):
            commands.append(command)
            if "-filter_complex" in command:
                Path(command[-1]).write_bytes(b"jpeg")
                lines = "".join(f"[Parsed_showinfo_{3 * k + 1} @ 0000] n:   0 pts:      0 pts_time:0.0 x\n" for k in range(36))
                return subprocess.CompletedProcess(command, 0, b"", lines.encode())
            return subprocess.CompletedProcess(command, 0, b"320,180\n", b"")

        with patch.object(media, "info", return_value=meta), patch.object(media, "_run", side_effect=fake_run), patch.object(media, "_tool", return_value="ffmpeg"):
            sheet = media.contact_sheet(self.plain, self.base / "shape-cache", count=36, columns=6)
        main = next(command for command in commands if "-filter_complex" in command)
        self.assertEqual(main.count("-ss"), 36)
        self.assertEqual(main.count("-i"), 36)
        self.assertEqual(sheet["tiles"], 36)
        self.assertNotIn("select=", " ".join(main))


@unittest.skipUnless(HAVE_MEDIA_TOOLS, SKIP_REASON)
class ContactSheetPassageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.base = Path(cls.temp.name)
        cls.bridge = Bridge(cls.base / "bridge")
        cls.cache = cls.bridge.media_cache()
        # 59.94 fps MP4 with a 440 Hz tone starting mid-range at 2.0 s.
        cls.ntsc_mp4 = cls.base / "ntsc.mp4"
        ffmpeg("-f", "lavfi", "-i", "testsrc2=s=160x90:r=60000/1001:d=6",
               "-f", "lavfi", "-i", "aevalsrc='0.5*sin(2*PI*440*t)*gte(t,2.0)':s=48000:d=6",
               "-c:v", "mpeg4", "-q:v", "3", "-c:a", "aac", str(cls.ntsc_mp4))
        # 59.94 fps MKV (ms PTS rounding, AAC priming delay, container duration > last video frame), tone from 1.5 s.
        cls.ntsc_mkv = cls.base / "ntsc.mkv"
        ffmpeg("-f", "lavfi", "-i", "testsrc2=s=160x90:r=60000/1001:d=4",
               "-f", "lavfi", "-i", "aevalsrc='0.5*sin(2*PI*440*t)*gte(t,1.5)':s=48000:d=4",
               "-c:v", "mpeg4", "-q:v", "3", "-c:a", "aac", str(cls.ntsc_mkv))
        # Exact 30 fps MP4 with a 440 Hz tone starting at 1.5 s.
        cls.exact30 = cls.base / "exact30.mp4"
        ffmpeg("-f", "lavfi", "-i", "testsrc2=s=160x90:r=30:d=6",
               "-f", "lavfi", "-i", "aevalsrc='0.5*sin(2*PI*440*t)*gte(t,1.5)':s=48000:d=6",
               "-c:v", "mpeg4", "-q:v", "3", "-c:a", "aac", str(cls.exact30))
        # Exact 24 fps video-only MP4 (no sound stream, also tests fps > 24 refusal).
        cls.video_only_24 = cls.base / "silent24.mp4"
        ffmpeg("-f", "lavfi", "-i", "testsrc2=s=160x90:r=24:d=2", "-c:v", "mpeg4", "-q:v", "3", str(cls.video_only_24))
        # VFR file with no frames between 8 s and 12 s.
        cls.gap = cls.base / "gap.mp4"
        ffmpeg("-f", "lavfi", "-i", "testsrc2=s=160x90:r=30:d=14,select='lt(t,8)+gte(t,12)'",
               "-fps_mode", "vfr", "-c:v", "mpeg4", "-q:v", "3", str(cls.gap))
        # Video ends at 2 s while audio continues to 4 s (container duration 4 s).
        cls.audio_tail = cls.base / "audio_tail.mkv"
        ffmpeg("-f", "lavfi", "-i", "testsrc2=s=160x90:r=30:d=2",
               "-f", "lavfi", "-i", "sine=f=440:r=48000:d=4",
               "-c:v", "mpeg4", "-q:v", "3", "-c:a", "aac", str(cls.audio_tail))

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def call(self, path, **arguments):
        return self.bridge.call("cutbridge_contact_sheet", {"path": str(path), **arguments})

    def test_fps_tile_count_spacing_and_audio_levels_on_59_94_and_exact_rate(self):
        half_ntsc = 0.5 * 1001 / 60000
        sheet = self.call(self.ntsc_mp4, start=0.0, end=3.0, fps=12, columns=6, tile_width=120)
        self.assertEqual((sheet["tiles"], sheet["columns"], sheet["rows"], sheet["fps"]), (36, 6, 6, 12))
        self.assertEqual(sheet["labels_burned"], media.FONT.is_file())
        self.assertIsNone(sheet["next_start"])
        self.assertEqual(len(sheet["times"]), 36)
        for k, observed in enumerate(sheet["times"]):
            self.assertAlmostEqual(observed, k / 12, delta=half_ntsc + 0.0006, msg=f"ntsc_mp4 tile {k}")
        self.assertEqual(len(sheet["levels_db"]), 36)
        self.assertTrue(all(v is None or v < -60 for v in sheet["levels_db"][:23]), sheet["levels_db"][:25])
        self.assertTrue(all(v is not None and -15 < v < -5 for v in sheet["levels_db"][24:]), sheet["levels_db"][23:])
        self.assertIsInstance(sheet["notes"], str)

        mkv = self.call(self.ntsc_mkv, start=0.0, end=2.5, fps=12, columns=6, tile_width=120, labels=False)
        self.assertEqual((mkv["tiles"], mkv["fps"]), (30, 12))
        self.assertIsNone(mkv["next_start"])
        for k, observed in enumerate(mkv["times"]):
            self.assertAlmostEqual(observed, k / 12, delta=half_ntsc + 0.001, msg=f"ntsc_mkv tile {k}")
        self.assertEqual(len(mkv["levels_db"]), 30)
        self.assertTrue(all(v is None or v < -60 for v in mkv["levels_db"][:17]), mkv["levels_db"][:20])
        self.assertTrue(all(v is not None and -15 < v < -5 for v in mkv["levels_db"][18:]), mkv["levels_db"][17:])

        exact = self.call(self.exact30, start=0.5, end=2.5, fps=10, columns=5, tile_width=120, labels=False)
        self.assertEqual((exact["tiles"], exact["columns"], exact["rows"], exact["fps"]), (20, 5, 4, 10))
        self.assertIsNone(exact["next_start"])
        for k, observed in enumerate(exact["times"]):
            self.assertAlmostEqual(observed, 0.5 + k / 10, delta=0.5 / 30 + 0.0006, msg=f"exact30 tile {k}")
        self.assertEqual(len(exact["levels_db"]), 20)
        self.assertTrue(all(v is None or v < -60 for v in exact["levels_db"][:9]), exact["levels_db"][:12])
        self.assertTrue(all(v is not None and -15 < v < -5 for v in exact["levels_db"][10:]), exact["levels_db"][9:])

    def test_chaining_next_start_covers_range_with_no_repeat_and_no_hole(self):
        half_ntsc = 0.5 * 1001 / 60000
        # 59.94 fps at 12 fps across two pages: [0, 3) + [3, 5.5) = 66 tiles.
        p1 = self.call(self.ntsc_mp4, start=0.0, end=5.5, fps=12, columns=6, tile_width=100, labels=False)
        self.assertEqual((p1["tiles"], p1["next_start"]), (36, 3.0))
        p2 = self.call(self.ntsc_mp4, start=p1["next_start"], end=5.5, fps=12, columns=6, tile_width=100, labels=False)
        self.assertEqual(p2["tiles"], 30)
        self.assertIsNone(p2["next_start"])
        combined = p1["times"] + p2["times"]
        self.assertEqual(len(combined), 66)
        self.assertTrue(all(b > a for a, b in zip(combined, combined[1:])), combined)
        for k, observed in enumerate(combined):
            self.assertAlmostEqual(observed, k / 12, delta=half_ntsc + 0.0006)
        self.assertAlmostEqual(p2["times"][0] - p1["times"][-1], 1 / 12, delta=1001 / 60000 + 0.001)

        # 59.94 fps at a non-divisor rate (7 fps) across two pages over [0, 6).
        q1 = self.call(self.ntsc_mp4, start=0.0, end=6.0, fps=7, columns=6, tile_width=100, labels=False)
        self.assertEqual(q1["tiles"], 36)
        self.assertAlmostEqual(q1["next_start"], 36 / 7, delta=1e-5)
        q2 = self.call(self.ntsc_mp4, start=q1["next_start"], end=6.0, fps=7, columns=6, tile_width=100, labels=False)
        self.assertEqual(q2["tiles"], 6)
        self.assertIsNone(q2["next_start"])
        q_all = q1["times"] + q2["times"]
        self.assertTrue(all(b > a for a, b in zip(q_all, q_all[1:])), q_all)
        for k, observed in enumerate(q_all):
            self.assertAlmostEqual(observed, k / 7, delta=half_ntsc + 0.0006)

        # Exact 30 fps at 30 fps across two pages: every frame once, none skipped.
        e1 = self.call(self.exact30, start=0.0, end=2.0, fps=30, columns=6, tile_width=100, labels=False)
        self.assertEqual((e1["tiles"], e1["next_start"]), (36, 1.2))
        e2 = self.call(self.exact30, start=e1["next_start"], end=2.0, fps=30, columns=6, tile_width=100, labels=False)
        self.assertEqual(e2["tiles"], 24)
        self.assertIsNone(e2["next_start"])
        self.assertEqual(e1["times"] + e2["times"], [round(k / 30, 3) for k in range(60)])

        # 59.94 fps MKV chained to EOF (container duration 4.021 > last video frame 3.987): never returns an empty next_start.
        start, mkv_times, pages = 0.0, [], 0
        while start is not None:
            page = self.call(self.ntsc_mkv, start=start, fps=30, columns=6, tile_width=100, labels=False)
            self.assertEqual(len(page["levels_db"]), page["tiles"])
            mkv_times.extend(page["times"])
            start = page["next_start"]
            pages += 1
            self.assertLessEqual(pages, 5)
        self.assertEqual(len(mkv_times), 120)
        self.assertTrue(all(b > a for a, b in zip(mkv_times, mkv_times[1:])))

    def test_a_start_between_frames_still_reaches_the_last_frame(self):
        # 37 frames at 30 fps: from start 0.01 the second sheet's only frame (1.2 s) lies just before its start.
        clip = self.base / "frames37.mp4"
        ffmpeg("-f", "lavfi", "-i", "testsrc2=s=160x90:r=30", "-frames:v", "37", "-c:v", "mpeg4", "-q:v", "3", str(clip))
        first = self.call(clip, start=0.01, fps=30, columns=6, tile_width=100, labels=False)
        self.assertEqual(first["tiles"], 36)
        self.assertIsNotNone(first["next_start"])
        last = self.call(clip, start=first["next_start"], fps=30, columns=6, tile_width=100, labels=False)
        self.assertEqual((last["times"], last["next_start"]), ([1.2], None))
        # A span shorter than a frame shows the frame nearest its start instead of refusing.
        self.assertEqual(self.call(self.exact30, start=0.005, end=0.025, fps=10, labels=False)["times"], [0.0])

    def test_video_only_file_omits_levels_db_and_explains_in_notes(self):
        sheet = self.call(self.video_only_24, start=0.0, end=1.0, fps=12, columns=4, tile_width=120, labels=False)
        self.assertEqual((sheet["tiles"], sheet["fps"]), (12, 12))
        self.assertIsNone(sheet["next_start"])
        self.assertNotIn("levels_db", sheet)
        self.assertIsInstance(sheet["notes"], str)
        self.assertIn("audio", sheet["notes"].lower())

    def test_fps_refusals_name_the_fix(self):
        with self.assertRaisesRegex(ToolError, "not both") as err:
            self.call(self.exact30, fps=12, count=8)
        self.assertIn("omit", str(err.exception))
        with self.assertRaisesRegex(ToolError, "not both"):
            media.contact_sheet(self.exact30, self.cache, fps=12, count=8)

        with self.assertRaisesRegex(ToolError, "24") as err:
            self.call(self.video_only_24, fps=25)
        self.assertIn("fps <=", str(err.exception))

        for label, path, start, end, rate in (
            ("sub-frame span", self.exact30, 0.018, 0.030, 10),
            ("vfr gap", self.gap, 9.0, 11.0, 6),
            ("audio-only tail", self.audio_tail, 2.5, 3.5, 6),
        ):
            with self.subTest(case=label):
                with self.assertRaisesRegex(ToolError, "(?i)no video frame") as err:
                    self.call(path, start=start, end=end, fps=rate, labels=False)
                self.assertRegex(str(err.exception), "widen|move")

    def test_fps_is_part_of_the_cache_key(self):
        slow = self.call(self.exact30, start=0.0, end=2.0, fps=6, columns=4, tile_width=100, labels=False)
        fast = self.call(self.exact30, start=0.0, end=2.0, fps=12, columns=4, tile_width=100, labels=False)
        self.assertEqual((slow["tiles"], fast["tiles"]), (12, 24))
        self.assertNotEqual(slow["path"], fast["path"])
        self.assertEqual((slow["cached"], fast["cached"]), (False, False))
        again = self.call(self.exact30, start=0.0, end=2.0, fps=12, columns=4, tile_width=100, labels=False)
        self.assertTrue(again["cached"])
        self.assertEqual(again["path"], fast["path"])

    def test_reply_without_fps_is_unchanged(self):
        sheet = self.call(self.ntsc_mp4, start=0.0, end=3.0, count=4, columns=2, tile_width=120, labels=False)
        for key in ("fps", "next_start", "levels_db", "notes"):
            self.assertNotIn(key, sheet)
        self.assertEqual(sheet["tiles"], 4)


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.cache = Path(self.temp.name) / "media-cache"
        self.cache.mkdir()

    def entry(self, key, size=1000):
        def build(base):
            image = base.with_suffix(".jpg")
            image.write_bytes(b"x" * size)
            return {"kind": "image", "path": str(image)}
        return media._cached(self.cache, key * 24, build)

    def test_pruning_deletes_only_files_cutbridge_made(self):
        foreign, folder = self.cache / "my-project-notes.txt", self.cache / "nested"
        foreign.write_text("keep")
        folder.mkdir()
        (folder / "inner.txt").write_text("keep")
        lookalike = self.cache / ("a" * 24 + ".txt")
        lookalike.write_text("keep")
        with patch.object(media, "CACHE_LIMIT", 1):
            self.entry("a")
            self.entry("b")
        self.assertTrue(foreign.is_file() and lookalike.is_file() and (folder / "inner.txt").is_file())
        self.assertFalse((self.cache / ("a" * 24 + ".jpg")).exists())

    def test_old_vegas_snapshots_and_previews_are_pruned_too(self):
        snapshot, preview = self.cache / "snapshot-0123456789ab-00.png", self.cache / "preview-0123456789ab-03.png"
        mine = self.cache / "snapshot-final.png"
        for path in (snapshot, preview, mine):
            path.write_bytes(b"x" * 1000)
            os.utime(path, (1000, 1000))
        with patch.object(media, "CACHE_LIMIT", 1500):
            self.entry("a")
        self.assertFalse(snapshot.exists() or preview.exists())
        self.assertTrue(mine.exists(), "not a name the server chose")

    def test_vanishing_file_during_pruning_is_not_fatal(self):
        self.entry("a")
        real = os.unlink
        calls = []

        def vanishing(path):
            calls.append(path)
            real(path)
            raise FileNotFoundError(path)  # another process deleted it first

        with patch.object(media, "CACHE_LIMIT", 1), patch.object(media.os, "unlink", vanishing):
            self.entry("b")
        self.assertTrue(calls)

    def test_a_hit_counts_as_use_and_survives_pruning(self):
        self.entry("a")
        self.entry("b")
        for name, age in (("a", 1000), ("b", 2000)):  # b is newer than a
            for suffix in (".json", ".jpg"):
                os.utime(self.cache / (name * 24 + suffix), (age, age))
        self.assertTrue(self.entry("a")["cached"])  # refreshes a to now
        with patch.object(media, "CACHE_LIMIT", 2500):
            self.entry("c")
        self.assertTrue((self.cache / ("a" * 24 + ".jpg")).is_file())
        self.assertFalse((self.cache / ("b" * 24 + ".jpg")).exists())

    # CB-06: two clients (threads here; nothing in _cached is process-local) build the same uncached entry. Both finish
    # their image, then both publish metadata together: the interleaving that made one of them fail.
    def test_two_clients_building_the_same_entry_both_succeed(self):
        key = "d" * 24
        built, published = threading.Barrier(2), threading.Barrier(2)
        real_replace = os.replace
        order, first_done = [], threading.Event()

        def build(base):
            image = base.with_suffix(".jpg")
            image.write_bytes(b"complete image")
            built.wait(10)
            return {"kind": "image", "path": str(image)}

        def replace_together(source, target):
            if Path(target).suffix != ".json":
                return real_replace(source, target)
            published.wait(10)  # both metadata files are written; the second rename starts after the first one ends
            order.append(source)
            if len(order) == 1:
                try:
                    return real_replace(source, target)
                finally:
                    first_done.set()
            first_done.wait(10)
            return real_replace(source, target)

        results, errors = [], []

        def client():
            try:
                results.append(media._cached(self.cache, key, build))
            except Exception as error:  # reported below
                errors.append(error)

        with patch.object(media.os, "replace", replace_together):
            threads = [threading.Thread(target=client) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(20)
        self.assertEqual(errors, [])
        self.assertEqual([result["path"] for result in results], [str(self.cache / f"{key}.jpg")] * 2)
        self.assertEqual((self.cache / f"{key}.jpg").read_bytes(), b"complete image")
        self.assertEqual(sorted(path.name for path in self.cache.iterdir()), [f"{key}.jpg", f"{key}.json"], "no staging file left")
        self.assertTrue(media._cached(self.cache, key, build)["cached"])

    def test_a_reader_never_sees_a_partial_image_or_its_metadata(self):
        key = "e" * 24
        seen = {}

        def build(base):
            image = base.with_suffix(".png")
            with open(image, "wb") as handle:
                handle.write(b"first half")
                handle.flush()
                seen["image"] = (self.cache / f"{key}.png").exists()
                seen["metadata"] = (self.cache / f"{key}.json").exists()
                handle.write(b" second half")
            return {"kind": "image", "path": str(image)}

        result = media._cached(self.cache, key, build)
        self.assertEqual(seen, {"image": False, "metadata": False}, "nothing is published while the image is written")
        self.assertEqual(Path(result["path"]).read_bytes(), b"first half second half")
        self.assertEqual(result["bytes"], len(b"first half second half"))

    def test_staging_images_left_by_a_crash_are_pruned_after_an_hour(self):
        old = self.cache / f".{'1' * 24}-{'2' * 32}.jpg"
        fresh = self.cache / f".{'3' * 24}-{'4' * 32}.png"
        lookalike = self.cache / ".notes-old.jpg"
        for path in (old, fresh, lookalike):
            path.write_bytes(b"x")
        os.utime(old, (1000, 1000))
        os.utime(lookalike, (1000, 1000))
        self.entry("a")
        self.assertFalse(old.exists())
        self.assertTrue(fresh.exists(), "a builder may still be writing it")
        self.assertTrue(lookalike.exists(), "not a CutBridge staging name")

    def test_every_kind_of_staging_file_left_by_a_crash_is_pruned(self):
        base = f".{'1' * 24}-{'2' * 32}"
        old = [self.cache / name for name in (f"{base}.hook", f"{base}.fx.gray", f"{base}.psnr.txt", f"{base}.label0.txt", f"{base}.srt",
                                              f"{base}.pgm", ".cutbridge-ab12cd34.tmp")]
        others = [self.cache / name for name in (f"{base}", ".cutbridge-notes.txt", "11.hook")]
        for path in old + others:
            path.write_bytes(b"x")
            os.utime(path, (1000, 1000))
        self.entry("a")
        self.assertEqual([path.name for path in old if path.exists()], [])
        self.assertEqual([path.name for path in others if not path.exists()], [])

    def test_unused_files_expire_after_the_days_the_user_sets(self):
        ages = {"b": 40, "c": 20, "d": 3}
        for setting, kept in ((None, "cd"), ("7", "d"), ("0", "bcd"), ("soon", "cd"), ("-1", "cd"), ("9999", "cd")):
            with self.subTest(setting=setting), patch.dict(os.environ):
                os.environ.pop("CUTBRIDGE_CACHE_DAYS", None)
                for name in ages:
                    self.entry(name)
                note = self.cache / "my-notes.txt"
                note.write_text("keep")
                os.utime(note, (1000, 1000))
                for name, days in ages.items():
                    for suffix in (".json", ".jpg"):
                        at = time.time() - days * 86400
                        os.utime(self.cache / (name * 24 + suffix), (at, at))
                if setting is not None:
                    os.environ["CUTBRIDGE_CACHE_DAYS"] = setting
                media._prune(self.cache)
                self.assertEqual("".join(name for name in ages if (self.cache / (name * 24 + ".jpg")).exists()), kept)
                self.assertTrue(note.exists())

    def test_a_video_is_published_cached_and_pruned_like_an_image(self):
        key = "c" * 24

        def build(base):
            clip = base.with_suffix(".mp4")
            clip.write_bytes(b"v" * 1000)
            return {"kind": "video", "path": str(clip)}

        result = media._cached(self.cache, key, build)
        self.assertEqual((result["path"], result["bytes"], result["cached"]), (str(self.cache / f"{key}.mp4"), 1000, False))
        self.assertEqual(sorted(path.name for path in self.cache.iterdir()), [f"{key}.json", f"{key}.mp4"], "no staging file left")
        self.assertTrue(media._cached(self.cache, key, build)["cached"])
        old = self.cache / f".{'5' * 24}-{'6' * 32}.mp4"   # a staging clip a crash left
        old.write_bytes(b"x")
        os.utime(old, (1000, 1000))
        for suffix in (".json", ".mp4"):
            os.utime(self.cache / f"{key}{suffix}", (1000, 1000))
        with patch.object(media, "CACHE_LIMIT", 1500):
            self.entry("a")
        self.assertFalse((self.cache / f"{key}.mp4").exists() or old.exists())

    def test_a_failed_build_leaves_no_staging_file(self):
        def build(base):
            base.with_suffix(".jpg").write_bytes(b"partial")
            raise ToolError("No frame was decoded at that time")

        with self.assertRaises(ToolError):
            media._cached(self.cache, "f" * 24, build)
        self.assertEqual(list(self.cache.iterdir()), [])


class ToolLookupTests(unittest.TestCase):
    def test_planted_ffprobe_in_the_working_directory_is_never_used(self):
        if os.name != "nt":
            self.skipTest("the current directory is searched for executables only on Windows")
        code = ("import os, sys; sys.path.insert(0, sys.argv[1]); os.environ.pop('NoDefaultCurrentDirectoryInExePath', None)\n"
                "from cutbridge import media\n"
                "try:\n    print(media._tool('ffprobe'))\nexcept Exception as error:\n    print('refused:', error)\n")
        root = str(Path(__file__).resolve().parent.parent)
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "ffprobe.exe").write_bytes(b"")
            for path in (str(Path(sys.executable).parent), os.environ["PATH"]):
                with self.subTest(path=path[:30]):
                    env = {key: value for key, value in os.environ.items() if key != "NoDefaultCurrentDirectoryInExePath"}
                    env["PATH"] = path
                    out = subprocess.run([sys.executable, "-c", code, root], cwd=folder, env=env, capture_output=True, text=True, check=True).stdout.strip()
                    self.assertNotIn(folder, out)
                    self.assertTrue(out.startswith("refused:") or Path(out).is_absolute(), out)

    def test_relative_search_result_is_refused(self):
        with patch.object(media.shutil, "which", return_value=r".\ffprobe.EXE"), self.assertRaisesRegex(ToolError, "relative"):
            media._tool("ffprobe")


class FakeStat:
    def __init__(self, tag=None, attributes=None, mode=0o100644):
        self.st_mode = mode
        if attributes is not None:
            self.st_file_attributes = attributes
        if tag is not None:
            self.st_reparse_tag = tag


class ListMediaTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)

    def fill(self, count, other=0):
        for number in range(count):
            (self.folder / f"clip{number:05d}.mp4").touch()
        for number in range(other):
            (self.folder / f"note{number:05d}.txt").touch()

    def test_only_name_surrogate_reparse_points_are_links(self):
        for tag, expected in ((0xA0000003, True), (0xA000000C, True), (0x9000601A, False), (0x8000001B, False)):
            with self.subTest(tag=hex(tag)):
                self.assertEqual(media.is_link(FakeStat(tag, 0x420)), expected)
        self.assertTrue(media.is_link(FakeStat(None, 0x400)))  # unknown tag: the safe side
        self.assertTrue(media.is_link(FakeStat(None, 0, mode=0o120000)))
        self.assertFalse(media.is_link(FakeStat(None, 0x20)))

    def test_exactly_the_cap_is_not_reported_as_truncated(self):
        self.fill(media.MAX_LISTED_MEDIA, other=3)
        result = media.list_media(str(self.folder))
        self.assertEqual(result["total"], media.MAX_LISTED_MEDIA)
        self.assertFalse(result["truncated"])
        self.assertEqual(result["skipped_entries"], sum(result["skipped_reasons"].values()))

    def test_beyond_the_cap_is_truncated_and_says_why(self):
        self.fill(2500)
        result = media.list_media(str(self.folder))
        self.assertEqual(result["total"], media.MAX_LISTED_MEDIA)
        self.assertTrue(result["truncated"])
        self.assertEqual(result["truncated_reason"], "media")
        self.assertEqual(result["limits"]["max_media"], media.MAX_LISTED_MEDIA)

    def test_links_are_skipped_with_a_reason_and_a_link_root_is_refused(self):
        target = self.folder / "real"
        target.mkdir()
        (target / "a.mp4").touch()
        link = self.folder / "link"
        try:
            if os.name == "nt":
                subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)
            else:
                os.symlink(target, link)
        except (OSError, subprocess.CalledProcessError):
            self.skipTest("cannot create a link or junction here")
        result = media.list_media(str(self.folder), recursive=True)
        self.assertEqual([Path(item["path"]).name for item in result["media"]], ["a.mp4"])
        self.assertEqual(result["skipped_reasons"], {"link": 1})
        with self.assertRaises(ToolError):
            media.list_media(str(link))

    def test_an_inaccessible_folder_is_named_and_counted(self):
        (self.folder / "a.mp4").touch()
        (self.folder / "locked").mkdir()
        real = os.scandir
        def refusing(path="."):
            if Path(path).name == "locked":
                raise PermissionError(13, "denied")
            return real(path)
        with patch.object(media.os, "scandir", side_effect=refusing):
            result = media.list_media(str(self.folder), recursive=True)
        self.assertEqual([Path(item["path"]).name for item in result["media"]], ["a.mp4"])
        self.assertEqual((result["unreadable_count"], result["skipped_reasons"]), (1, {"unreadable_directory": 1}))
        self.assertEqual([(Path(item["path"]).name, item["reason"]) for item in result["unreadable"]], [("locked", "unreadable_directory")])

    def test_projects_flag_lists_only_veg_files(self):
        for name in ("a.veg", "B.VEG", "a.veg.bak", "clip.mp4", "notes.txt"):
            (self.folder / name).touch()
        (self.folder / "sub").mkdir()
        (self.folder / "sub" / "c.veg").touch()
        names = lambda result: sorted((Path(item["path"]).name for item in result["media"]), key=str.casefold)
        self.assertEqual(names(media.list_media(str(self.folder), projects=True)), ["a.veg", "B.VEG"])
        self.assertEqual(names(media.list_media(str(self.folder), recursive=True, projects=True)), ["a.veg", "B.VEG", "c.veg"])
        self.assertEqual(names(media.list_media(str(self.folder))), ["clip.mp4"])

    def test_pages_follow_next_offset_and_newest_sorts_by_modification(self):
        for number in range(5):
            path = self.folder / f"c{number}.mp4"
            path.touch()
            os.utime(path, (1_700_000_000 + number, 1_700_000_000 + (number * 7) % 5))  # c0, c3, c1, c4, c2 oldest first
        first = media.list_media(str(self.folder), limit=2)
        self.assertEqual([Path(item["path"]).name for item in first["media"]], ["c0.mp4", "c1.mp4"])
        self.assertEqual((first["total"], first["next_offset"], first["truncated"]), (5, 2, False))
        last = media.list_media(str(self.folder), limit=2, offset=4, token=first["token"])
        self.assertEqual(([Path(item["path"]).name for item in last["media"]], last["next_offset"]), (["c4.mp4"], None))
        newest = media.list_media(str(self.folder), sort="newest")
        self.assertEqual([Path(item["path"]).name for item in newest["media"]], ["c2.mp4", "c4.mp4", "c1.mp4", "c3.mp4", "c0.mp4"])
        self.assertEqual(newest["media"][0]["modified"], "2023-11-14T22:13:24Z")

    def test_a_listing_that_changed_between_pages_is_refused_not_skipped(self):
        for number, name in enumerate("abcd"):
            path = self.folder / f"{name}.mp4"
            path.touch()
            os.utime(path, (1_700_000_000 + number, 1_700_000_000 + number))
        names = lambda result: [Path(item["path"]).stem for item in result["media"]]
        first = media.list_media(str(self.folder), limit=2, sort="newest")
        self.assertEqual((names(first), first["next_offset"]), (["d", "c"], 2))
        self.assertRegex(first["token"], r"^[0-9a-f]{16}$")
        (self.folder / "d.mp4").unlink()
        with self.assertRaisesRegex(ToolError, "changed"):
            media.list_media(str(self.folder), limit=2, sort="newest", offset=2, token=first["token"])
        with self.assertRaisesRegex(ToolError, "token"):
            media.list_media(str(self.folder), limit=2, sort="newest", offset=2)
        again = media.list_media(str(self.folder), limit=2, sort="newest")
        rest = media.list_media(str(self.folder), limit=2, sort="newest", offset=again["next_offset"], token=again["token"])
        self.assertEqual((names(again), names(rest), rest["next_offset"]), (["c", "b"], ["a"], None))
        self.assertEqual(rest["token"], again["token"])
        with self.assertRaisesRegex(ToolError, "changed"):
            media.list_media(str(self.folder), limit=2, sort="path", offset=2, token=again["token"])
        (self.folder / "c.mp4").write_bytes(b"growing")  # still the newest: a recording in progress keeps the pages valid
        os.utime(self.folder / "c.mp4", (1_700_000_100, 1_700_000_100))
        self.assertEqual(media.list_media(str(self.folder), limit=2, sort="newest")["token"], again["token"])

    def test_match_filters_names_before_the_cap_and_ignores_case(self):
        for name in ("2026-11-07 a.mp4", "2026-11-07 a.MKV", "other.mp4"):
            (self.folder / name).touch()
        result = media.list_media(str(self.folder), match="2026-11-07 A")
        self.assertEqual(sorted(Path(item["path"]).name for item in result["media"]), ["2026-11-07 a.MKV", "2026-11-07 a.mp4"])
        self.assertEqual(result["total"], 2)

    def test_every_skip_has_a_reason(self):
        self.fill(2)
        with patch.object(media.os, "scandir", side_effect=PermissionError):
            result = media.list_media(str(self.folder))
        self.assertEqual(result["skipped_reasons"], {"unreadable_directory": 1})
        self.assertEqual(result["skipped_entries"], 1)


class WindowTests(unittest.TestCase):
    def test_bar_energy_includes_an_exact_final_sample_boundary(self):
        # At 75 BPM (19.21 - 0.01) / 3.2 is just below 6 in floating point.
        pcm = [1000, 1000] * 153680
        bars, shifts = media._bar_energy(pcm, start=0, end=19.21, first=0.01, beat=0.8)
        self.assertEqual([bar["start"] for bar in bars], [0.01, 3.21, 6.41, 9.61, 12.81, 16.01])
        self.assertEqual(shifts, [])
        self.assertEqual(len(media._bar_energy(pcm[:-2], 0, 19.21, 0.01, 0.8)[0]), 5)
        self.assertEqual(len(media._bar_energy(pcm, 0, 19.21 - 1 / media.BEAT_RATE, 0.01, 0.8)[0]), 5)

    def test_energy_threshold_uses_unrounded_levels_in_both_directions(self):
        # 5018 -> 10000 is 5.989 dB, 5000 -> 10000 is 6.021 dB. Both display as 6.0 dB.
        pcm = [0, 5018] * 16000 + [0, 10000] * 16000 + [0, 5018] * 16000
        pcm += [0, 10000] * 16000 + [0, 5000] * 16000 + [0, 10000] * 16000
        bars, shifts = media._bar_energy(pcm, 0, 12, 0, 0.5)
        self.assertEqual(len(bars), 6)
        self.assertEqual([(row["start"], row["full_delta_db"]) for row in shifts], [(8, -6.0), (10, 6.0)])

    def test_beat_grid_rejects_short_decodes_when_stream_duration_is_unknown(self):
        meta = {"duration": 25, "streams": [{"type": "video"}, {"type": "audio"}]}
        with tempfile.TemporaryDirectory() as folder, patch.object(media, "info", return_value=meta), \
                patch.object(media, "_tool", return_value="ffmpeg"), patch.object(media, "_run") as run:
            for samples in (0, 4400, 10 * media.BEAT_RATE - 1):
                run.return_value.stdout = bytes(samples * 4)
                with self.subTest(samples=samples), self.assertRaisesRegex(ToolError, "at least 10 s"):
                    media.beat_grid(Path(__file__), Path(folder), energy=True)
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_beat_grid_uses_decoded_duration_and_ignores_stale_timing_cache(self):
        meta = {"duration": 25, "streams": [{"type": "video"}, {"type": "audio"}]}
        source = Path(__file__)
        with tempfile.TemporaryDirectory() as folder, patch.object(media, "info", return_value=meta), \
                patch.object(media, "_tool", return_value="ffmpeg"), patch.object(media, "_run") as run:
            cache = Path(folder)
            run.return_value.stdout = bytes(10 * media.BEAT_RATE * 4)
            key = media._key(source, "beat_grid", start=0.0, end=25, bpm_min=70.0, bpm_max=200.0)
            write_json(cache / (key + ".json"), {"kind": "beat_grid", "end": 25})
            grid = media.beat_grid(source, cache)
            self.assertEqual(grid["end"], 10)
            self.assertLessEqual(grid["beats"][-1], 10)
            self.assertTrue(media.beat_grid(source, cache)["cached"])
            self.assertEqual(run.call_count, 1)

    def test_bar_energy_floors_silence_and_flags_a_low_only_shift(self):
        # Two complete bars and half a bar of audio in a longer container.
        pcm = [0, 16384] * 16000 + [8192, 16384] * 16000 + [0, 0] * 8000
        bars, shifts = media._bar_energy(pcm, start=0, end=8, first=0, beat=0.5)
        self.assertEqual(bars, [{"start": 0, "full_db": -6.0, "low_db": -96.0},
                                {"start": 2, "full_db": -6.0, "low_db": -12.0}])
        self.assertEqual(shifts, [{"start": 2, "full_delta_db": 0.0, "low_delta_db": 84.0}])

    def test_default_window_keeps_long_files_within_the_cap_and_is_reported(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "long.wav"
            source.write_bytes(b"x")
            meta = {"duration": 7200.0, "streams": [{"type": "audio"}]}
            stdout = b"".join(f"frame:{n} pts:{n} pts_time:{n * 7.2}\nlavfi.astats.Overall.RMS_level=-20.0\n".encode() for n in range(3))
            with patch.object(media, "info", return_value=meta), patch.object(media, "_tool", return_value="ffmpeg"), \
                    patch.object(media, "_run", return_value=subprocess.CompletedProcess([], 0, stdout, b"")) as run:
                result = media.audio_levels(source, Path(folder) / "cache")
            self.assertAlmostEqual(result["window"], 7.2)
            command = run.call_args.args[0]
            self.assertIn("asetnsamples=n=345600", command[command.index("-af") + 1])
            with patch.object(media, "info", return_value=meta), self.assertRaisesRegex(ToolError, "windows"):
                media.audio_levels(source, Path(folder) / "cache", window=1.0)
            long_meta = {"duration": 100000.0, "streams": [{"type": "audio"}]}
            with patch.object(media, "info", return_value=long_meta), self.assertRaisesRegex(ToolError, "windows"):
                media.audio_levels(source, Path(folder) / "cache")

    def test_too_many_windows_error_reports_smallest_accepted_window(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "long.wav"
            source.write_bytes(b"x")
            cache = Path(folder) / "cache"
            meta = {"duration": 10537.0, "streams": [{"type": "audio"}]}
            with patch.object(media, "info", return_value=meta), self.assertRaisesRegex(ToolError, r"10\.6"):
                media.audio_levels(source, cache, window=10.0)
            stdout = b"frame:0 pts:0 pts_time:0\nlavfi.astats.Overall.RMS_level=-20.0\n"
            with patch.object(media, "info", return_value=meta), patch.object(media, "_tool", return_value="ffmpeg"), \
                    patch.object(media, "_run", return_value=subprocess.CompletedProcess([], 0, stdout, b"")):
                self.assertEqual(media.audio_levels(source, cache, window=10.6)["window"], 10.6)
            # 2300.0 / 2.3 is 1000.0000000000001 in binary float: automatic mode and error hint must avoid it.
            edge = {"duration": 2300.0, "streams": [{"type": "audio"}]}
            with patch.object(media, "info", return_value=edge), patch.object(media, "_tool", return_value="ffmpeg"), \
                    patch.object(media, "_run", return_value=subprocess.CompletedProcess([], 0, stdout, b"")):
                auto = media.audio_levels(source, cache)
            self.assertEqual(auto["window"], 2.4)
            with patch.object(media, "info", return_value=edge), self.assertRaisesRegex(ToolError, r"2\.4"):
                media.audio_levels(source, cache, window=1.0)
            over_cap = {"duration": 100000.0, "streams": [{"type": "audio"}]}
            with patch.object(media, "info", return_value=over_cap), self.assertRaisesRegex(ToolError, r"60000"):
                media.audio_levels(source, cache)


@unittest.skipUnless(HAVE_MEDIA_TOOLS, SKIP_REASON)
class AnalysisToolTests(unittest.TestCase):
    """frame_sheet, detect, beat_grid and compare on generated media whose cuts, silences and tempo are known."""

    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        base = Path(cls.temp.name)
        cls.pattern = base / "pattern.mp4"  # moving test pattern: every frame differs
        ffmpeg("-f", "lavfi", "-i", "testsrc2=s=320x180:r=30:d=4", "-c:v", "mpeg4", "-q:v", "2", str(cls.pattern))
        cls.square = base / "square.mp4"  # 4:3 at 25 fps
        ffmpeg("-f", "lavfi", "-i", "testsrc=s=240x180:r=25:d=3", "-c:v", "mpeg4", "-q:v", "2", str(cls.square))
        # Cuts at 2 s (pattern to red) and 4 s (red to two blue frames, then red again).
        cls.cuts = base / "cuts.mp4"
        ffmpeg("-f", "lavfi", "-i", "testsrc2=s=320x180:r=30:d=2", "-f", "lavfi", "-i", "color=c=red:s=320x180:r=30:d=2",
               "-f", "lavfi", "-i", "color=c=blue:s=320x180:r=30:d=1", "-f", "lavfi", "-i", "color=c=red:s=320x180:r=30:d=1",
               "-filter_complex", "[2]trim=end_frame=2,setpts=PTS-STARTPTS[flash];[0][1][flash][3]concat=n=4:v=1[v]", "-map", "[v]",
               "-c:v", "mpeg4", "-q:v", "2", str(cls.cuts))
        cls.gray = base / "gray.mp4"
        ffmpeg("-f", "lavfi", "-i", "color=c=gray:s=320x180:r=30:d=2", "-c:v", "mpeg4", "-q:v", "2", str(cls.gray))
        cls.pauses = base / "pauses.wav"  # tone, silence from 1 s to 2.5 s, tone
        ffmpeg("-f", "lavfi", "-i", "aevalsrc='0.5*sin(2*PI*440*t)*(lt(t,1)+gte(t,2.5))':s=48000:d=4", str(cls.pauses))
        # 128 BPM: decaying 60 Hz kicks from 0.25 s, with noise hi-hats between them.
        beat = 60 / 128
        cls.kicks = base / "kicks.wav"
        ffmpeg("-f", "lavfi", "-i", f"aevalsrc='0.8*sin(2*PI*60*t)*exp(-40*mod(t-0.25+{beat}*100,{beat}))*gte(t,0.25)"
               f"+0.1*random(0)*exp(-200*mod(t-0.25+{beat}*100.5,{beat}))':s=44100:d=40:c=stereo", str(cls.kicks))
        cls.bridge = Bridge(base / "bridge")

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def test_frame_sheet_lines_up_files_of_any_size(self):
        sheet = self.bridge.call("cutbridge_frame_sheet", {"columns": 2, "items": [
            {"path": str(self.pattern), "time": 1}, {"path": str(self.square), "time": 2, "label": "it's 50% : a\\b"},
            {"path": str(self.pattern), "time": 3, "crop": {"x": 0.5, "y": 0, "width": 0.5, "height": 0.5}}]})
        self.assertEqual((sheet["width"], sheet["height"]), (640, 360))  # two 16:9 cells of 320 per row, two rows
        self.assertEqual([tile["observed_time"] for tile in sheet["tiles"]], [1.0, 2.0, 3.0])
        self.assertTrue(Path(sheet["path"]).is_file())
        with self.assertRaisesRegex(ToolError, "not before the end"):
            self.bridge.call("cutbridge_frame_sheet", {"items": [{"path": str(self.square), "time": 5}]})

    def test_frame_sheet_guides_mark_the_thirds_and_the_sides_the_caller_reserves(self):
        def pixels(**options):
            sheet = self.bridge.call("cutbridge_frame_sheet", {"items": [{"path": str(self.gray), "time": 1}], "labels": False, **options})
            data = subprocess.run([shutil.which("ffmpeg"), "-v", "error", "-i", sheet["path"], "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                                  check=True, capture_output=True, timeout=60).stdout
            return sheet, lambda x, y: tuple(data[(y * 320 + x) * 3:(y * 320 + x) * 3 + 3])

        plain, at = pixels()
        self.assertNotIn("guides", plain)
        base = at(50, 90)
        thirds, at = pixels(guides={})
        self.assertEqual(thirds["guides"], {})
        self.assertNotEqual(thirds["path"], plain["path"])
        for x, y in ((106, 90), (213, 90), (50, 60), (50, 120)):                       # one line at each third
            self.assertGreater(max(at(px, py)[1] for px in range(x - 1, x + 2) for py in range(y - 1, y + 2)), base[1] + 25)
        self.assertAlmostEqual(at(50, 90)[1], base[1], delta=6)
        _, at = pixels(guides={"top": 0.1, "right": 0.15, "bottom": 0.25, "left": 0})
        for (x, y), reserved in {(50, 8): True, (300, 90): True, (50, 170): True, (50, 145): True, (5, 90): False, (50, 90): False}.items():
            red, green, _ = at(x, y)
            self.assertEqual(red - green > 40, reserved, (x, y, red, green))
        for wrong in ({"top": 0.6}, {"middle": 0.1}, {"top": -0.1}):
            with self.subTest(wrong=wrong), self.assertRaises(ToolError):
                self.bridge.call("cutbridge_frame_sheet", {"items": [{"path": str(self.gray), "time": 1}], "guides": wrong})

    def test_guides_follow_the_crop_and_stay_on_the_picture(self):
        # A 9:16 crop of a 16:9 frame fills 101 of the cell's 320 columns: the reserved right side is inside it, never on the grey bars.
        sheet = self.bridge.call("cutbridge_frame_sheet", {"items": [{"path": str(self.gray), "time": 1, "crop": {"x": 0.3, "y": 0, "width": 0.31640625, "height": 1}}],
                                                           "labels": False, "guides": {"right": 0.2}})
        data = subprocess.run([shutil.which("ffmpeg"), "-v", "error", "-i", sheet["path"], "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                              check=True, capture_output=True, timeout=60).stdout
        red = [x for x in range(320) if data[(90 * 320 + x) * 3] - data[(90 * 320 + x) * 3 + 1] > 40]
        self.assertTrue(red and 185 <= red[0] <= 195 and 205 <= red[-1] <= 212, (red[:1], red[-1:]))

    def test_frame_sheet_labels_survive_a_quote_in_the_cache_path(self):
        cache = Path(self.temp.name) / "O'Brien" / "cache"   # the default cache is in the user's profile
        items = [{"path": self.pattern, "time": 1, "label": "it's 50% : a\\b"}]
        labelled, plain = media.frame_sheet(cache, items), media.frame_sheet(cache, items, labels=False)
        self.assertTrue(labelled["labels_burned"])
        self.assertNotEqual(Path(labelled["path"]).read_bytes(), Path(plain["path"]).read_bytes())
        self.assertEqual([path.name for path in cache.iterdir() if path.name.startswith(".")], [], "no staging file left")

    def test_frame_sheet_can_write_to_an_output_path(self):
        out_dir = Path(self.temp.name) / "saved-sheets"
        out_dir.mkdir(exist_ok=True)
        first_out = out_dir / "board-1.jpg"
        second_out = out_dir / "board-2.jpeg"
        items = [{"path": str(self.pattern), "time": 1}, {"path": str(self.square), "time": 2}]
        saved = self.bridge.call("cutbridge_frame_sheet", {"columns": 2, "items": items, "output": str(first_out)})
        self.assertEqual(saved["path"], str(first_out))
        self.assertTrue(first_out.is_file())
        self.assertEqual(first_out.stat().st_size, saved["bytes"])
        with self.assertRaisesRegex(ToolError, "file exists"):
            self.bridge.call("cutbridge_frame_sheet", {"columns": 2, "items": items, "output": str(first_out)})
        again = self.bridge.call("cutbridge_frame_sheet", {"columns": 2, "items": items, "output": str(second_out)})
        self.assertEqual((again["path"], again["cached"]), (str(second_out), True))
        self.assertEqual(second_out.read_bytes(), first_out.read_bytes())

    def test_detect_finds_cuts_flash_frames_and_silences(self):
        scenes = self.bridge.call("cutbridge_detect", {"path": str(self.cuts), "kind": "scenes"})
        times = [change["time"] for change in scenes["changes"]]
        self.assertEqual(len(times), 3, scenes["changes"])
        for found, expected in zip(times, (2.0, 4.0, 4.067)):
            self.assertAlmostEqual(found, expected, delta=0.04)
        self.assertEqual(len(scenes["short_shots"]), 1)
        self.assertLessEqual(scenes["short_shots"][0]["frames"], 2)
        later = self.bridge.call("cutbridge_detect", {"path": str(self.cuts), "kind": "scenes", "start": 3})
        self.assertAlmostEqual(later["changes"][0]["time"], 4.0, delta=0.04)  # times stay absolute with start
        silences = self.bridge.call("cutbridge_detect", {"path": str(self.pauses), "kind": "silence"})["silences"]
        self.assertEqual(len(silences), 1)
        self.assertAlmostEqual(silences[0]["start"], 1.0, delta=0.02)
        self.assertAlmostEqual(silences[0]["end"], 2.5, delta=0.02)

    def test_beat_grid_finds_tempo_phase_and_snaps_times(self):
        grid = self.bridge.call("cutbridge_beat_grid", {"path": str(self.kicks), "snap": [10.0]})
        self.assertAlmostEqual(grid["bpm"], 128, delta=0.05)
        self.assertAlmostEqual(grid["first_beat"], 0.25, delta=0.01)
        self.assertGreater(grid["score"], 5 * grid["baseline"])
        self.assertLess(grid["alternatives"]["double"], grid["score"])  # the hi-hats between beats are weaker
        self.assertEqual(grid["snapped"][0]["beat_index"], 21)
        self.assertAlmostEqual(grid["snapped"][0]["offset"], 10.0 - (grid["first_beat"] + 21 * grid["beat_seconds"]), delta=0.002)
        with self.assertRaisesRegex(ToolError, "at least 10 s"):
            self.bridge.call("cutbridge_beat_grid", {"path": str(self.kicks), "start": 35})

    def test_beat_grid_clips_to_late_audio_and_keeps_file_times(self):
        path = self.kicks.with_name("delayed-grid.mov")
        ffmpeg("-f", "lavfi", "-i", "color=s=64x36:r=10:d=25", "-itsoffset", "2", "-f", "lavfi", "-i",
               "aevalsrc='0.1*sin(2*PI*60*t)*exp(-20*mod(t+0.25,0.5))*gte(t,0.25)*(1+3*between(t,8.25,14.25))':s=48000:d=21.5",
               "-c:v", "mpeg4", "-c:a", "pcm_s16le", str(path))
        args = {"path": str(path), "bpm_min": 110, "bpm_max": 130, "snap": [10.25]}
        plain = self.bridge.call("cutbridge_beat_grid", args)
        grid = self.bridge.call("cutbridge_beat_grid", {**args, "start": 1, "energy": True})
        for result in (plain, grid):
            self.assertEqual((result["start"], result["end"]), (2, 23.5))
            self.assertAlmostEqual(result["first_beat"], 2.25, delta=0.01)
            self.assertEqual(result["snapped"][0]["beat_index"], 16)
            self.assertLess(result["beats"][-1], 23.5)
        self.assertAlmostEqual(grid["bars"][0]["start"], 2.25, delta=0.01)
        self.assertEqual(len(grid["shifts"]), 2)
        for shift, expected in zip(grid["shifts"], (10.25, 16.25)):
            self.assertAlmostEqual(shift["start"], expected, delta=0.01)
        inside = self.bridge.call("cutbridge_beat_grid", {**args, "start": 4, "end": 18, "energy": True})
        self.assertAlmostEqual(inside["bars"][0]["start"], 4.25, delta=0.01)
        self.assertEqual(inside["end"], 18)
        for span in ({"end": 11}, {"start": 14}):
            with self.assertRaisesRegex(ToolError, "at least 10 s"):
                self.bridge.call("cutbridge_beat_grid", {**args, **span})

    def test_short_audio_in_a_long_video_returns_a_tool_error(self):
        path = self.kicks.with_name("short-audio.mov")
        ffmpeg("-f", "lavfi", "-i", "color=s=64x36:r=10:d=12", "-f", "lavfi", "-i", "sine=d=0.55:r=48000",
               "-c:v", "mpeg4", "-c:a", "pcm_s16le", str(path))
        with self.assertRaisesRegex(ToolError, "at least 10 s"):
            self.bridge.call("cutbridge_beat_grid", {"path": str(path)})

    def test_profile_keeps_other_tracks_when_audio_decodes_short(self):
        path = self.kicks.with_name("short-unknown.mkv")
        ffmpeg("-f", "lavfi", "-i", "color=s=64x36:r=10:d=12", "-f", "lavfi", "-i", "sine=d=0.55:r=48000",
               "-c:v", "mpeg4", "-c:a", "pcm_s16le", str(path))
        meta = media.info(path, self.bridge.media_cache())
        next(s for s in meta["streams"] if s["type"] == "audio")["duration"] = None
        with patch.object(media, "info", return_value=meta):
            profile = self.bridge.call("cutbridge_profile", {"path": str(path)})
        self.assertIn("at least 10 s", profile["measures"]["cut_to_beat"]["absent"])
        self.assertNotIn("cut_to_beat", profile["tracks"])
        self.assertEqual(profile["tracks"]["shot_durations"], [120])

    def test_beat_grid_energy_follows_four_beat_bars_in_file_time(self):
        track = self.kicks.with_name("sections.wav")
        # 120 BPM from 0.25 s. Four times the amplitude for three bars, then back down.
        ffmpeg("-f", "lavfi", "-i", "aevalsrc='(0.1*sin(2*PI*60*t)+0.12*sin(2*PI*1000*t))"
               "*exp(-20*mod(t+0.25,0.5))*gte(t,0.25)*(1+3*between(t,8.25,14.25))':s=48000:d=21.5", str(track))
        grid = self.bridge.call("cutbridge_beat_grid", {"path": str(track), "start": 2.0, "bpm_min": 110,
                                                        "bpm_max": 130, "energy": True})
        bars, shifts = grid["bars"], grid["shifts"]
        self.assertEqual(len(bars), 9)  # omit the partial last bar
        for i, bar in enumerate(bars):
            self.assertAlmostEqual(bar["start"], 2.25 + 2 * i, delta=0.01)
            self.assertGreater(bar["full_db"], bar["low_db"] + 2)
        for band in ("full_db", "low_db"):
            self.assertAlmostEqual(bars[4][band] - bars[1][band], 12, delta=0.5)
            self.assertAlmostEqual(bars[7][band], bars[1][band], delta=0.5)
        self.assertEqual(len(shifts), 2)
        for shift, i, sign in zip(shifts, (3, 6), (1, -1)):
            self.assertEqual(shift["start"], bars[i]["start"])
            for band in ("full", "low"):
                delta = shift[f"{band}_delta_db"]
                # The two displayed levels and the measured delta are rounded independently.
                self.assertAlmostEqual(delta, bars[i][f"{band}_db"] - bars[i - 1][f"{band}_db"], delta=0.100001)
                self.assertGreater(sign * delta, 9)  # a few ms of the louder kick can fall in the preceding bar

    def test_beat_grid_energy_uses_one_decode_and_preserves_default_cache(self):
        args = {"path": str(self.kicks), "start": 2.0, "end": 20.0}
        plain = self.bridge.call("cutbridge_beat_grid", args)
        self.assertNotIn("bars", plain)
        self.assertNotIn("shifts", plain)
        key = media._key(self.kicks, "beat_grid", start=2.0, end=20.0, bpm_min=70.0, bpm_max=200.0)
        self.assertTrue((self.bridge.media_cache() / f"{key}.json").is_file())
        with patch.object(media, "_run", wraps=media._run) as run:
            grid = self.bridge.call("cutbridge_beat_grid", {**args, "energy": True})
            again = self.bridge.call("cutbridge_beat_grid", {**args, "energy": True, "snap": [10.0]})
            default = self.bridge.call("cutbridge_beat_grid", {**args, "energy": False})
        self.assertEqual(run.call_count, 1)  # metadata warm, one decode for both bands and no work on hits
        self.assertEqual(default, {**plain, "cached": True})
        self.assertEqual(again.pop("snapped")[0]["time"], 10.0)
        self.assertEqual(again, {**grid, "cached": True})
        self.assertEqual(grid.pop("shifts"), [])
        self.assertTrue(grid.pop("bars"))
        self.assertEqual(grid, plain)

    def test_compare_finds_the_matching_frame_and_flags_static_shots(self):
        moving = self.bridge.call("cutbridge_compare", {"path": str(self.pattern), "time": 1.4, "reference": str(self.pattern),
                                                         "reference_time": 1.5, "search": 0.3})
        self.assertAlmostEqual(moving["best_time"], 1.5, delta=0.001)
        self.assertAlmostEqual(moving["reference_observed_time"], 1.5, delta=0.001)
        self.assertAlmostEqual(moving["offset"], 0.1, delta=0.001)
        self.assertFalse(moving["weak"])
        static = self.bridge.call("cutbridge_compare", {"path": str(self.gray), "time": 1, "reference": str(self.gray), "reference_time": 0.5})
        self.assertTrue(static["weak"])  # every frame matches equally

    def test_compare_selects_nearest_reference_frame_and_reports_observed_time(self):
        base = Path(self.temp.name)
        clip = base / "fps60_15f.mp4"  # 15 frames at 60 fps: frame 1 is 0.016667 s (round3: 0.017), frame 2 is 0.033333 s (0.033)
        ffmpeg("-f", "lavfi", "-i", "testsrc2=s=320x180:r=60:d=1", "-vf", "trim=end_frame=15,setpts=N/(60*TB)",
               "-c:v", "mpeg4", "-q:v", "2", str(clip))
        for requested, expected in ((0.017, 0.017), (0.0167, 0.017), (0.033, 0.033), (0.245, 0.233)):
            with self.subTest(reference_time=requested):
                result = self.bridge.call("cutbridge_compare", {"path": str(clip), "time": 0.0, "reference": str(clip),
                                                                 "reference_time": requested, "search": 0.5})
                self.assertAlmostEqual(result["best_time"], expected, delta=0.001)
                self.assertAlmostEqual(result["reference_observed_time"], expected, delta=0.001)

    def test_compare_reads_the_reference_at_59_94_fps(self):
        # At 60000/1001 fps FFmpeg's constant-rate output repeats a picture; the reference window must not receive it.
        clip = Path(self.temp.name) / "ntsc.mkv"   # Matroska rounds timestamps to the millisecond, hence irregular
        ffmpeg("-f", "lavfi", "-i", "testsrc2=s=320x180:r=60000/1001:d=1", "-f", "lavfi", "-i", "sine=f=440:d=1",
               "-c:v", "mpeg4", "-q:v", "3", "-c:a", "aac", str(clip))
        for index in range(3, 13):
            at = index * 1001 / 60000
            with self.subTest(frame=index):
                result = self.bridge.call("cutbridge_compare", {"path": str(clip), "time": round(at, 3), "reference": str(clip),
                                                                 "reference_time": round(at + 0.0004, 4), "search": 0.1})
                self.assertAlmostEqual(result["reference_observed_time"], at, delta=0.001)
                self.assertAlmostEqual(result["best_time"], at, delta=0.001)

    def test_compare_handles_negative_ssim_without_shifting_labels(self):
        base = Path(self.temp.name)
        ref = base / "checker.png"
        vid = base / "checker_seq.mp4"
        ffmpeg("-f", "lavfi", "-i", "nullsrc=s=320x180:r=30:d=1,geq=lum='255*mod(floor(X/20)+floor(Y/20),2)':cb=128:cr=128",
               "-frames:v", "1", str(ref))
        # Frame 0 (0.000): inverted checker (negative SSIM vs ref), Frame 1 (0.033): gray, Frame 2 (0.067): exact checker, Frame 3 (0.100): gray.
        ffmpeg("-f", "lavfi", "-i", "nullsrc=s=320x180:r=30:d=1,geq=lum='255*(1-mod(floor(X/20)+floor(Y/20),2))':cb=128:cr=128",
               "-f", "lavfi", "-i", "color=c=gray:s=320x180:r=30:d=1",
               "-f", "lavfi", "-i", "nullsrc=s=320x180:r=30:d=1,geq=lum='255*mod(floor(X/20)+floor(Y/20),2)':cb=128:cr=128",
               "-f", "lavfi", "-i", "color=c=gray:s=320x180:r=30:d=1",
               "-filter_complex", "[0]trim=end_frame=1,setpts=PTS-STARTPTS[f0];[1]trim=end_frame=1,setpts=PTS-STARTPTS[f1];"
                                  "[2]trim=end_frame=1,setpts=PTS-STARTPTS[f2];[3]trim=end_frame=1,setpts=PTS-STARTPTS[f3];"
                                  "[f0][f1][f2][f3]concat=n=4:v=1,setpts=N/(30*TB)[v]",
               "-map", "[v]", "-r", "30", "-c:v", "mpeg4", "-q:v", "2", str(vid))
        result = self.bridge.call("cutbridge_compare", {"path": str(vid), "time": 0.067, "reference": str(ref),
                                                        "reference_time": 0.0, "search": 0.5})
        self.assertAlmostEqual(result["best_time"], 0.067, delta=0.001)
        self.assertEqual(len(result["frames"]), 4, result["frames"])
        self.assertLess(result["frames"][0]["ssim"], 0)
        self.assertEqual(result["reference_observed_time"], 0.0)


class CompareAlignmentTests(unittest.TestCase):
    def test_compare_refuses_showinfo_ssim_count_or_index_mismatch(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            clip, still = base / "clip.mp4", base / "still.png"
            clip.write_bytes(b"x")
            still.write_bytes(b"x")
            clip_meta = {"duration": 1.0, "streams": [{"type": "video", "fps": 30.0}]}
            still_meta = {"duration": None, "streams": [{"type": "video", "codec": "png"}]}
            fake_info = lambda path, cache: still_meta if Path(path) == still else clip_meta
            stderr = (b"[Parsed_showinfo_2 @ 0000] n:   0 pts:    0 pts_time:0\n"
                      b"[Parsed_showinfo_2 @ 0000] n:   1 pts:  100 pts_time:0.033333\n"
                      b"[Parsed_showinfo_2 @ 0000] n:   2 pts:  200 pts_time:0.066667\n")
            cases = (
                ("fewer ssim scores than showinfo frames", b"n:1 Y:0.500000 All:0.500000 (3.0)\nn:2 Y:0.990000 All:0.990000 (20.0)\n"),
                ("skipped ssim frame index", b"n:1 Y:0.500000 All:0.500000 (3.0)\nn:3 Y:0.990000 All:0.990000 (20.0)\nn:4 Y:0.400000 All:0.400000 (2.0)\n"),
                ("unparsed ssim line", b"n:1 Y:0.500000 All:0.500000 (3.0)\nn:2 Y:nan All:nan (nan)\nn:3 Y:0.990000 All:0.990000 (20.0)\n"),
            )
            for label, stdout in cases:
                with self.subTest(case=label), patch.object(media, "info", side_effect=fake_info), \
                        patch.object(media, "_tool", return_value="ffmpeg"), \
                        patch.object(media, "_run", return_value=subprocess.CompletedProcess([], 0, stdout, stderr)):
                    with self.assertRaisesRegex(ToolError, "mismatch"):
                        media.compare(clip, base / "cache", time=0.05, reference=still, reference_time=0.0, search=0.1)


def white_box(image, left=0, top=0, width=None, height=None):
    """(width, height) of the near-white pixels' bounding box in a region of an image, decoded by ffmpeg."""
    size = subprocess.run([shutil.which("ffprobe"), "-v", "error", "-show_entries", "stream=width,height", "-of", "csv=p=0", str(image)],
                          capture_output=True, text=True, check=True).stdout.strip().split(",")
    full_width, full_height = int(size[0]), int(size[1])
    data = subprocess.run([FFMPEG, "-v", "error", "-i", str(image), "-frames:v", "1", "-pix_fmt", "gray", "-f", "rawvideo", "-"],
                          capture_output=True, check=True).stdout
    found = [(x, y) for y in range(top, top + (height or full_height)) for x in range(left, left + (width or full_width))
             if data[y * full_width + x] > 200]
    xs, ys = [x for x, _ in found], [y for _, y in found]
    return max(xs) - min(xs) + 1, max(ys) - min(ys) + 1


def white_source(path, size, sar=None):
    ffmpeg("-f", "lavfi", "-i", f"color=c=white:s={size}:r=30:d=1", *(["-vf", f"setsar={sar}"] if sar else []), "-c:v", "mpeg4", "-q:v", "2", str(path))
    return path


@unittest.skipUnless(HAVE_MEDIA_TOOLS, SKIP_REASON)
class DisplayAspectTests(unittest.TestCase):
    """Pictures keep their display shape. A source with non-square pixels (160x90 stored, shown 32:9) was stretched to 16:9."""
    # name: (stored size, sample aspect ratio, picture in a 320x180 cell, picture 320 wide)
    SOURCES = {"wide": ("160x90", None, (320, 180), (320, 180)), "portrait": ("90x160", None, (101, 180), (320, 568)),
               "four_three": ("120x90", None, (240, 180), (320, 240)), "anamorphic": ("160x90", "2/1", (320, 90), (320, 90))}

    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        base = Path(cls.temp.name)
        cls.paths = {name: white_source(base / f"{name}.mp4", size, sar) for name, (size, sar, _, _) in cls.SOURCES.items()}
        cls.bridge = Bridge(base / "bridge")

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def test_info_reports_the_pixel_and_display_shapes(self):
        anamorphic = media.info(self.paths["anamorphic"], self.bridge.media_cache())["streams"][0]
        self.assertEqual((anamorphic["sar"], anamorphic["dar"]), ("2:1", "32:9"))

    def test_a_frame_sheet_cell_shows_the_display_shape(self):
        for name, path in self.paths.items():
            sheet = self.bridge.call("cutbridge_frame_sheet", {"labels": False, "items": [{"path": str(path), "time": 0.5}]})
            self.assertEqual((sheet["width"], sheet["height"]), (320, 180), name)
            shown = white_box(sheet["path"])
            expected = self.SOURCES[name][2]
            self.assertTrue(abs(shown[0] - expected[0]) <= 2 and abs(shown[1] - expected[1]) <= 2, (name, shown, expected))

    def test_frames_and_contact_sheets_have_the_display_shape_and_even_sizes(self):
        for name, path in self.paths.items():
            expected = self.SOURCES[name][3]
            frame = self.bridge.call("cutbridge_extract_frame", {"path": str(path), "time": 0.5, "width": 320})
            sheet = self.bridge.call("cutbridge_contact_sheet", {"path": str(path), "count": 1, "columns": 1, "tile_width": 320, "labels": False})
            self.assertEqual(((frame["width"], frame["height"]), (sheet["width"], sheet["height"])), (expected, expected), name)
            self.assertEqual(frame["height"] % 2, 0, name)


@unittest.skipUnless(HAVE_MEDIA_TOOLS, SKIP_REASON)
class QualityToolTests(unittest.TestCase):
    """frame_stats, loudness and master_audio on generated clips whose levels are known."""

    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        base = Path(cls.temp.name)
        # Luma steps by 25 every second (0 = black, 225 = white after the TV-to-full-range conversion).
        cls.steps = base / "steps.mp4"
        ffmpeg("-f", "lavfi", "-i", "nullsrc=s=320x180:r=30:d=10,geq=lum='25*floor(T)':cb=128:cr=128,format=yuv420p",
               "-f", "lavfi", "-i", "sine=f=440:r=48000:d=10", "-af", "volume='if(lt(t,3),0.5,0)':eval=frame",
               "-c:v", "mpeg4", "-q:v", "2", "-g", "30", "-c:a", "aac", "-shortest", str(cls.steps))
        cls.pattern = base / "pattern.mp4"
        ffmpeg("-f", "lavfi", "-i", "testsrc2=s=320x180:r=30:d=2", "-c:v", "mpeg4", "-q:v", "2", str(cls.pattern))
        # A 1 kHz tone at half scale in one channel reads -9.03 LUFS (BS.1770) with a -6.02 dBFS peak.
        cls.tone = base / "tone.wav"  # lossless: AAC would add about 0.8 dB to the true peak
        ffmpeg("-f", "lavfi", "-i", "aevalsrc=0.5*sin(2*PI*1000*t):s=48000:d=4", "-c:a", "pcm_s16le", str(cls.tone))
        # Quiet sound with 10 ms bursts near full scale: reaching -14 LUFS forces the limiter to work.
        cls.quiet = base / "quiet.mp4"
        ffmpeg("-f", "lavfi", "-i", "color=c=gray:s=160x90:r=30:d=6", "-f", "lavfi",
               "-i", "aevalsrc='0.03*sin(2*PI*440*t)+if(lt(mod(t,1),0.01),0.9*sin(2*PI*3000*t),0)':s=48000:d=6",
               "-c:v", "mpeg4", "-q:v", "4", "-c:a", "aac", "-b:a", "192k", "-shortest", str(cls.quiet))
        cls.bridge = Bridge(base / "bridge")
        cls.base = base

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def test_check_render_compares_loudness_cuts_and_frames_with_expectations(self):
        cut = self.base / "cut.mp4"  # one hard cut at 2 s, from the test pattern to flat red (full-range luma 54)
        ffmpeg("-f", "lavfi", "-i", "testsrc2=s=320x180:r=30:d=2", "-f", "lavfi", "-i", "color=c=red:s=320x180:r=30:d=2",
               "-filter_complex", "[0][1]concat=n=2:v=1[v]", "-map", "[v]", "-c:v", "mpeg4", "-q:v", "2", str(cut))
        passed = self.bridge.call("cutbridge_check_render", {"path": str(cut), "expect": {"cuts": [2.0], "frames": [{"time": 3, "min_luma": 40, "max_luma": 70}]}})
        self.assertTrue(passed["ok"], passed["problems"])
        self.assertAlmostEqual(passed["cuts"][0]["found"]["time"], 2.0, delta=0.04)
        failed = self.bridge.call("cutbridge_check_render", {"path": str(cut), "expect": {"cuts": [1.0], "frames": [{"time": 3, "max_luma": 30}],
                                                                                         "lufs_min": -20}})
        self.assertFalse(failed["ok"])
        self.assertIsNone(failed["cuts"][0]["found"])
        self.assertEqual(len(failed["problems"]), 3, failed["problems"])  # missing cut, too bright, no audio to meet lufs_min
        loud = self.bridge.call("cutbridge_check_render", {"path": str(self.tone), "expect": {"lufs_min": -10, "lufs_max": -8, "true_peak_max": -7}})
        self.assertEqual(loud["problems"], [f"true peak is {loud['true_peak_dbfs']} dBFS, above -7"])  # -9.03 LUFS, peak about -6

    def test_preview_comparison_rates_each_preset_against_the_reference(self):
        cache = self.bridge.media_cache()
        cache.mkdir(parents=True, exist_ok=True)
        def still(name, source):
            ffmpeg("-f", "lavfi", "-i", source, "-frames:v", "1", str(cache / name))
            return {"time": 1, "path": str(cache / name), "exists": True}
        reference = [still("preview-0123456789ab-00.png", "testsrc2=s=320x180:r=1")]
        same = still("preview-0123456789ab-01.png", "testsrc2=s=320x180:r=1")
        bright = still("preview-0123456789ab-02.png", "testsrc2=s=320x180:r=1,eq=brightness=0.3")
        job = "a" * 32
        (self.bridge.home / "responses").mkdir(parents=True, exist_ok=True)
        write_json(self.bridge.home / "responses" / f"{job}.json", {"id": job, "state": "completed", "result": {
            "plugin": "Brightness and Contrast", "reference": reference,
            "variants": [{"preset": "Default", "shots": [same]}, {"preset": "Bright", "shots": [bright]}]}})
        rows = self.bridge.job_status(job)["result"]["comparison"]["rows"]
        self.assertTrue(rows[0]["identical"])
        self.assertFalse(rows[1]["identical"])
        self.assertGreater(rows[1]["strength"], 0.05)
        self.assertGreater(rows[1]["luma_mean_change"], 30)
        outside = dict(bright, path=str(self.base / "preview-0123456789ab-03.png"))
        write_json(self.bridge.home / "responses" / f"{job}.json", {"id": job, "state": "completed", "result": {
            "plugin": "x", "reference": reference, "variants": [{"preset": None, "shots": [outside]}]}})
        self.assertIn("Unexpected preview path", self.bridge.job_status(job)["result"]["comparison_error"])

    def test_frame_stats_measures_known_levels(self):
        stats = self.bridge.call("cutbridge_frame_stats", {"path": str(self.steps), "times": [0.5, 4.5, 9.5]})
        black, middle, white = stats["frames"]
        self.assertGreater(black["black_percent"], 99)
        self.assertAlmostEqual(middle["luma_mean"], 98, delta=6)  # Y 100 in TV range is about 98 in full-range RGB
        self.assertLess(middle["luma_spread"], 4)
        self.assertGreater(white["white_percent"], 90)
        for frame in stats["frames"]:
            self.assertLess(frame["saturation_percent"], 3)
            self.assertLess(frame["sharpness"], 2)
            self.assertAlmostEqual(frame["observed_time"], frame["requested_time"], delta=0.04)

    def test_frame_stats_sees_detail_colour_and_crop(self):
        flat = self.bridge.call("cutbridge_frame_stats", {"path": str(self.steps), "times": [4.5]})["frames"][0]
        busy = self.bridge.call("cutbridge_frame_stats", {"path": str(self.pattern), "times": [1.0]})["frames"][0]
        self.assertGreater(busy["sharpness"], 5 * max(1.0, flat["sharpness"]))
        self.assertGreater(busy["saturation_percent"], 20)
        whole = self.bridge.call("cutbridge_frame_stats", {"path": str(self.pattern), "times": [1.0],
                                                           "crop": {"x": 0, "y": 0, "width": 1, "height": 1}})["frames"][0]
        corner = self.bridge.call("cutbridge_frame_stats", {"path": str(self.pattern), "times": [1.0],
                                                            "crop": {"x": 0.5, "y": 0.5, "width": 0.5, "height": 0.5}})["frames"][0]
        self.assertAlmostEqual(whole["luma_mean"], busy["luma_mean"], delta=0.5)
        self.assertNotAlmostEqual(corner["luma_mean"], busy["luma_mean"], delta=1)

    def test_frame_stats_refusals(self):
        with self.assertRaisesRegex(ToolError, "before the end"):
            self.bridge.call("cutbridge_frame_stats", {"path": str(self.steps), "times": [12.0]})
        with self.assertRaisesRegex(ToolError, "inside the frame"):
            validate_tool("cutbridge_frame_stats", {"path": str(self.steps), "times": [1.0],
                                                    "crop": {"x": 0.6, "y": 0, "width": 0.5, "height": 1}})
        with self.assertRaises(ToolError):
            validate_tool("cutbridge_frame_stats", {"path": str(self.steps), "times": [1.0] * 65})

    def test_loudness_of_a_known_tone(self):
        result = self.bridge.call("cutbridge_loudness", {"path": str(self.tone)})["ranges"][0]
        self.assertAlmostEqual(result["integrated_lufs"], -9.0, delta=0.6)
        self.assertAlmostEqual(result["true_peak_dbfs"], -6.0, delta=0.6)

    def test_loudness_per_range_reports_silence_as_null(self):
        sound, silence = self.bridge.call("cutbridge_loudness", {"path": str(self.steps),
                                                                 "ranges": [{"start": 0, "end": 3}, {"start": 4, "end": 9}]})["ranges"]
        self.assertIsNotNone(sound["integrated_lufs"])
        self.assertIsNone(silence["integrated_lufs"])

    def test_master_audio_meets_target_and_ceiling_and_copies_video(self):
        before = self.quiet.stat()
        output = self.base / "quiet-master.mp4"
        result = self.bridge.call("cutbridge_master_audio", {"path": str(self.quiet), "output": str(output)})
        self.assertTrue(result["ok"], result)
        self.assertAlmostEqual(result["result"]["integrated_lufs"], -14, delta=0.5)
        self.assertLessEqual(result["result"]["true_peak_dbfs"], -1)
        self.assertEqual((self.quiet.stat().st_size, self.quiet.stat().st_mtime_ns), (before.st_size, before.st_mtime_ns))
        meta = self.bridge.call("cutbridge_media_info", {"path": str(output)})
        self.assertEqual(next(s["codec"] for s in meta["streams"] if s["type"] == "video"), "mpeg4")
        self.assertEqual([p.name for p in self.base.glob("*cutbridge-master*")], [])  # no staging file left
        with self.assertRaisesRegex(ToolError, "file exists"):
            self.bridge.call("cutbridge_master_audio", {"path": str(self.quiet), "output": str(output)})

    def test_master_audio_refusals(self):
        with self.assertRaisesRegex(ToolError, "must differ"):
            validate_tool("cutbridge_master_audio", {"path": str(self.quiet), "output": str(self.quiet), "overwrite": True})
        with self.assertRaisesRegex(ToolError, "AAC"):
            validate_tool("cutbridge_master_audio", {"path": str(self.quiet), "output": str(self.base / "out.wav")})


if __name__ == "__main__":
    unittest.main()


def _drum_wav(path, seconds, kicks=True, snares=True, hats=True, seed=7):
    """A WAV of kick (60-140 Hz sweep, soft attack), snare (noise) and hat (5.6-6.8 kHz tones) at the times returned: the ground truth."""
    rate, rnd = 44100, random.Random(seed)
    times = {"kick": [0.5 + k * 0.5 for k in range(int(seconds / 0.5) - 1)] if kicks else [],
             "snare": [0.25 + k for k in range(int(seconds) - 1)] if snares else [],
             "hat": [0.125 + k * 0.25 for k in range(int(seconds * 4) - 1)] if hats else []}
    out = [0.0] * int(seconds * rate)

    def add(at, length, value):
        for i in range(int(length * rate)):
            if int(at * rate) + i < len(out):
                out[int(at * rate) + i] += value(i)
    for t in times["kick"]:
        add(t, 0.25, lambda i: 0.9 * min(1.0, i / (0.003 * rate)) * math.sin(2 * math.pi * (60 + 80 * math.exp(-i / 800)) * i / rate) * math.exp(-i / (0.08 * rate)))
    for t in times["snare"]:
        add(t, 0.2, lambda i: 0.5 * (rnd.random() * 2 - 1) * math.exp(-i / (0.05 * rate)))
    for t in times["hat"]:
        add(t, 0.04, lambda i: 0.05 * sum(math.sin(2 * math.pi * f * i / rate + p) for f, p in ((5600, 0.0), (6000, 1.1), (6400, 2.3), (6800, 0.7)))
            * math.exp(-i / (0.012 * rate)))
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(b"".join(struct.pack("<h", max(-32767, min(32767, int(v * 20000)))) for v in out))
    return times


def _precision_recall(hits, truth, tolerance=0.03):
    precision = sum(1 for h in hits if any(abs(h - t) <= tolerance for t in truth)) / len(hits) if hits else None
    recall = sum(1 for t in truth if any(abs(h - t) <= tolerance for h in hits)) / len(truth) if truth else None
    return precision, recall


@unittest.skipUnless(HAVE_MEDIA_TOOLS, SKIP_REASON)
class FrameTimeTests(unittest.TestCase):
    """A nominal average rate does not prove constant frame times: the intervals decide (pure rule and a generated file)."""

    def test_the_rule_reads_intervals(self):
        self.assertFalse(media.frame_times_vary([i / 25 for i in range(50)]))
        self.assertTrue(media.frame_times_vary([(i + 0.3 * (i % 2)) / 25 for i in range(50)]))   # intervals alternate 52 and 28 ms
        late = [i / 25 for i in range(50)]
        late[30] += 0.02                                                                          # one late frame is not a variable rate
        self.assertFalse(media.frame_times_vary(late))
        self.assertIsNone(media.frame_times_vary([0.0, 0.04, 0.08]))

    def test_analysis_clock_flags_irregular_frames_with_a_nominal_average(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            # Raw frames keep their own times in Matroska; an MPEG-4 bitstream would count frames and hide the jitter.
            steady, irregular = root / "steady.mkv", root / "irregular.mkv"
            ffmpeg("-f", "lavfi", "-i", "color=c=gray:s=64x36:r=25:d=2", "-c:v", "rawvideo", "-fps_mode", "passthrough", str(steady))
            # 20 frames a second, then 30: 50 frames in 2 s (a nominal 25 average) with intervals of 50 and 33 ms
            ffmpeg("-f", "lavfi", "-i", "color=c=gray:s=64x36:r=20:d=1", "-f", "lavfi", "-i", "color=c=gray:s=64x36:r=30:d=1", "-filter_complex",
                   "[0:v]settb=1/1000[a];[1:v]settb=1/1000[b];[a][b]concat=n=2:v=1:a=0", "-c:v", "rawvideo", "-fps_mode", "passthrough", str(irregular))
            self.assertFalse(analysis.clock(steady, root / "cache")["video"]["variable"])
            flagged = analysis.clock(irregular, root / "cache")
            self.assertTrue(flagged["video"]["variable"])
            self.assertTrue(any("frame times vary" in note for note in flagged["notes"]))


@unittest.skipUnless(HAVE_MEDIA_TOOLS, SKIP_REASON)
class TransientBandTests(unittest.TestCase):
    """Band separation of transients: a kick's skirt and a hat's leak must not read as mid hits (measured on generated drum patterns)."""

    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temp.name)
        cls.truth = _drum_wav(cls.root / "mix.wav", 12.0)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def test_each_band_matches_its_own_attacks(self):
        result = media.transients(self.root / "mix.wav", self.root / "cache")
        hits = {band: [h["time"] for h in result["hits"][band]] for band in ("low", "mid", "high")}
        low = _precision_recall(hits["low"], self.truth["kick"])
        mid = _precision_recall(hits["mid"], self.truth["snare"])
        high = _precision_recall(hits["high"], self.truth["snare"] + self.truth["hat"])
        self.assertGreaterEqual(min(low), 0.95)
        self.assertGreaterEqual(mid[0], 0.95)
        self.assertGreaterEqual(mid[1], 0.95)
        self.assertGreaterEqual(high[0], 0.95)   # measured 1.0 on this pattern
        self.assertGreaterEqual(high[1], 0.7)    # hats under the 10 % threshold are not kept (measured 0.81)

    def test_a_hat_or_a_kick_alone_makes_no_mid_hit(self):
        for name, flags in (("hat", dict(kicks=False, snares=False)), ("kick", dict(snares=False, hats=False))):
            with self.subTest(name=name):
                path = self.root / f"{name}.wav"
                _drum_wav(path, 6.0, **flags)
                self.assertEqual(media.transients(path, self.root / "cache")["hit_count"]["mid"], 0)


@unittest.skipUnless(HAVE_MEDIA_TOOLS, SKIP_REASON)
class TransientAndGridTests(unittest.TestCase):
    """Transient hits and levels (detect kind transients) and the grid of frame_stats, on short synthetic sources."""
    KICKS = "0.8*sin(2*PI*60*t)*exp(-40*mod(t-0.5,0.5))*gte(t,0.5)"   # a kick every 0.5 s from 0.5 s

    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        root = Path(cls.temp.name)
        cls.kicks = root / "kicks.mkv"
        ffmpeg("-f", "lavfi", "-i", "color=c=black:s=64x36:r=25:d=4", "-f", "lavfi", "-i", f"aevalsrc='{cls.KICKS}':s=44100:d=4",
               "-c:v", "mpeg4", "-c:a", "pcm_s16le", str(cls.kicks))
        cls.tone = root / "tone.mkv"
        ffmpeg("-f", "lavfi", "-i", "color=c=black:s=64x36:r=25:d=4", "-f", "lavfi", "-i", "aevalsrc='0.3*sin(2*PI*1000*t)':s=44100:d=4",
               "-c:v", "mpeg4", "-c:a", "pcm_s16le", str(cls.tone))
        cls.noise = root / "noise.mkv"
        ffmpeg("-f", "lavfi", "-i", "color=c=black:s=64x36:r=25:d=4", "-f", "lavfi", "-i", "aevalsrc='0.1*(random(0)*2-1)':s=44100:d=4",
               "-c:v", "mpeg4", "-c:a", "pcm_s16le", str(cls.noise))
        texture = "geq=lum='if(lt(X,640),128+60*sin(X*0.9)*cos(Y*0.7),128)':cb=128:cr=128"
        moving = "geq=lum='if(gt(X,1280),if(lt(mod(X+40*N,160),80),230,30),128)':cb=128:cr=128"
        cls.left, cls.right = root / "left.mp4", root / "right.mp4"
        ffmpeg("-f", "lavfi", "-i", f"color=c=0x808080:s=1920x1080:r=25:d=2,{texture}", "-c:v", "mpeg4", "-q:v", "3", str(cls.left))
        ffmpeg("-f", "lavfi", "-i", f"color=c=0x808080:s=1920x1080:r=25:d=2,{moving}", "-c:v", "mpeg4", "-q:v", "3", str(cls.right))
        portrait = root / "portrait.mp4"
        ffmpeg("-f", "lavfi", "-i", f"color=c=0x808080:s=1080x1920:r=25:d=2,{texture}", "-c:v", "mpeg4", "-q:v", "3", str(portrait))
        cls.rotated = root / "rotated.mp4"
        ffmpeg("-display_rotation:v:0", "90", "-i", str(portrait), "-c", "copy", str(cls.rotated))   # displayed as a landscape picture
        cls.portrait = portrait
        cls.root = root

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def setUp(self):
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        self.cache = Path(tempfile.mkdtemp(dir=self.root)) / "cache"
        self.cache.mkdir()
        os.environ["CUTBRIDGE_CACHE_DIR"] = str(self.cache)

    def test_kicks_are_hits_at_their_times_and_tone_and_noise_give_none(self):
        found = media.detect(self.kicks, self.cache, "transients")
        known = [0.5 + 0.5 * k for k in range(7)]
        hits = [item["time"] for item in found["hits"]["low"]]
        errors = [min(hits, key=lambda t: abs(t - k)) - k for k in known]
        self.assertEqual(len(hits), len(known), hits)
        strongest = found["strongest_db"]   # 100 percent of a band that only holds a leak is told by its level
        self.assertGreater(strongest["low"], strongest["high"] + 20)
        self.assertLess(max(abs(error) for error in errors), 0.01)   # 10 ms
        for name in ("tone", "noise"):
            quiet = media.detect(getattr(self, name), self.cache, "transients")
            self.assertEqual(quiet["hit_count"], {"low": 0, "mid": 0, "high": 0}, name)

    def test_a_quiet_hi_hat_is_no_bass_hit_and_strength_tells_a_snare_from_a_leak(self):
        mix = self.root / "mix.wav"
        kick = "0.7*sin(2*PI*55*t)*exp(-14*mod(t,1))"
        snare = "gte(mod(t,1),0.5)*(0.35*(random(0)*2-1)+0.2*sin(2*PI*190*t))*exp(-22*mod(t-0.5,1))"
        hat = "gte(mod(t,1),0.25)*lt(mod(t,1),0.4)*0.06*(random(1)*2-1)*exp(-60*mod(t-0.25,1))"
        ffmpeg("-f", "lavfi", "-i", f"aevalsrc='{kick}+{snare}+{hat}':s=44100:d=6", str(mix))
        hits = media.detect(mix, self.cache, "transients", start=0.2)["hits"]
        phase = lambda band: {round(item["time"] % 1, 1) % 1 for item in hits[band]}
        self.assertEqual(phase("low") - {0.5}, {0.0})                     # kicks, and at most the snare's body: never the hi-hat
        self.assertEqual(hits["low"], sorted(hits["low"], key=lambda item: item["time"]))
        snares = [item["strength"] for item in hits["mid"] if abs(item["time"] % 1 - 0.5) < 0.03]
        others = [item["strength"] for item in hits["mid"] if abs(item["time"] % 1 - 0.5) >= 0.03]
        self.assertEqual(len(snares), 6)
        self.assertGreater(min(snares), 2 * max(others, default=0))

    def test_grid_keeps_the_frame_measures_reads_an_unknown_pixel_shape_and_leaves_no_file(self):
        plain = media.frame_stats(self.left, self.cache, [0.5, 1.0])
        with_grid = media.frame_stats(self.left, self.cache, [0.5, 1.0], grid=[5, 3])
        self.assertEqual(with_grid["frames"], plain["frames"])
        unknown = self.root / "unknown-sar.mp4"
        ffmpeg("-f", "lavfi", "-i", "color=c=gray:s=640x360:r=25:d=1,setsar=0", "-c:v", "mpeg4", str(unknown))
        window = media.frame_stats(unknown, self.cache, [0.2], grid=[4, 3])["densest_9x16_window"]
        self.assertAlmostEqual(window["x"], (1 - window["width"]) / 2, delta=0.02)   # an even picture: the middle, not the left edge
        self.assertEqual([path.name for path in self.cache.iterdir() if path.suffix != ".json"], [])

    def test_transients_refuse_min_duration_and_read_the_levels_of_each_band(self):
        with self.assertRaises(ToolError):
            media.detect(self.kicks, self.cache, "transients", min_duration=1)
        found = media.detect(self.kicks, self.cache, "transients")
        self.assertEqual(set(found["sections"][0]["levels_db"]), {"low", "mid", "high", "full"})

    def test_grid_puts_the_densest_window_on_the_textured_third_and_the_moving_one_on_the_right(self):
        left = media.frame_stats(self.left, self.cache, [0.5, 1.0], grid=[5, 3])["densest_9x16_window"]
        self.assertLess(left["x"], 0.05)
        self.assertAlmostEqual(left["width"], 0.3164, delta=0.001)
        right = media.frame_stats(self.right, self.cache, [0.5, 1.0], grid=[5, 3])
        self.assertAlmostEqual(right["densest_9x16_window"]["x"], 1 - right["densest_9x16_window"]["width"], delta=0.05)
        self.assertIsNotNone(right["grid"]["motion"])
        self.assertGreater(right["grid"]["motion"][0][4], right["grid"]["motion"][0][0])   # the moving third has the motion

    def test_a_rotated_landscape_is_measured_upright_and_a_portrait_has_no_window(self):
        turned = media.frame_stats(self.rotated, self.cache, [0.5, 1.0], grid=[5, 3])
        self.assertAlmostEqual(turned["densest_9x16_window"]["width"], 0.3164, delta=0.001)
        upright = media.frame_stats(self.portrait, self.cache, [0.5, 1.0], grid=[5, 3])
        self.assertNotIn("densest_9x16_window", upright)
