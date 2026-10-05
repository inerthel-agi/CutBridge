import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from cutbridge import media
from cutbridge.bridge import Bridge
from cutbridge.schemas import ToolError, validate_tool

FFMPEG = shutil.which("ffmpeg")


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

    def test_audio_levels_show_the_silence(self):
        levels = self.call("cutbridge_audio_levels", window=1)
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
        levels = media.audio_levels(self.multi, self.cache)
        self.assertEqual((levels["audio_stream"], levels["audio_stream_count"]), (0, 2))
        self.assertTrue(levels["warnings"])
        self.assertTrue(all(item["rms_db"] is None or item["rms_db"] < -60 for item in levels["levels"]))

    def test_audio_levels_can_measure_the_other_stream(self):
        levels = media.audio_levels(self.multi, self.cache, audio_stream=1)
        self.assertTrue(all(item["rms_db"] is not None and item["rms_db"] > -30 for item in levels["levels"][:3]), levels["levels"])
        with self.assertRaises(ToolError):
            media.audio_levels(self.multi, self.cache, audio_stream=2)

    def test_render_check_reports_the_stream_count(self):
        check = media.render_check(self.multi, self.cache)
        self.assertEqual(check["audio_stream_count"], 2)
        self.assertTrue(any("audio streams" in text for text in check["warnings"]))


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
        self.assertEqual(len(result["media"]), media.MAX_LISTED_MEDIA)
        self.assertFalse(result["truncated"])
        self.assertEqual(result["skipped_entries"], sum(result["skipped_reasons"].values()))

    def test_beyond_the_cap_is_truncated_and_says_why(self):
        self.fill(2500)
        result = media.list_media(str(self.folder))
        self.assertEqual(len(result["media"]), media.MAX_LISTED_MEDIA)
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

    def test_every_skip_has_a_reason(self):
        self.fill(2)
        with patch.object(media.os, "scandir", side_effect=PermissionError):
            result = media.list_media(str(self.folder))
        self.assertEqual(result["skipped_reasons"], {"unreadable_directory": 1})
        self.assertEqual(result["skipped_entries"], 1)


class WindowTests(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
