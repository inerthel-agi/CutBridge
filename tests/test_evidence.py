"""Evidence packs (step D2): labelled frames from synthetic FFmpeg sources. No personal media."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from cutbridge import media
from cutbridge.bridge import Bridge
from cutbridge.schemas import ToolError
from cutbridge.server import MCPServer
from test_media import white_box, white_source
from test_profiles import KICKS, cuts_at, make, shifted

FFMPEG = shutil.which("ffmpeg")
HAVE_FFMPEG = bool(FFMPEG and shutil.which("ffprobe"))

os.environ.pop("CUTBRIDGE_CACHE_DIR", None)   # a developer's own cache must not receive test files


def gray(path, chain, width, height, select=None):
    """Mean luma per decoded frame after chain (the label at the bottom left is cropped away by the callers)."""
    graph = (f"select='{select}'," if select else "") + f"{chain},scale={width}:{height},format=gray"
    data = subprocess.run([FFMPEG, "-v", "error", "-i", str(path), "-vf", graph, "-fps_mode", "passthrough", "-f", "rawvideo", "-"],
                          check=True, capture_output=True, timeout=60).stdout
    size = width * height
    return [sum(data[k:k + size]) / size for k in range(0, len(data), size)]


def labels(path, x=0):
    """Only the bright digits on a dark source, so a matching background cannot hide a wrong number."""
    data = subprocess.run([FFMPEG, "-v", "error", "-i", path, "-vf", f"crop=24:16:{x}:ih-16,format=gray",
                           "-f", "rawvideo", "-"], check=True, capture_output=True, timeout=30).stdout
    return [{j for j, value in enumerate(data[i:i + 384]) if value > 140} for i in range(0, len(data), 384)]


def pixels(path):
    """A still decoded to grey: (width, height, bytes)."""
    probe = subprocess.run([shutil.which("ffprobe"), "-v", "error", "-show_entries", "stream=width,height", "-of", "csv=p=0", str(path)],
                           check=True, capture_output=True, timeout=30).stdout.decode().strip().split(",")
    width, height = int(probe[0]), int(probe[1])
    data = subprocess.run([FFMPEG, "-v", "error", "-i", str(path), "-vf", "format=gray", "-f", "rawvideo", "-"],
                          check=True, capture_output=True, timeout=30).stdout
    return width, height, data


def first_loud(path, level=0.4):
    """Seconds from a file's start to the first sample of its first audio stream above `level` of full scale. first_pts=0 writes
    the silence before a sound that starts late, so its delay is measured instead of skipped."""
    data = subprocess.run([FFMPEG, "-v", "error", "-i", str(path), "-map", "0:a:0", "-af", "aresample=8000:first_pts=0", "-ac", "1",
                           "-f", "s16le", "-"], check=True, capture_output=True, timeout=60).stdout
    return next(index for index, value in enumerate(memoryview(data).cast("h")) if abs(value) > level * 32767) / 8000


def delayed_sound(path, delay=0.8, picture=3, sound=2):
    """`picture` s of grey at 30 fps and a `sound` s 440 Hz tone (amplitude 1/8, 48 kHz PCM) starting `delay` s after the picture."""
    subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c=gray:s=160x90:r=30:d={picture}", "-itsoffset", str(delay),
                    "-f", "lavfi", "-i", f"sine=f=440:r=48000:d={sound}", "-map", "0:v", "-map", "1:a", "-c:v", "mpeg4", "-c:a", "pcm_s16le",
                    str(path)], check=True, capture_output=True, timeout=60)
    return path


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg and ffprobe are not on PATH")
class EvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temp.name)
        # Each frame has its own level (16 + 3 * (n mod 70)), with sound.
        cls.ramp = cls.root / "ramp.mov"
        subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "nullsrc=s=320x180:r=30:d=6,geq=lum='16+3*mod(N,70)':cb=128:cr=128,format=yuv420p",
                        "-f", "lavfi", "-i", "sine=f=440:r=44100:d=6", "-c:v", "mpeg4", "-q:v", "1", "-c:a", "pcm_s16le", "-y", str(cls.ramp)],
                       check=True, capture_output=True, timeout=120)
        cls.cuts = make(cls.root / "cuts.mov", "30", cuts_at("30"))
        # A stream that starts at 0.5 s, dark until frame 60: FFmpeg counts a seek from the stream's start.
        cls.late = cls.root / "late.mov"
        subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "nullsrc=s=160x90:r=30:d=6,geq=lum='if(lt(N,60),40,200)':cb=128:cr=128,format=yuv420p",
                        "-c:v", "mpeg4", "-q:v", "2", "-output_ts_offset", "0.5", "-y", str(cls.late)], check=True, capture_output=True, timeout=120)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def setUp(self):
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop("CUTBRIDGE_OUTPUT_ROOT", None)
        self.bridge = Bridge(Path(tempfile.mkdtemp(dir=self.root)) / "bridge")

    def evidence(self, **arguments):
        return self.bridge.call("cutbridge_evidence", arguments)

    def test_frame_k_of_a_clip_is_source_frame_start_plus_k(self):
        clip = self.evidence(kind="clip", path=str(self.ramp), start_frame=100, frames=40, width=320, audio=True)
        self.assertEqual((clip["kind"], clip["frames"], clip["start_frame"], clip["rate"], clip["audio"]), ("video", 40, 100, "30/1", True))
        top = "crop=iw:ih/2:0:0"   # the frame number sits at the bottom left
        shown = gray(clip["path"], top, 32, 9)
        source = gray(self.ramp, top, 32, 9, select="between(n,100,139)")
        self.assertEqual((len(shown), len(source)), (40, 40))
        for k, level in enumerate(shown):
            nearest = min(range(len(source)), key=lambda index: abs(source[index] - level))
            self.assertEqual(nearest, k, f"pack frame {k} looks like source frame {100 + nearest}")
        streams = subprocess.run([shutil.which("ffprobe"), "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0", clip["path"]],
                                 check=True, capture_output=True, timeout=30).stdout.decode().split()
        self.assertEqual(sorted(streams), ["audio", "video"])
        # The burned number: a dark box with bright digits in the bottom-left corner, where the source frame is flat.
        corner = subprocess.run([FFMPEG, "-v", "error", "-i", clip["path"], "-frames:v", "1", "-vf", "crop=48:16:0:ih-16,format=gray",
                                 "-f", "rawvideo", "-"], check=True, capture_output=True, timeout=30).stdout
        self.assertLess(min(corner), 60)
        self.assertGreater(max(corner), 170)
        self.assertTrue(self.evidence(kind="clip", path=str(self.ramp), start_frame=100, frames=40, width=320, audio=True)["cached"])

    def test_one_minute_review_keeps_the_sound_in_place(self):
        source = delayed_sound(self.root / "minute.mov", delay=59.5, picture=61)
        clip = self.evidence(kind="clip", path=str(source), start_frame=30, frames=600, fps=10, width=160, audio=True)
        self.assertEqual((clip["rate"], clip["source_rate"], clip["frames"]), ("10/1", "30/1", 600))
        streams = media.info(Path(clip["path"]), self.bridge.media_cache())["streams"]
        video = next(stream for stream in streams if stream["type"] == "video")
        self.assertEqual((video["frames"], video["fps"]), (600, 10))
        self.assertAlmostEqual(first_loud(clip["path"], 0.05), 58.5, delta=0.02)

    def test_review_samples_and_labels_the_source_frame_at_each_tick(self):
        args = dict(kind="clip", path=str(self.ramp), start_frame=70, frames=6, width=320)
        review = self.evidence(**args, fps=8)
        native = self.evidence(**args)
        key = media._key(self.ramp, "evidence_clip", start=70, frames=6, width=320, audio=False, crop=None, seek=2)
        self.assertEqual(Path(native["path"]).stem, key)
        self.assertNotIn("source_rate", native)
        self.assertEqual(len({native["path"], review["path"], self.evidence(**args, fps=10)["path"]}), 3)
        self.assertTrue(self.evidence(**args, fps=8)["cached"])

        # Match both the flat ramp and the actual digits against a full-rate clip.
        reference = self.evidence(**{**args, "frames": 20})

        digits = labels(reference["path"])
        shown = labels(review["path"])
        levels = gray(review["path"], "crop=iw:ih/2:0:0", 8, 4)
        source = gray(reference["path"], "crop=iw:ih/2:0:0", 8, 4)
        self.assertEqual((len(shown), len(levels)), (6, 6))
        for k, index in enumerate((0, 3, 7, 11, 15, 18)):
            self.assertAlmostEqual(levels[k], source[index], delta=2)
            closest = min(range(20), key=lambda j: len(shown[k] ^ digits[j]))
            self.assertEqual(closest, index)

    def test_slow_motion_keeps_each_picture_and_number_and_changes_only_playback_time(self):
        args = dict(kind="clip", path=str(self.ramp), start_frame=70, frames=12, width=320)
        normal = self.evidence(**args)
        self.assertEqual(self.evidence(**args, speed=1)["path"], normal["path"])
        digits = labels(normal["path"])
        levels = gray(normal["path"], "crop=iw:ih/2:0:0", 8, 4)
        paths = {normal["path"]}
        for speed, rate in ((0.25, "15/2"), (0.5, "15/1")):
            slow = self.evidence(**args, speed=speed)
            paths.add(slow["path"])
            self.assertEqual((slow["rate"], slow["source_rate"], slow["speed"], slow["audio"]), (rate, "30/1", speed, False))
            meta = media.info(Path(slow["path"]), self.bridge.media_cache())
            self.assertEqual([s["type"] for s in meta["streams"]], ["video"])
            self.assertAlmostEqual(meta["duration"], 12 / (30 * speed), delta=0.001)
            shown = labels(slow["path"])
            self.assertEqual(len(shown), 12)
            self.assertEqual([min(range(12), key=lambda j: len(d ^ digits[j])) for d in shown], list(range(12)))
            for k, level in enumerate(gray(slow["path"], "crop=iw:ih/2:0:0", 8, 4)):
                self.assertAlmostEqual(level, levels[k], delta=2)
            self.assertTrue(self.evidence(**args, speed=speed)["cached"])
        self.assertEqual(len(paths), 3)

    def test_beside_repeats_the_slower_picture_and_its_own_number_through_the_last_frame(self):
        right = make(self.root / "slower.mov", "24", [87, 90], seconds=4, audio=False)
        beside = {"path": str(right), "start_frame": 84}
        clip = self.evidence(kind="clip", path=str(self.ramp), start_frame=70, frames=15, width=321, beside=beside, speed=0.25)
        self.assertEqual((clip["width"], clip["height"], clip["rate"]), (640, 180, "15/2"))
        self.assertEqual(clip["beside"], {**beside, "source_rate": "24/1"})
        # Compare actual glyphs with the same frame numbers on a single dark source.
        digits = labels(self.evidence(kind="clip", path=str(self.ramp), start_frame=70, frames=26, width=320)["path"])
        for x, expected in ((0, list(range(70, 85))), (320, [84 + k * 24 // 30 for k in range(15)])):
            shown = labels(clip["path"], x)
            self.assertEqual([70 + min(range(26), key=lambda j: len(d ^ digits[j])) for d in shown], expected)
        levels = gray(clip["path"], "crop=160:40:400:10", 8, 4)
        self.assertEqual([v > 120 for v in levels], [4 <= k < 8 for k in range(15)])

    def test_beside_samples_fractional_rate_and_keeps_only_the_left_sound(self):
        right = make(self.root / "faster.mov", "60000/1001", [16, 22], seconds=2)
        left = delayed_sound(self.root / "left.mov")
        clip = self.evidence(kind="clip", path=str(left), start_frame=15, frames=10, fps=10, width=160, audio=True,
                             beside={"path": str(right), "start_frame": 10})
        # Right indices 10, 15, 21, 27... The right kick at 0.25 s must not replace the left tone.
        self.assertEqual(clip["beside"]["source_rate"], "60000/1001")
        self.assertEqual([v > 120 for v in gray(clip["path"], "crop=80:20:200:10", 4, 2)], [k == 2 for k in range(10)])
        self.assertAlmostEqual(first_loud(clip["path"], 0.05), 0.3, delta=0.02)
        silent = self.evidence(kind="clip", path=str(self.late), start_frame=59, frames=2, width=160, audio=True,
                               beside={"path": str(right), "start_frame": 0})
        self.assertFalse(silent["audio"])
        self.assertEqual([v > 120 for v in gray(silent["path"], "crop=80:20:40:10", 4, 2)], [False, True])

    def test_beside_fits_both_display_shapes_and_crops_both(self):
        left = white_source(self.root / "left-white.mp4", "160x90")
        wide = white_source(self.root / "wide.mp4", "160x90", "2/1")
        args = dict(kind="clip", path=str(left), start_frame=0, frames=2, width=320, beside={"path": str(wide), "start_frame": 0})
        clip = self.evidence(**args)
        self.assertEqual(white_box(clip["path"], 400, 0, 240, 180), (240, 90))
        cropped = self.evidence(**args, crop={"x": 0, "y": 0, "width": 0.5, "height": 1})
        self.assertEqual(white_box(cropped["path"], 0, 0, 320, 150), (160, 150))
        self.assertEqual(white_box(cropped["path"], 400, 0, 240, 180), (240, 180))

    def test_beside_cache_tracks_the_other_file_and_start(self):
        right = make(self.root / "alternate.mov", "30", [10], seconds=1, audio=False)
        args = dict(kind="clip", path=str(self.ramp), start_frame=10, frames=4, width=160, fps=10, audio=True)
        normal = self.evidence(**args)
        self.assertEqual(Path(normal["path"]).stem, media._key(self.ramp, "evidence_clip", start=10, frames=4, width=160,
                                                               fps=10, audio=True, crop=None, seek=2, sync=2))
        beside = {"path": str(right), "start_frame": 0}
        first = self.evidence(**args, beside=beside)
        self.assertTrue(self.evidence(**args, beside=beside)["cached"])
        moved = self.evidence(**args, beside={**beside, "start_frame": 1})
        other = self.evidence(**args, beside={**beside, "path": str(self.ramp)})
        os.utime(right, (right.stat().st_atime, right.stat().st_mtime + 10))
        changed = self.evidence(**args, beside=beside)
        self.assertEqual(len({c["path"] for c in (normal, first, moved, other, changed)}), 5)

    def test_beside_and_speed_refusals_precede_encoding(self):
        beside = {"path": str(self.ramp), "start_frame": 0}
        args = dict(kind="clip", path=str(self.ramp), start_frame=0, frames=2)
        invalid = [{"speed": v} for v in (0, -1, 0.75, 2, True, "0.5", float("nan"))]
        invalid += [{"speed": 0.5, "audio": True}, {"speed": 0.25, "fps": 30}]
        invalid += [{"beside": v} for v in ({}, {"path": str(self.ramp)}, {**beside, "path": "relative.mov"},
                                            {**beside, "start_frame": -1}, {**beside, "start_frame": 1.5}, {**beside, "start": 0})]
        with patch("cutbridge.media._run", side_effect=AssertionError("unexpected probe or encode")):
            for options in invalid:
                with self.subTest(options=options), self.assertRaisesRegex(ToolError, "speed|beside"):
                    self.evidence(**args, **options)
            for kind in (dict(kind="cuts", cuts=[10]), dict(kind="score")):
                for option in (dict(beside=beside), dict(speed=1)):
                    with self.assertRaisesRegex(ToolError, "got beside|got speed"):
                        self.evidence(path=str(self.ramp), **kind, **option)
        original = media.info(self.ramp, self.bridge.media_cache())
        variable = {"duration": 1, "streams": [{"type": "video", "fps": 30, "variable_rate": True}]}
        with patch("cutbridge.media._run", side_effect=AssertionError("unexpected encode")):
            with self.assertRaisesRegex(ToolError, "beside: Frames"):
                self.evidence(**args, fps=10, beside={**beside, "start_frame": 175})
            with patch("cutbridge.media.info", side_effect=[original, variable]), self.assertRaisesRegex(ToolError, "beside: .*variable"):
                self.evidence(**args, beside=beside)

    def test_fractional_source_rate_does_not_round_to_a_fixed_stride(self):
        source = make(self.root / "ntsc.mov", "60000/1001", [6, 12], seconds=1, audio=False)
        clip = self.evidence(kind="clip", path=str(source), start_frame=0, frames=4, fps=10, width=160)
        self.assertEqual(clip["source_rate"], "60000/1001")
        # Frames 0, 5, 11, 17. Rounding the stride to 6 would cross both cuts early.
        self.assertEqual([v > 120 for v in gray(clip["path"], "crop=iw:ih/2:0:0", 8, 4)], [False, False, True, False])

    def test_review_refuses_invalid_rates_and_ranges(self):
        for options in ({"fps": 0}, {"fps": 1.5}, {"fps": True}, {"fps": 31}, {"fps": 10, "frames": 601},
                        {"fps": 10, "frames": 61}, {"fps": 8, "frames": 3, "start_frame": 169}):
            with self.subTest(options=options), self.assertRaises(ToolError):
                self.evidence(kind="clip", path=str(self.ramp), **{"start_frame": 0, "frames": 1, **options})
        with self.assertRaisesRegex(ToolError, "source rate"):
            self.evidence(kind="clip", path=str(make(self.root / "slow.mov", "24", [30])), start_frame=0, frames=1, fps=25)
        for args in (dict(kind="cuts", cuts=[10]), dict(kind="score")):
            with self.assertRaisesRegex(ToolError, "got fps"):
                self.evidence(path=str(self.ramp), fps=10, **args)

    def test_clip_from_the_first_frame_and_refusals(self):
        clip = self.evidence(kind="clip", path=str(self.ramp), start_frame=0, frames=5)
        first = gray(clip["path"], "crop=iw:ih/2:0:0", 32, 9)
        self.assertEqual(len(first), 5)
        self.assertAlmostEqual(first[0], gray(self.ramp, "crop=iw:ih/2:0:0", 32, 9, select="eq(n,0)")[0], delta=2)
        with self.assertRaisesRegex(ToolError, "not all inside the file"):
            self.evidence(kind="clip", path=str(self.ramp), start_frame=170, frames=20)
        for arguments, pattern in (({"kind": "clip", "start_frame": 0}, "no frames"), ({"kind": "cuts", "cuts": [10], "frames": 3}, "got frames"),
                                   ({"kind": "score", "around": 2}, "got around")):
            with self.subTest(arguments=arguments), self.assertRaisesRegex(ToolError, pattern):
                self.evidence(path=str(self.ramp), **arguments)

    def test_rows_around_cuts_show_the_change_on_the_cut_frame(self):
        sheet = self.evidence(kind="cuts", path=str(self.cuts), cuts=cuts_at("30")[:2], around=2)
        self.assertEqual([row["first_frame"] for row in sheet["rows"]], [cut - 2 for cut in cuts_at("30")[:2]])
        width, height, data = pixels(sheet["path"])
        self.assertEqual((width, height), (5 * 192, 2 * 108))
        for row, (before, after) in enumerate(((40, 200), (200, 40))):   # shots alternate dark and light
            levels = [sum(data[(row * 108 + y) * width + x] for y in range(10, 40) for x in range(tile * 192 + 40, tile * 192 + 150)) / 3300
                      for tile in range(5)]
            for tile, level in enumerate(levels):
                self.assertAlmostEqual(level, before if tile < 2 else after, delta=30, msg=f"row {row} tile {tile}")

    def test_rows_measure_the_step_across_the_cut_and_its_beat_offset(self):
        music = self.root / "kicks.wav"
        subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", f"aevalsrc='{KICKS}':s=44100:d=12", "-y", str(music)],
                       check=True, capture_output=True, timeout=60)
        cuts = cuts_at("30")
        args = dict(kind="cuts", path=str(self.cuts), cuts=[0, 30, *cuts])
        plain = self.evidence(**args)
        rows = plain["rows"]
        self.assertNotIn("step", rows[0])                                            # no frame before the first one
        self.assertEqual(rows[1]["step"], {"luma": 0.0, "rgb": 0.0})                 # inside a shot
        for row, sign in zip(rows[2:], (1, -1, 1, -1)):                              # dark (28 of 255) to light (214) and back
            self.assertEqual(len(row["luma"]), 5)
            self.assertAlmostEqual(row["step"]["luma"], sign * 186, delta=4)
            self.assertAlmostEqual(row["step"]["rgb"], 186, delta=4)
            self.assertEqual([level > 120 for level in row["luma"]], [sign < 0] * 2 + [sign > 0] * 3)
        self.assertNotIn("beat_offset_ms", rows[2])
        beside_music = self.evidence(**args, music={"path": str(music)})
        self.assertTrue(beside_music["cached"], "the pictures are the same")
        for row, beat in zip(beside_music["rows"][2:], (2.25, 4.75, 7.25, 9.75)):
            self.assertAlmostEqual(row["beat_offset_ms"], (row["cut"] / 30 - beat) * 1000, delta=10)
        shifted_music = self.evidence(**args, music={"path": str(music), "start": 5})   # nothing plays under the first cuts
        self.assertEqual(["beat_offset_ms" in row for row in shifted_music["rows"]], [False, False, False, False, True, True])
        short = self.root / "short.wav"
        subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "sine=d=3", "-y", str(short)], check=True, capture_output=True, timeout=60)
        self.assertIn("at least 10 s", self.evidence(**args, music={"path": str(short)})["beats_absent"])

    def rgb(self, path):
        width, height, _ = pixels(path)
        data = subprocess.run([FFMPEG, "-v", "error", "-i", str(path), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], check=True, capture_output=True, timeout=60).stdout
        return width, height, lambda x, y: tuple(data[(y * width + x) * 3:(y * width + x) * 3 + 3])

    def test_scopes_plot_the_values_of_each_frame(self):
        cut = cuts_at("30")[0]
        sheet = self.evidence(kind="scopes", path=str(self.cuts), at=[cut - 1, cut])
        width, height, at = self.rgb(sheet["path"])
        self.assertEqual((width, height, sheet["frames"]), (480 * 2 + 256 + 480, 2 * 256, [cut - 1, cut]))
        self.assertEqual(sheet["matrix"], {"value": "smpte170m", "source": "assumed"})
        for row, stored in enumerate((40, 200)):   # flat grey frames of luma 40, then 200
            lines = {y for y in range(256) for x in (700, 703, 706) if min(at(x, row * 256 + y)) > 150}
            self.assertTrue(lines and all(abs(255 - y - stored) <= 2 for y in lines), (stored, sorted(lines)))
            centre = [(x, y) for x in range(960, 1216) for y in range(256) if min(at(x, row * 256 + y)) > 15]
            self.assertTrue(centre and all(abs(x - 960 - 128) <= 6 and abs(y - 128) <= 6 for x, y in centre), "grey has no chroma")
        self.assertTrue(self.evidence(kind="scopes", path=str(self.cuts), at=[cut - 1, cut])["cached"])
        self.assertEqual(self.evidence(kind="scopes", path=str(self.cuts), at=[0])["height"], 256)

    def test_scopes_read_hd_colours_with_the_files_matrix_or_the_usual_one(self):
        # The same BT.709 green, tagged and not: FFmpeg alone would read the untagged one as BT.601 (0, 216, 0).
        for name, tags, source in (("tagged", ["-colorspace", "bt709"], "file"), ("untagged", [], "assumed")):
            path = self.root / f"green-{name}.mkv"
            unknown = "" if tags else ",setparams=colorspace=unknown"
            subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=c=0x00ff00:s=1280x720:r=30:d=0.2", "-vf",
                            f"scale=out_color_matrix=bt709,format=yuv420p{unknown}", "-c:v", "ffv1", *tags, "-y", str(path)],
                           check=True, capture_output=True, timeout=60)
            sheet = self.evidence(kind="scopes", path=str(path), at=[2])
            with self.subTest(name=name):
                self.assertEqual(sheet["matrix"], {"value": "bt709", "source": source})
                red, green, blue = self.rgb(sheet["path"])[2](240, 60)
                self.assertTrue(green >= 250 and red <= 5 and blue <= 5, (red, green, blue))

    def test_diff_maps_where_two_frames_differ(self):
        left, right = self.root / "plain.mov", self.root / "boxed.mov"
        for path, chain in ((left, "null"), (right, "drawbox=x=40:y=20:w=40:h=30:color=white:t=fill")):
            subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=c=gray:s=320x180:r=30:d=0.5", "-vf", chain, "-c:v", "mpeg4", "-q:v", "1",
                            "-y", str(path)], check=True, capture_output=True, timeout=60)
        beside = {"path": str(right), "start_frame": 7}
        sheet = self.evidence(kind="diff", path=str(left), at=[3], beside=beside, width=320)
        width, height, at = self.rgb(sheet["path"])
        self.assertEqual((width, height, sheet["frame"], sheet["beside"]["start_frame"]), (960, 180, 3, 7))
        none, much = at(640 + 200, 120), at(640 + 60, 35)
        self.assertTrue(none[0] < 80 and none[2] < 120, none)            # turbo's first colour
        self.assertTrue(much[0] > 90 and max(much[1:]) < 40, much)       # and its last
        self.assertLess(sheet["ssim"], 1)
        self.assertGreater(sheet["psnr_db"], 5)
        same = self.evidence(kind="diff", path=str(left), at=[3], beside={"path": str(left), "start_frame": 3}, width=320)
        self.assertEqual(same["ssim"], 1.0)
        self.assertNotIn("psnr_db", same)
        cropped = self.evidence(kind="diff", path=str(left), at=[3], beside=beside, width=320, crop={"x": 0.5, "y": 0, "width": 0.5, "height": 1})
        self.assertGreater(cropped["ssim"], sheet["ssim"])               # the box is outside the crop
        self.assertEqual((cropped["width"], cropped["height"]), (960, 360))
        cropped_box = self.evidence(kind="diff", path=str(left), at=[3], beside=beside, width=320, crop={"x": 0, "y": 0, "width": 0.5, "height": 1})
        self.assertEqual((cropped_box["width"], cropped_box["height"]), (960, 360))
        self.assertLess(cropped_box["ssim"], sheet["ssim"])              # the box fills twice as much without black padding
        self.assertEqual([path.name for path in self.bridge.media_cache().iterdir() if path.name.startswith(".")], [])

    def test_scopes_and_diff_refuse_missing_or_foreign_arguments(self):
        beside = {"path": str(self.ramp), "start_frame": 0}
        for arguments, pattern in (({"kind": "scopes"}, "no at"), ({"kind": "scopes", "at": [1], "beside": beside}, "got beside"), ({"kind": "scopes", "at": [0] * 5}, "5 items"),
                                   ({"kind": "scopes", "at": [180]}, "not all inside"), ({"kind": "diff", "at": [1]}, "no beside"),
                                   ({"kind": "diff", "at": [1, 2], "beside": beside}, "single frame"),
                                   ({"kind": "diff", "at": [1], "beside": {**beside, "start_frame": 180}}, "beside: Frames")):
            with self.subTest(arguments=arguments), self.assertRaisesRegex(ToolError, pattern):
                self.evidence(path=str(self.ramp), **arguments)

    def test_a_one_frame_flash_shows_in_the_luma_of_its_row(self):
        flash = make(self.root / "flash.mov", "30", [30, 31], seconds=2, audio=False)
        row = self.evidence(kind="cuts", path=str(flash), cuts=[30])["rows"][0]
        self.assertEqual([level > 120 for level in row["luma"]], [False, False, True, False, False])

    def test_a_stream_that_does_not_start_at_zero_shows_the_right_frames(self):
        self.assertEqual(self.bridge.call("cutbridge_profile", {"path": str(self.late)})["tracks"]["cuts"], [60])
        sheet = self.evidence(kind="cuts", path=str(self.late), cuts=[60], around=2)
        width, _, data = pixels(sheet["path"])
        tile = width // 5
        levels = [sum(data[20 * width + index * tile + x] for x in range(30, 90)) / 60 for index in range(5)]
        self.assertEqual([level > 120 for level in levels], [False, False, True, True, True])   # frames 58 and 59 dark, 60 light
        clip = self.evidence(kind="clip", path=str(self.late), start_frame=59, frames=2, width=160)
        self.assertEqual([level > 120 for level in gray(clip["path"], "crop=iw:ih/2:0:0", 4, 2)], [False, True])
        # The picture 0.3 s after the sound: seeks add only the picture's lead over the file's start.
        picture_late = shifted(self.root / "picture-late.mov", 0.3, 0)
        sheet = self.evidence(kind="cuts", path=str(picture_late), cuts=[68], around=2)
        width, _, data = pixels(sheet["path"])
        tile = width // 5
        levels = [sum(data[20 * width + index * tile + x] for x in range(30, 90)) / 60 for index in range(5)]
        self.assertEqual([level > 120 for level in levels], [False, False, True, True, True])
        clip = self.evidence(kind="clip", path=str(picture_late), start_frame=67, frames=2, width=160)
        self.assertEqual([level > 120 for level in gray(clip["path"], "crop=iw:ih/2:0:0", 4, 2)], [False, True])

    def test_a_clips_sound_starts_with_its_first_frame(self):
        # The picture 0.3 s after the sound: kicks at 0.25 + 0.5 k s of the file are at -0.05 + 0.5 k s of the picture, so the
        # first loud sample of a clip from frame 0 is the kick at 0.45 s (the one at -0.05 s has decayed below the level by then).
        picture_late = shifted(self.root / "picture-late-sound.mov", 0.3, 0)
        clip = self.evidence(kind="clip", path=str(picture_late), start_frame=0, frames=30, width=160, audio=True)
        self.assertAlmostEqual(first_loud(clip["path"]), 0.45, delta=0.02)

    def test_a_sound_that_starts_after_the_picture_keeps_its_delay(self):
        # 20 ms: an AAC frame is 21.3 ms at 48 kHz, its priming undone by the MP4 edit list (measured within 1 ms).
        late = delayed_sound(self.root / "delayed-sound.mov")
        self.assertAlmostEqual(first_loud(late, 0.05), 0.8, delta=0.02)
        for start, frames, expected in ((0, 60, 0.8), (15, 60, 0.3), (45, 30, 0.0)):
            with self.subTest(start_frame=start):
                clip = self.evidence(kind="clip", path=str(late), start_frame=start, frames=frames, width=160, audio=True)
                self.assertEqual((clip["start_frame"], clip["frames"], clip["audio"]), (start, frames, True))
                self.assertAlmostEqual(first_loud(clip["path"], 0.05), expected, delta=0.02)
        # A sound in step with the picture gains no offset: kicks at 0.25 + 0.5 k s, so a clip from frame 30 (1 s) hears one at 0.25 s.
        synced = make(self.root / "synced.mov", "30", [60, 120])
        clip = self.evidence(kind="clip", path=str(synced), start_frame=30, frames=30, width=160, audio=True)
        self.assertAlmostEqual(first_loud(clip["path"]), 0.25, delta=0.02)

    def test_a_sound_that_starts_late_is_measured_and_drawn_from_its_first_full_window(self):
        # 12 s of picture, 10 s of tone from 2 s: values end at 2.5, 3.0 ... 12.0 s (20 of them), none drawn before 2 s.
        late = delayed_sound(self.root / "sound-at-2s.mov", 2, 12, 10)
        loudness = self.bridge.call("cutbridge_profile", {"path": str(late)})["tracks"]["loudness"]
        self.assertEqual((loudness["first_end_seconds"], len(loudness["momentary_lufs"])), (2.5, 20))
        self.assertTrue(all(value > -70 for value in loudness["momentary_lufs"]), loudness)
        width, _, data = pixels(self.evidence(kind="score", path=str(late))["path"])
        bars = [data[155 * width + x] for x in range(width)]
        self.assertTrue(all(level < 60 for level in bars[:round(2.0 / 12 * width)]))
        self.assertTrue(all(80 <= level <= 110 for level in bars[round(2.6 / 12 * width):width - 2]))

    def test_score_draws_cuts_beats_loudness_and_thumbnails(self):
        score = self.evidence(kind="score", path=str(self.cuts))
        width, height, data = pixels(score["path"])
        self.assertEqual((width, height), (1280, 160 + 45))
        cuts, total = cuts_at("30"), 360
        bounds = [0, *cuts, total]
        self.assertEqual(score["thumbnail_frames"], [(a + b - 1) // 2 for a, b in zip(bounds, bounds[1:])])
        for cut in cuts:
            self.assertGreater(data[30 * width + round(cut / total * 1279)], 200)
        self.assertLess(data[30 * width + round(30 / total * 1279)], 80)
        self.assertTrue(any(140 <= data[5 * width + x] <= 180 for x in range(width)))     # beat ticks along the top
        self.assertTrue(any(80 <= data[150 * width + x] <= 110 for x in range(width)))    # loudness bars at the bottom

    def test_score_draws_motion_when_asked(self):
        moving = self.root / "still-then-moving.mkv"
        subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=c=gray:s=320x180:r=30:d=3", "-f", "lavfi", "-i", "color=c=gray:s=320x180:r=30:d=3",
                        "-filter_complex", "[1]noise=alls=80:allf=t,format=yuv420p[m];[0]format=yuv420p[a];[a][m]concat=n=2[v]", "-map", "[v]", "-c:v", "ffv1",
                        "-y", str(moving)], check=True, capture_output=True, timeout=60)
        plain, score = (self.evidence(kind="score", path=str(moving), **options) for options in ({}, {"picture": True}))
        self.assertNotEqual(plain["path"], score["path"])
        self.assertIn("motion", score["layout"])
        self.assertNotIn("motion", plain["layout"])
        width, _, data = pixels(score["path"])
        line = lambda x: [y for y in range(60, 160) if 190 <= data[y * width + x] <= 225]
        self.assertEqual(line(300), [158, 159])                      # still: on the floor
        self.assertTrue(line(1000) and max(line(1000)) < 150, line(1000))
        self.assertEqual([y for y in range(60, 160) if 190 <= pixels(plain["path"])[2][y * width + 1000] <= 225], [])

    def test_score_draws_beats_and_loudness_only_where_they_were_measured(self):
        # 20 s of picture (cuts in the first 10 s), 10 s of sound in the file and 10 s of music: beats and loudness cover the left half.
        path = self.root / "half-sound.mov"
        subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "nullsrc=s=160x90:r=30:d=20,geq=lum='if(lt(N,68),40,200)':cb=128:cr=128,format=yuv420p",
                        "-f", "lavfi", "-i", "aevalsrc='0.8*sin(2*PI*60*t)*exp(-40*mod(t-0.25+50,0.5))*gte(t,0.25)':s=44100:d=10", "-c:v", "mpeg4",
                        "-q:v", "2", "-c:a", "pcm_s16le", "-y", str(path)], check=True, capture_output=True, timeout=120)
        music = self.root / "music-10s.wav"
        subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "aevalsrc='0.8*sin(2*PI*60*t)*exp(-40*mod(t-0.25+50,0.5))*gte(t,0.25)':s=44100:d=10",
                        "-y", str(music)], check=True, capture_output=True, timeout=60)
        profile = self.bridge.call("cutbridge_profile", {"path": str(path), "music": {"path": str(music)}})
        self.assertEqual(profile["measures"]["cut_to_beat"]["covered"], [0.0, 10.0])
        score = self.evidence(kind="score", path=str(path), music={"path": str(music)})
        width, _, data = pixels(score["path"])
        ticks = [x for x in range(width) if 140 <= data[5 * width + x] <= 180]
        self.assertTrue(ticks and max(ticks) < width // 2, ticks[-3:])           # beats only inside the music
        bars = [x for x in range(width) if 80 <= data[150 * width + x] <= 110]
        self.assertTrue(bars and max(bars) < width // 2 + 8, bars[-3:])          # no loudness where the series has no value
        band = [data[5 * width + x] for x in range(width) if x not in ticks]
        self.assertGreater(sum(band[:500]) / 500, sum(band[-500:]) / 500 + 8)   # the covered span is lighter along the top

    def test_rows_and_thumbnails_keep_the_display_shape(self):
        # 160x90 stored with pixels twice as wide as high: shown 32:9, so 192 wide is 54 high and an 80x45 cell holds 80x22.
        anamorphic = white_source(self.root / "anamorphic.mp4", "160x90", "2/1")
        rows = self.evidence(kind="cuts", path=str(anamorphic), cuts=[10], around=2)
        self.assertEqual((rows["width"], rows["height"]), (5 * 192, 54))
        score = self.evidence(kind="score", path=str(anamorphic))
        width, height = white_box(score["path"], 40, 160, 40, 45)   # the right half of the first cell: the frame number is at the left
        self.assertTrue(abs(width - 40) <= 2 and abs(height - 22) <= 2, (width, height))

    def test_a_score_after_a_profile_measures_nothing_again(self):
        # The path for long files: cutbridge_profile (background), then the score with the same threshold and music.
        self.bridge.call("cutbridge_profile", {"path": str(self.cuts), "threshold": 12})
        with patch("cutbridge.media.detect", side_effect=AssertionError("the scenes were measured again")), \
                patch("cutbridge.profiles._momentary", side_effect=AssertionError("the loudness was measured again")):
            score = self.evidence(kind="score", path=str(self.cuts), threshold=12)
        self.assertTrue(Path(score["path"]).is_file())

    def test_evidence_is_never_returned_inline(self):
        server = MCPServer(self.bridge)
        self.addCleanup(server.close)
        server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                       "params": {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "test"}}})
        reply = server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "cutbridge_evidence", "arguments":
                               {"kind": "cuts", "path": str(self.cuts), "cuts": [cuts_at("30")[0]]}}})["result"]
        self.assertEqual([block["type"] for block in reply["content"]], ["text"])
        self.assertTrue(Path(json.loads(reply["content"][0]["text"])["path"]).is_file())


if __name__ == "__main__":
    unittest.main()
