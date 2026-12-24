import os
from fractions import Fraction
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from cutbridge import analysis, clocks, media, profiles
from cutbridge.schemas import ToolError

clocks_exact = clocks.exact

FFMPEG = shutil.which("ffmpeg")
HAVE_MEDIA_TOOLS = bool(FFMPEG and shutil.which("ffprobe")
                        and " mpeg4 " in subprocess.run([FFMPEG, "-hide_banner", "-encoders"], capture_output=True, text=True).stdout)
SKIP_REASON = "FFmpeg, FFprobe and the mpeg4 encoder are required"
TEMP = None
FIX = {}
SAVED_CACHE = os.environ.get("CUTBRIDGE_CACHE_DIR")
SINE = "aevalsrc='0.5*sin(2*PI*440*t)*(lt(t,4)+gte(t,8))':s=48000:d=12"   # silent from 4 s to 8 s, 0.5 amplitude elsewhere


def ffmpeg(*args):
    subprocess.run([FFMPEG, "-v", "error", "-y", *args], check=True)


def colour_graph(rate):
    """Four 3 s solid pictures (red, blue, white, black): scene changes at 3, 6 and 9 s."""
    parts = [f"color=c={c}:s=320x180:r={rate}:d=3,format=yuv420p[{k}]" for c, k in (("red", "a"), ("blue", "b"), ("white", "c"), ("black", "d"))]
    return ";".join(parts) + ";[a][b][c][d]concat=n=4:v=1:a=0[v]"


def setUpModule():
    global TEMP
    if not HAVE_MEDIA_TOOLS:
        return
    TEMP = tempfile.TemporaryDirectory()
    root = Path(TEMP.name)
    os.environ["CUTBRIDGE_CACHE_DIR"] = str(root / "cache")   # a developer's cache must not receive test files
    cfr = root / "cfr.mp4"
    ffmpeg("-f", "lavfi", "-i", SINE, "-filter_complex", colour_graph(30), "-map", "[v]", "-map", "0:a", "-c:v", "mpeg4", "-q:v", "2",
           "-c:a", "aac", str(cfr))
    FIX["cfr"] = cfr
    ntsc = root / "ntsc.mp4"
    ffmpeg("-f", "lavfi", "-i", SINE, "-filter_complex", colour_graph("30000/1001"), "-map", "[v]", "-map", "0:a", "-c:v", "mpeg4",
           "-q:v", "2", "-c:a", "aac", str(ntsc))
    FIX["ntsc"] = ntsc
    # Red for 3 s at 30 fps, then blue whose frames come every second frame (15 fps): one cut at 3 s and a variable rate.
    vfr = root / "vfr.mp4"
    ffmpeg("-filter_complex", "color=c=red:s=320x180:r=30:d=3[a];color=c=blue:s=320x180:r=30:d=3[b];"
           "[a][b]concat=n=2:v=1:a=0,setpts='if(gte(N,90),90+(N-90)*2,N)/30/TB'[out]", "-map", "[out]", "-fps_mode", "vfr",
           "-c:v", "mpeg4", "-q:v", "2", str(vfr))
    FIX["vfr"] = vfr
    # Delayed streams: the picture starts at 0.4 s and the sound at 0.9 s (stream copy, offsets on the inputs).
    offset = root / "offset.mp4"
    ffmpeg("-itsoffset", "0.4", "-i", str(cfr), "-itsoffset", "0.9", "-i", str(cfr), "-map", "0:v", "-map", "1:a", "-c", "copy", str(offset))
    FIX["offset"] = offset
    mixed = root / "mixed.mp4"   # five 3 s shots, no sound: moving, still grey, black, dark moving, clipped moving
    # Order matters for scene detection: a black card next to a dark moving shot differs too little to be a cut at the
    # default threshold, so the black card sits between the moving and the grey shots.
    ffmpeg("-filter_complex", "testsrc2=s=320x180:r=30:d=3,format=yuv420p[a];color=c=black:s=320x180:r=30:d=3,format=yuv420p[c];"
           "color=c=gray:s=320x180:r=30:d=3,format=yuv420p[b];testsrc2=s=320x180:r=30:d=3,lutyuv=y='val*0.12'[d];"
           "testsrc2=s=320x180:r=30:d=3,lutyuv=y='min(255,val*3)'[e];[a][c][b][d][e]concat=n=5:v=1:a=0[v]", "-map", "[v]",
           "-c:v", "mpeg4", "-q:v", "2", str(mixed))
    FIX["mixed"] = mixed
    impulse = root / "impulse.wav"   # silence with one 2 ms impulse at 1 s
    ffmpeg("-f", "lavfi", "-i", "aevalsrc='0.9*between(t,1,1.002)':s=48000:d=3", str(impulse))
    FIX["impulse"] = impulse
    ntsc60 = root / "ntsc60.mp4"   # 60000/1001 with the same four pictures
    ffmpeg("-filter_complex", colour_graph("60000/1001"), "-map", "[v]", "-c:v", "mpeg4", "-q:v", "2", str(ntsc60))
    FIX["ntsc60"] = ntsc60
    for name, amplitude in (("quiet", 0.05), ("loud", 0.5)):   # the same tone 20 dB apart
        FIX[name] = root / f"{name}.wav"
        ffmpeg("-f", "lavfi", "-i", f"aevalsrc='{amplitude}*sin(2*PI*440*t)':s=48000:d=5", str(FIX[name]))
    garbage = root / "garbage.mp4"
    garbage.write_bytes(bytes(range(256)) * 64)
    FIX["garbage"] = garbage


def tearDownModule():
    if SAVED_CACHE is None:
        os.environ.pop("CUTBRIDGE_CACHE_DIR", None)
    else:
        os.environ["CUTBRIDGE_CACHE_DIR"] = SAVED_CACHE
    if TEMP is not None:
        TEMP.cleanup()


def cache_dir():
    return Path(os.environ["CUTBRIDGE_CACHE_DIR"])


def whole(clock, kind="picture", stream=0):
    return {"kind": kind, "stream": stream, "core": ["0", clock["duration"]], "read": ["0", clock["duration"]]}


def probe_video(**changes):
    stream = {"index": 0, "codec_type": "video", "start_pts": 0, "time_base": "1/15360", "avg_frame_rate": "30000/1001",
              "r_frame_rate": "30000/1001", "width": 320, "height": 180, "nb_frames": "360", "sample_aspect_ratio": "1:1", "duration": "12.012"}
    stream.update(changes)
    return stream


def probe_audio(**changes):
    stream = {"index": 1, "codec_type": "audio", "start_pts": 14400, "time_base": "1/48000", "sample_rate": "48000", "channels": 2,
              "duration": "12.0"}
    stream.update(changes)
    return stream


class WindowTests(unittest.TestCase):
    def test_cores_tile_the_file_and_reads_stay_inside(self):
        units = analysis.windows("12", core=4, overlap=2)
        self.assertEqual([u["core"] for u in units], [["0", "4"], ["4", "8"], ["8", "12"]])
        self.assertEqual([u["read"] for u in units], [["0", "6"], ["2", "10"], ["6", "12"]])

    def test_last_partial_interval_is_covered_and_exact(self):
        units = analysis.windows("1500.5", core=600, overlap=2)
        self.assertEqual(units[-1]["core"], ["1200", "3001/2"])
        self.assertEqual(units[-1]["read"], ["1198", "3001/2"])
        self.assertEqual(len(units), 3)

    def test_invalid_arguments_are_refused(self):
        with self.assertRaises(ValueError):
            analysis.windows(0)
        with self.assertRaises(ValueError):
            analysis.windows(10, core=0)


class ClockTests(unittest.TestCase):
    def test_delayed_audio_keeps_its_own_origin(self):
        clock = analysis._clock({"duration": "12.0", "streams": [probe_video(), probe_audio()]})
        self.assertEqual(clock["start"], "0")
        self.assertEqual(clock["audio"][0]["start"], "3/10")
        self.assertEqual(clock["video"]["start"], "0")
        self.assertEqual(clock["video"]["rate"], "30000/1001")
        self.assertFalse(clock["video"]["variable"])
        self.assertEqual(clock["video"]["frames"], 360)

    def test_earliest_stream_is_the_file_zero(self):
        clock = analysis._clock({"duration": "10", "streams": [probe_video(start_pts=400, time_base="1/1000"),
                                                               probe_audio(start_pts=900, time_base="1/1000")]})
        self.assertEqual(clock["start"], "2/5")
        self.assertEqual(clock["audio"][0]["start"], "9/10")

    def test_variable_rate_is_detected_and_noted(self):
        clock = analysis._clock({"duration": "9", "streams": [probe_video(avg_frame_rate="20", r_frame_rate="30", nb_frames="N/A")]})
        self.assertTrue(clock["video"]["variable"])
        self.assertIsNone(clock["video"]["frames"])
        self.assertTrue(any("variable" in note for note in clock["notes"]))

    def test_rotation_swaps_the_display_shape(self):
        stream = probe_video(side_data_list=[{"side_data_type": "Display Matrix", "rotation": -90}], sample_aspect_ratio="2:1")
        clock = analysis._clock({"duration": "12", "streams": [stream]})
        self.assertEqual((clock["video"]["rotation"], clock["video"]["par"]), (90, "2/1"))   # -90 in the display matrix is a clockwise quarter turn
        self.assertEqual((clock["video"]["display_width"], clock["video"]["display_height"]), (180, 640))

    def test_missing_start_and_duration_are_null_with_notes(self):
        stream = {"index": 0, "codec_type": "video", "avg_frame_rate": "25/1", "r_frame_rate": "25/1", "width": 2, "height": 2}
        clock = analysis._clock({"duration": None, "streams": [stream]})
        self.assertIsNone(clock["duration"])
        self.assertEqual(clock["video"]["start"], "0")   # no start time: taken as 0, and said so
        self.assertTrue(clock["notes"])


class ParseTests(unittest.TestCase):
    def test_microseconds_round_half_up(self):
        self.assertEqual(analysis._us("1/3"), 333333)
        self.assertEqual(analysis._us("0.0000005"), 1)
        self.assertEqual(analysis._us("59/25"), 2360000)

    def test_stats_rows_and_crop_are_read_per_frame(self):
        text = ("frame:0    pts:0       pts_time:0\nlavfi.signalstats.YAVG=16.5\nlavfi.signalstats.YDIF=bad\n"
                "frame:1    pts:1       pts_time:0.033367\nlavfi.signalstats.YAVG=20\nlavfi.cropdetect.x1=4\n"
                "lavfi.cropdetect.x2=300\n")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "stats.txt"
            path.write_text(text, encoding="ascii")
            rows, crop = analysis._stats(path)
        self.assertEqual([row[0] for row in rows], [Fraction(0), Fraction("0.033367")])
        self.assertEqual(rows[0][1], {"YAVG": 16.5})
        self.assertEqual(crop, {"x1": "4", "x2": "300"})


@unittest.skipUnless(HAVE_MEDIA_TOOLS, SKIP_REASON)
class PictureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cache = cache_dir()
        cls.cfr = FIX["cfr"]
        cls.clock = analysis.clock(cls.cfr, cls.cache)
        cls.unit = analysis.analyse(cls.cfr, cls.cache, cls.clock, whole(cls.clock))

    def test_clock_of_constant_rate_file(self):
        self.assertEqual(self.clock["video"]["rate"], "30/1")
        self.assertFalse(self.clock["video"]["variable"])
        self.assertEqual(self.clock["video"]["frames"], 360)
        self.assertEqual(self.clock["audio"][0]["start"], "0")

    def test_cuts_match_the_known_scene_changes_exactly(self):
        self.assertEqual(self.unit["cuts_us"], [3_000_000, 6_000_000, 9_000_000])

    def test_three_overlapping_chunks_equal_one_decode(self):
        chunks = analysis.windows(self.clock["duration"], core=4, overlap=2)
        units = [analysis.analyse(self.cfr, self.cache, self.clock, {"kind": "picture", **chunk}) for chunk in chunks]
        self.assertEqual(sorted(c for u in units for c in u["cuts_us"]), [3_000_000, 6_000_000, 9_000_000])
        self.assertEqual(analysis.assemble_shots(self.clock, units), analysis.assemble_shots(self.clock, [self.unit]))

    def test_shared_boundaries_own_each_cut_once(self):
        chunks = analysis.windows(self.clock["duration"], core=3, overlap=2)
        units = [analysis.analyse(self.cfr, self.cache, self.clock, {"kind": "picture", **chunk}) for chunk in chunks]
        self.assertEqual(sorted(c for u in units for c in u["cuts_us"]), [3_000_000, 6_000_000, 9_000_000])
        self.assertEqual(analysis.assemble_shots(self.clock, units), analysis.assemble_shots(self.clock, [self.unit]))

    def test_shots_partition_the_file_with_exact_bounds(self):
        shots = analysis.assemble_shots(self.clock, [self.unit])
        self.assertEqual([(s["start"], s["end"]) for s in shots], [(0.0, 3.0), (3.0, 6.0), (6.0, 9.0), (9.0, 12.0)])
        self.assertEqual([s["value"]["frames"] for s in shots], [90, 90, 90, 90])

    def test_white_and_black_shots_have_distinct_flags(self):
        shots = analysis.assemble_shots(self.clock, [self.unit])   # red, blue, white, black
        white, black = shots[2]["value"], shots[3]["value"]
        self.assertIn("bright", white["flags"])
        self.assertIn("clipped_high", white["flags"])
        self.assertIn("dark", black["flags"])
        self.assertIn("still", black["flags"])
        self.assertNotIn("dark", shots[0]["value"]["flags"])
        self.assertLess(black["luma"], 5)
        self.assertGreater(white["luma"], 200)

    def test_palette_names_the_colour_of_each_shot(self):
        shots = analysis.assemble_shots(self.clock, [self.unit])
        white, black = shots[2]["value"]["palette"][0], shots[3]["value"]["palette"][0]
        self.assertGreater(int(white["color"][1:3], 16), 200)
        self.assertLess(int(black["color"][1:3], 16), 20)
        self.assertTrue(all(s["value"]["palette"][0]["share"] > 0.9 for s in shots))

    def test_mixed_shots_separate_still_dark_and_clipped_pictures(self):
        mixed = FIX["mixed"]
        clock = analysis.clock(mixed, self.cache)
        unit = analysis.analyse(mixed, self.cache, clock, whole(clock))
        flags = [s["value"]["flags"] for s in analysis.assemble_shots(clock, [unit])]
        self.assertEqual(len(flags), 5)
        self.assertNotIn("still", flags[0])                      # moving test pattern
        self.assertIn("dark", flags[1])                          # black card: dark and still
        self.assertIn("still", flags[1])
        self.assertIn("still", flags[2])                         # held grey: still, not dark
        self.assertNotIn("dark", flags[2])
        self.assertIn("dark", flags[3])                          # dark but moving
        self.assertNotIn("still", flags[3])
        self.assertIn("clipped_high", flags[4])

    def test_direct_calls_agree_and_one_decode_does_it_all(self):
        with patch.object(media, "_run", wraps=media._run) as run:
            unit = analysis.analyse(self.cfr, self.cache, self.clock, whole(self.clock))
        self.assertEqual(unit["commands"], 1)
        self.assertEqual(run.call_count, 1)
        scenes = media.detect(self.cfr, self.cache, "scenes", threshold=10)
        frames = profiles.picture_frames(self.cfr, self.cache)
        self.assertEqual([round(c["time"], 3) for c in scenes["changes"]], [3.0, 6.0, 9.0])
        motion = unit["measures"]["motion"]
        self.assertEqual(len(motion), len(frames["motion_frames"]))
        for ours, theirs in zip(motion, frames["motion_frames"]):
            if theirs is None:
                self.assertTrue(ours != ours)
            else:
                self.assertLess(abs(ours - theirs), 1e-6)

    def test_ntsc_cuts_agree_with_scene_detection_within_a_frame(self):
        ntsc = FIX["ntsc"]
        clock = analysis.clock(ntsc, self.cache)
        unit = analysis.analyse(ntsc, self.cache, clock, whole(clock))
        direct = [c["time"] for c in media.detect(ntsc, self.cache, "scenes", threshold=10)["changes"]]
        self.assertEqual(len(unit["cuts_us"]), len(direct))
        for ours, theirs in zip(unit["cuts_us"], direct):
            self.assertLessEqual(abs(ours / 1e6 - theirs), 1001 / 30000)

    def test_variable_rate_is_reported_and_cut_still_found(self):
        vfr = FIX["vfr"]
        clock = analysis.clock(vfr, self.cache)
        self.assertTrue(clock["video"]["variable"])
        unit = analysis.analyse(vfr, self.cache, clock, whole(clock))
        self.assertEqual(len(unit["cuts_us"]), 1)
        self.assertLess(abs(unit["cuts_us"][0] - 3_000_000), 34_000)

    def test_clock_starts_agree_with_ffprobe_directly(self):
        offset = FIX["offset"]
        clock = analysis.clock(offset, self.cache)
        listing = subprocess.run([shutil.which("ffprobe"), "-v", "error", "-show_entries", "stream=codec_type,start_time",
                                  "-of", "csv=p=0", str(offset)], capture_output=True, text=True, check=True).stdout.split()
        starts = {line.split(",")[0]: float(line.split(",")[1]) for line in listing}
        origin = min(starts.values())
        self.assertLess(abs(float(clocks_exact(clock["start"])) - origin), 0.001)
        self.assertLess(abs(float(clocks_exact(clock["video"]["start"])) - starts["video"]), 0.001)   # container times, as ffprobe
        self.assertLess(abs(float(clocks_exact(clock["audio"][0]["start"])) - starts["audio"]), 0.001)

    def test_sixty_thousand_one_thousand_is_exact(self):
        clock = analysis.clock(FIX["ntsc60"], self.cache)
        self.assertEqual(clock["video"]["rate"], "60000/1001")
        unit = analysis.analyse(FIX["ntsc60"], self.cache, clock, whole(clock))
        direct = [c["time"] for c in media.detect(FIX["ntsc60"], self.cache, "scenes", threshold=10)["changes"]]
        self.assertEqual(len(unit["cuts_us"]), len(direct))
        for ours, theirs in zip(unit["cuts_us"], direct):
            self.assertLessEqual(abs(ours / 1e6 - theirs), 1001 / 60000)

    def test_offset_origin_keeps_cuts_in_file_time(self):
        offset = FIX["offset"]
        clock = analysis.clock(offset, self.cache)
        self.assertEqual(clock["start"], "2/5")
        self.assertLess(abs(float(clocks_exact(clock["audio"][0]["start"])) - 0.9), 0.05)   # container's own (edit-listed) start
        unit = analysis.analyse(offset, self.cache, clock, whole(clock))
        self.assertEqual(unit["cuts_us"], [3_000_000, 6_000_000, 9_000_000])

    def test_non_ascii_path_is_read(self):
        folder = Path(TEMP.name) / "Vidéo été"
        folder.mkdir(exist_ok=True)
        copy = folder / "clip été.mp4"
        shutil.copyfile(self.cfr, copy)
        clock = analysis.clock(copy, self.cache)
        self.assertEqual(analysis.analyse(copy, self.cache, clock, whole(clock))["cuts_us"], [3_000_000, 6_000_000, 9_000_000])

    def test_corrupt_file_is_refused_by_clock_and_unreadable_when_analysed(self):
        with self.assertRaises(ToolError):
            analysis.clock(FIX["garbage"], self.cache)
        fake = {"duration": "12", "start": "0", "video": {"rate": "30", "variable": False}, "audio": []}
        unit = analysis.analyse(FIX["garbage"], self.cache, fake, whole(fake))
        self.assertEqual(unit["unreadable"], [[0.0, 12.0]])
        self.assertEqual(unit["cuts_us"], [])
        self.assertEqual(unit["observations"][0]["kind"], "unreadable")

    def test_decoded_gap_is_unreadable_and_excluded(self):
        rows = [[Fraction(n, 30), {"YDIF": 1.0, "YAVG": 100.0, "YLOW": 50.0, "YHIGH": 150.0, "SATAVG": 10.0}]
                for n in range(300) if not 100 <= n < 105]
        decoded = {"rows": rows, "edges": [], "crop": {}, "cuts": [], "errors": 0, "palette": b""}
        clock = {"duration": "10", "start": "0", "video": {"rate": "30", "variable": False}, "audio": []}
        with patch.object(analysis, "_decode_picture", return_value=decoded):
            unit = analysis.analyse(self.cfr, self.cache, clock, {"kind": "picture", "core": ["0", "10"], "read": ["0", "10"]})
        gap = [o for o in unit["observations"] if o["kind"] == "unreadable"]
        self.assertEqual(len(gap), 1)
        self.assertAlmostEqual(gap[0]["start"], 100 / 30, delta=1e-5)
        self.assertAlmostEqual(gap[0]["end"], 105 / 30, delta=1e-5)
        self.assertEqual(gap[0]["value"]["reason"], "5 frame(s) not decoded")
        self.assertEqual(len(unit["measures"]["us"]), 295)

    def test_cancellation_happens_before_any_decode(self):
        with patch.object(media, "_run") as run:
            with self.assertRaises(analysis.Cancelled):
                analysis.analyse(self.cfr, self.cache, self.clock, whole(self.clock), cancelled=lambda: True)
        run.assert_not_called()

    def test_units_must_tile_the_file(self):
        partial = {"kind": "picture", "core": ["0", "6"], "measures": self.unit["measures"], "cuts_us": [], "box": None}
        with self.assertRaises(ToolError):
            analysis.assemble_shots(self.clock, [partial])

    def test_unknown_kind_is_refused(self):
        with self.assertRaises(ToolError):
            analysis.analyse(self.cfr, self.cache, self.clock, {"kind": "video", "core": ["0", "1"], "read": ["0", "1"]})


@unittest.skipUnless(HAVE_MEDIA_TOOLS, SKIP_REASON)
class SoundTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cache = cache_dir()
        cls.cfr = FIX["cfr"]
        cls.clock = analysis.clock(cls.cfr, cls.cache)
        cls.unit = analysis.analyse(cls.cfr, cls.cache, cls.clock, whole(cls.clock, "sound"))

    def test_silence_is_measured_between_4_and_8_seconds(self):
        silences = [o for o in self.unit["observations"] if o["kind"] == "silence"]
        self.assertEqual(len(silences), 1)
        self.assertLess(abs(silences[0]["start"] - 4.0), 0.15)
        self.assertLess(abs(silences[0]["end"] - 8.0), 0.15)

    def test_five_second_blocks_match_hand_worked_levels(self):
        blocks = [o for o in self.unit["observations"] if o["kind"] == "sound"]
        self.assertEqual([(b["start"], b["end"]) for b in blocks], [(0.0, 5.0), (5.0, 10.0), (10.0, 12.0)])
        self.assertLess(abs(blocks[0]["value"]["rms_db"] - (-10.0)), 0.5)   # 4 s of a 0.5 sine in 5 s
        self.assertLess(abs(blocks[1]["value"]["rms_db"] - (-13.0)), 0.5)   # 2 s of it in 5 s
        self.assertLess(abs(blocks[2]["value"]["rms_db"] - (-9.03)), 0.5)   # all of it in 2 s
        for block in blocks:   # a peak is never below the rms of the same samples; edges (the gate's cut at 4 s) raise it
            self.assertGreaterEqual(block["value"]["peak_db"], block["value"]["rms_db"] - 1e-9)

    def test_sound_windows_join_into_one_silence_across_edges(self):
        chunks = analysis.windows(self.clock["duration"], core=4, overlap=2)
        units = [analysis.analyse(self.cfr, self.cache, self.clock, {"kind": "sound", "stream": 0, **c}) for c in chunks]
        joined = [o for o in analysis.assemble_sound(units) if o["kind"] == "silence"]
        single = [o for o in self.unit["observations"] if o["kind"] == "silence"]
        self.assertEqual(len(joined), 1)
        self.assertAlmostEqual(joined[0]["start"], single[0]["start"], delta=1e-9)
        self.assertAlmostEqual(joined[0]["end"], single[0]["end"], delta=1e-9)

    def test_delayed_sound_reads_from_its_own_start(self):
        offset = FIX["offset"]
        clock = analysis.clock(offset, self.cache)
        unit = analysis.analyse(offset, self.cache, clock, whole(clock, "sound"))
        late = float(clocks_exact(clock["audio"][0]["start"]) - clocks_exact(clock["start"]))   # sound's start in file time
        self.assertLess(abs(unit["unreadable"][0][1] - late), 0.02)
        blocks = [o for o in unit["observations"] if o["kind"] == "sound"]
        self.assertLess(abs(blocks[0]["start"] - late), 1e-9)
        silence = [o for o in unit["observations"] if o["kind"] == "silence"]
        self.assertLess(abs(silence[0]["start"] - (4.0 + late)), 0.15)
        self.assertLess(abs(silence[0]["end"] - (8.0 + late)), 0.15)

    def test_no_audio_stream_is_unreadable_not_silence(self):
        mixed = FIX["mixed"]
        clock = analysis.clock(mixed, self.cache)
        unit = analysis.analyse(mixed, self.cache, clock, whole(clock, "sound"))
        self.assertEqual(unit["unreadable"], [[0.0, 15.0]])
        self.assertFalse([o for o in unit["observations"] if o["kind"] == "silence"])

    def test_isolated_impulse_is_a_transient_near_its_time(self):
        impulse = FIX["impulse"]
        clock = analysis.clock(impulse, self.cache)
        unit = analysis.analyse(impulse, self.cache, clock, whole(clock, "sound"))
        hits = [o for o in unit["observations"] if o["kind"] == "transient"]
        self.assertTrue(hits)
        self.assertTrue(all(0.98 <= h["start"] <= 1.02 for h in hits))
        self.assertTrue(all(0.0 < h["value"]["strength"] <= 1.0 for h in hits))

    def test_transients_and_silences_equal_the_direct_calls(self):
        with patch.object(media, "_run", wraps=media._run) as run:
            unit = analysis.analyse(self.cfr, self.cache, self.clock, whole(self.clock, "sound"))
        self.assertEqual(unit["commands"], 1)
        self.assertEqual(run.call_count, 1)
        direct = media.transients(self.cfr, self.cache)
        for band in ("low", "mid", "high"):
            ours = sorted(round(o["start"], 3) for o in unit["observations"] if o["kind"] == "transient" and o["value"]["band"] == band)
            theirs = sorted(h["time"] for h in direct["hits"][band])
            self.assertEqual(ours, theirs, band)
        silences = media.detect(self.cfr, self.cache, "silences")["silences"]
        ours_silence = [o for o in self.unit["observations"] if o["kind"] == "silence"]
        self.assertEqual(len(ours_silence), len(silences))
        self.assertLess(abs(ours_silence[0]["start"] - silences[0]["start"]), 0.15)

    def test_delayed_sound_transients_equal_the_direct_call(self):
        offset = FIX["offset"]
        clock = analysis.clock(offset, self.cache)
        unit = analysis.analyse(offset, self.cache, clock, whole(clock, "sound"))
        direct = media.transients(offset, self.cache)
        for band in ("low", "mid", "high"):
            ours = sorted(round(o["start"], 3) for o in unit["observations"] if o["kind"] == "transient" and o["value"]["band"] == band)
            self.assertEqual(ours, sorted(h["time"] for h in direct["hits"][band]), band)

    def test_paired_quiet_and_loud_tracks_differ_by_their_known_gain(self):
        levels = {}
        for name in ("quiet", "loud"):
            clock = analysis.clock(FIX[name], self.cache)
            blocks = [o for o in analysis.analyse(FIX[name], self.cache, clock, whole(clock, "sound"))["observations"] if o["kind"] == "sound"]
            levels[name] = blocks[0]["value"]["rms_db"]
        self.assertLess(abs((levels["loud"] - levels["quiet"]) - 20.0), 0.1)   # 0.5 / 0.05 amplitude

    def test_missing_stream_index_is_refused(self):
        unit = analysis.analyse(self.cfr, self.cache, self.clock, whole(self.clock, "sound", stream=3))
        self.assertEqual(unit["unreadable"], [[0.0, 12.0]])


@unittest.skipUnless(HAVE_MEDIA_TOOLS, SKIP_REASON)
@unittest.skipUnless(HAVE_MEDIA_TOOLS, SKIP_REASON)
class SoundTailTests(unittest.TestCase):
    def test_a_sound_tail_shorter_than_half_a_second_is_unreadable_not_silent_or_missing(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "tail.wav"
            ffmpeg("-f", "lavfi", "-i", "sine=frequency=440:duration=5.2:sample_rate=8000", str(path))
            cache = Path(folder) / "cache"
            clock = analysis.clock(path, cache)
            unit = analysis.analyse(path, cache, clock, {"kind": "sound", "stream": 0, "core": ["0/1", "52/10"], "read": ["0/1", "52/10"]})
        self.assertEqual(unit["unreadable"], [[5.0, 5.2]])
        self.assertEqual([(o["start"], o["end"]) for o in unit["observations"] if o["kind"] == "sound"], [(0.0, 5.0)])


class MotionAndCountTests(unittest.TestCase):
    """A real pan over a still, a held still, a dense action clip; one decode per analysis at NTSC, variable rate and delayed audio."""

    @classmethod
    def setUpClass(cls):
        cls.cache = cache_dir()
        root = Path(TEMP.name) / "motion"
        root.mkdir(exist_ok=True)
        still = root / "still.png"
        ffmpeg("-f", "lavfi", "-i", "testsrc2=s=640x180", "-frames:v", "1", str(still))
        cls.fixtures = {}
        for name, args in {
            "pan": ["-vf", "crop=320:180:'min(320,t*80)':0"],       # the crop slides across the still: a real pan
            "held": ["-vf", "crop=320:180:0:0"],                    # the same still, not moving
            "action": None,                                          # testsrc2 moves in every frame
        }.items():
            target = root / f"{name}.mp4"
            if args is None:
                ffmpeg("-f", "lavfi", "-i", "testsrc2=s=320x180:r=30:d=4", "-c:v", "mpeg4", "-q:v", "2", str(target))
            else:
                ffmpeg("-loop", "1", "-framerate", "30", "-i", str(still), *args, "-t", "4", "-c:v", "mpeg4", "-q:v", "2", str(target))
            cls.fixtures[name] = target

    def unit_of(self, path):
        clock = analysis.clock(path, self.cache)
        return analysis.analyse(path, self.cache, clock, whole(clock)), clock

    def test_a_pan_moves_and_a_held_still_is_still(self):
        pan, clock = self.unit_of(self.fixtures["pan"])
        held, _ = self.unit_of(self.fixtures["held"])
        pan_shot = analysis.assemble_shots(clock, [pan])[0]["value"]
        held_shot = analysis.assemble_shots(clock, [held])[0]["value"]
        self.assertNotIn("still", pan_shot["flags"])
        self.assertIn("still", held_shot["flags"])
        self.assertGreater(pan_shot["motion"], 10 * held_shot["motion"] + 1e-9)

    def test_pan_motion_per_frame_equals_the_direct_call(self):
        pan, _ = self.unit_of(self.fixtures["pan"])
        frames = profiles.picture_frames(self.fixtures["pan"], self.cache)
        motion = list(pan["measures"]["motion"])
        self.assertEqual(len(motion), len(frames["motion_frames"]))
        for ours, theirs in zip(motion, frames["motion_frames"]):
            if theirs is None:
                self.assertTrue(ours != ours)
            else:
                self.assertLess(abs(ours - theirs), 1e-6)

    def test_dense_action_moves_more_than_a_static_interview(self):
        action, clock = self.unit_of(self.fixtures["action"])
        held, _ = self.unit_of(self.fixtures["held"])
        action_shot = analysis.assemble_shots(clock, [action])[0]["value"]
        held_shot = analysis.assemble_shots(clock, [held])[0]["value"]
        self.assertGreater(action_shot["motion"], 10 * held_shot["motion"] + 1e-9)
        self.assertNotIn("still", action_shot["flags"])
        self.assertIn("still", held_shot["flags"])

    def test_each_analysis_is_one_ffmpeg_command_at_ntsc_variable_rate_and_delayed_audio(self):
        cases = {"ntsc": FIX["ntsc"], "vfr": FIX["vfr"], "offset": FIX["offset"]}
        for name, path in cases.items():
            with self.subTest(file=name):
                clock = analysis.clock(path, self.cache)
                with patch.object(media, "_run", wraps=media._run) as run:
                    unit = analysis.analyse(path, self.cache, clock, whole(clock))
                self.assertEqual(run.call_count, unit["commands"])
                self.assertEqual(unit["commands"], 1)
        with patch.object(media, "_run", wraps=media._run) as run:
            clock = analysis.clock(FIX["ntsc"], self.cache)
            unit = analysis.analyse(FIX["ntsc"], self.cache, clock, whole(clock))
            direct = media.detect(FIX["ntsc"], self.cache, "scenes", threshold=10)["changes"]
        self.assertEqual(clock["video"]["rate"], "30000/1001")
        self.assertEqual(len(unit["cuts_us"]), len(direct))
        for ours, theirs in zip(unit["cuts_us"], direct):
            self.assertLessEqual(abs(ours / 1e6 - theirs["time"]), 1001 / 30000)
        frames = profiles.picture_frames(FIX["ntsc"], self.cache)
        for ours, theirs in zip(unit["measures"]["motion"], frames["motion_frames"]):
            if theirs is not None:
                self.assertLess(abs(ours - theirs), 1e-6)


class AssemblyTests(unittest.TestCase):
    def test_averages_leave_out_unavailable_frames(self):
        nan = float("nan")
        self.assertEqual(analysis._mean([1.0, nan, 3.0]), 2.0)
        self.assertIsNone(analysis._mean([nan, nan]))

    def test_shots_need_a_video_clock_and_picture_units(self):
        with self.assertRaises(ToolError):
            analysis.assemble_shots({"duration": "4", "video": None}, [])
        with self.assertRaises(ToolError):
            analysis.assemble_shots({"duration": "4", "video": {"rate": "30", "display_width": 4, "display_height": 4}}, [])

    def test_unreadable_core_yields_shots_without_measures(self):
        clock = {"duration": "4", "video": {"rate": "2", "display_width": 4, "display_height": 4}}
        unit = {"kind": "picture", "core": ["0", "4"], "cuts_us": [], "box": None,
                "measures": {"us": analysis.array("q"), "motion": analysis.array("d"), "luma": analysis.array("d"),
                             "luma_low": analysis.array("d"), "luma_high": analysis.array("d"), "saturation": analysis.array("d"),
                             "detail": analysis.array("d"), "sample_us": analysis.array("q"), "sample_rgb": analysis.array("q")}}
        shots = analysis.assemble_shots(clock, [unit])
        self.assertEqual(len(shots), 1)
        self.assertEqual(shots[0]["value"]["frames"], 0)
        self.assertIsNone(shots[0]["value"]["motion"])


class CancellableRunTests(unittest.TestCase):
    """A cancel kills the child process within the poll interval; a child that ends on its own returns as media._run does."""

    def test_a_cancel_kills_a_running_child_and_raises_cancelled(self):
        import sys
        import time
        started = time.monotonic()
        flips = iter([False] * 3 + [True] * 100)
        with self.assertRaises(analysis.Cancelled):
            analysis._run_cancellable([sys.executable, "-c", "import time; time.sleep(60)"], 120, None, lambda: next(flips))
        self.assertLess(time.monotonic() - started, 5)

    def test_a_finished_child_returns_its_output_and_a_failed_one_raises(self):
        import sys
        done = analysis._run_cancellable([sys.executable, "-c", "print('ok')"], 60, None, lambda: False)
        self.assertEqual(done.stdout.strip(), b"ok")
        with self.assertRaisesRegex(ToolError, "failed"):
            analysis._run_cancellable([sys.executable, "-c", "import sys; sys.exit(3)"], 60, None, lambda: False)


if __name__ == "__main__":
    unittest.main()
