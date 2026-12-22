"""Profile of an edit (step D1): synthetic FFmpeg sources with cuts and kicks at known frames. No personal media."""

import json
import os
from fractions import Fraction
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
from datetime import timedelta
from unittest.mock import patch

from cutbridge import media, profiles
from cutbridge.bridge import Bridge, parse_time, read_json, write_json
from cutbridge.schemas import ToolError

FFMPEG = shutil.which("ffmpeg")
HAVE_FFMPEG = bool(FFMPEG and shutil.which("ffprobe"))
KICKS = "0.8*sin(2*PI*60*t)*exp(-40*mod(t-0.25+0.5*100,0.5))*gte(t,0.25)"   # 120 BPM: beats at 0.25 + 0.5 k s
CUT_SECONDS = ("2.25", "4.75", "7.35", "9.75")   # on, on, 100 ms after, on a beat
RATES = ("24000/1001", "30", "60000/1001", "60")
VERDICT = {"good", "bad", "weak", "strong", "poor", "error", "defect", "problem", "wrong", "ok", "quality", "verdict", "score",
           "better", "worse", "should", "must", "late", "early", "sloppy", "clean"}

os.environ.pop("CUTBRIDGE_CACHE_DIR", None)   # a developer's own cache must not receive test files


def words(value):
    """The words of a result as JSON, without its paths and hex ids: those are random, and a run such as "bad" inside one is no
    word the result chose."""
    text = re.sub(r"[0-9a-f]{16,}", "", re.sub(r'"[^"]*(?:\\|/)[^"]*"', '""', json.dumps(value).lower()))
    return set(re.findall(r"[a-z]+", text))


def cuts_at(rate):
    return [round(Fraction(seconds) * Fraction(rate)) for seconds in CUT_SECONDS]


def shifted(path, video_offset, audio_offset):
    """30 fps, cuts at frames 68 and 142, kicks; each stream starting `offset` seconds into the file."""
    video = "nullsrc=s=160x90:r=30:d=12,geq=lum='if(lt(N,68),40,if(lt(N,142),200,40))':cb=128:cr=128,format=yuv420p"
    subprocess.run([FFMPEG, "-v", "error", "-itsoffset", str(video_offset), "-f", "lavfi", "-i", video, "-itsoffset", str(audio_offset),
                    "-f", "lavfi", "-i", f"aevalsrc='{KICKS}':s=44100:d=12", "-c:v", "mpeg4", "-q:v", "2", "-c:a", "pcm_s16le", "-y", str(path)],
                   check=True, capture_output=True, timeout=120)
    return path


def alt_ref_webm(path):
    """4 s of VP8 at 30 fps with hidden alt-ref frames (libvpx, two passes): packets that decode to no picture (measured:
    126 packets, 120 frames). Returns (decoded frames, packets), or None when this FFmpeg has no libvpx encoder."""
    if " libvpx " not in subprocess.run([FFMPEG, "-hide_banner", "-encoders"], capture_output=True, timeout=30).stdout.decode():
        return None
    encode = ["-f", "lavfi", "-i", "testsrc2=s=160x90:r=30:d=4", "-c:v", "libvpx", "-b:v", "150k", "-lag-in-frames", "25",
              "-auto-alt-ref", "1", "-passlogfile", str(path.with_suffix("")), "-an"]
    subprocess.run([FFMPEG, "-v", "error", "-y", *encode, "-pass", "1", "-f", "null", "-"], check=True, capture_output=True, timeout=120)
    subprocess.run([FFMPEG, "-v", "error", "-y", *encode, "-pass", "2", str(path)], check=True, capture_output=True, timeout=120)
    stream = json.loads(subprocess.run([shutil.which("ffprobe"), "-v", "error", "-count_frames", "-count_packets", "-select_streams", "v:0",
                                        "-show_entries", "stream=nb_read_frames,nb_read_packets", "-of", "json", str(path)],
                                       check=True, capture_output=True, timeout=60).stdout)["streams"][0]
    return int(stream["nb_read_frames"]), int(stream["nb_read_packets"])


def make(path, rate, cuts, seconds=12, audio=True):
    """Shots alternating dark and light between the cut frames; 120 BPM kicks when audio."""
    levels = [40 if index % 2 == 0 else 200 for index in range(len(cuts) + 1)]
    expression = str(levels[-1])
    for cut, level in zip(reversed(cuts), reversed(levels[:-1])):
        expression = f"if(lt(N,{cut}),{level},{expression})"
    command = [FFMPEG, "-v", "error", "-f", "lavfi", "-i",
               f"nullsrc=s=160x90:r={rate}:d={seconds},geq=lum='{expression}':cb=128:cr=128,format=yuv420p"]
    if audio:
        command += ["-f", "lavfi", "-i", f"aevalsrc='{KICKS}':s=44100:d={seconds}", "-c:a", "pcm_s16le"]
    subprocess.run([*command, "-c:v", "mpeg4", "-q:v", "2", "-y", str(path)], check=True, capture_output=True, timeout=120)
    return path


class ProfileArithmeticTests(unittest.TestCase):
    """The frame, beat and loudness arithmetic with FFmpeg's answers stubbed, so it runs where FFmpeg is missing (CI)."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop("CUTBRIDGE_OUTPUT_ROOT", None)
        self.bridge = Bridge(Path(self.temp.name) / "bridge")
        self.clip = Path(self.temp.name) / "edit.mov"
        self.clip.write_bytes(b"stubbed")
        # ebur128 logs every 100 ms; the 3.0 s line is missing and the 1.0 s value is nan.
        lines = [f"[Parsed_ebur128_0 @ 0000] t: {tenth / 10:.6f}  TARGET:-23 LUFS    M:{'nan' if tenth == 10 else '-20.0'} S:-20.0"
                 for tenth in range(1, 121) if tenth != 30]
        stubs = {"info": {"duration": 12.0, "streams": [{"type": "video", "fps": 30.0, "nominal_fps": 30.0, "variable_rate": False,
                                                          "frames": 360}, {"type": "audio"}]},
                 "detect": {"truncated": False, "threshold": 10, "changes": [{"time": 2.267, "score": 60}, {"time": 4.733, "score": 60}]},
                 "beat_grid": {"first_beat": 0.25, "beat_seconds": 0.5, "start": 0.0, "end": 12.0}}
        done = subprocess.CompletedProcess([], 0, b"", "\n".join(lines).encode())
        for name, value in (("info", stubs["info"]), ("detect", stubs["detect"]), ("beat_grid", stubs["beat_grid"])):
            stub = patch(f"cutbridge.media.{name}", return_value=value)
            stub.start()
            self.addCleanup(stub.stop)
        for name, value in (("_run", done), ("_tool", "ffmpeg"), ("_key", "0" * 24)):
            stub = patch(f"cutbridge.media.{name}", return_value=value)
            stub.start()
            self.addCleanup(stub.stop)
        cached = patch("cutbridge.media._cached", side_effect=lambda cache, key, build: {**build(None), "cached": False})
        cached.start()
        self.addCleanup(cached.stop)

    def test_cuts_offsets_and_a_loudness_gap(self):
        result = self.bridge.call("cutbridge_profile", {"path": str(self.clip)})
        tracks = result["tracks"]
        self.assertEqual(tracks["cuts"], [68, 142])                     # 2.267 s and 4.733 s at 30 fps
        self.assertEqual(tracks["shot_durations"], [68, 74, 218])
        self.assertEqual([(item["ms"], item["frames"]) for item in tracks["cut_to_beat"]], [(16.7, 0.5), (-16.7, -0.5)])
        # Steps at 0.5, 1.0 (nan reads as the gate), 1.5, 2.0 and 2.5 s; the series stops before the missing 3.0 s step.
        self.assertEqual(tracks["loudness"]["momentary_lufs"], [-20.0, -70.0, -20.0, -20.0, -20.0])
        whole = result["summaries"]["whole"]
        self.assertEqual((whole["cuts"], whole["shots"], whole["shot_frames"]), (2, 3, {"min": 68, "median": 74, "max": 218}))
        self.assertEqual(whole["cut_to_beat_abs_ms"], {"min": 16.7, "median": 16.7, "max": 16.7})

    def late_sound(self, last_tenth):
        """Profile of a file whose sound starts at 2 s: ebur128 logs from 2.1 s, its first three windows not yet full (M -120.7,
        measured), and its log ends at last_tenth / 10 s."""
        lines = [f"[Parsed_ebur128_0 @ 0000] t: {tenth / 10 - 0.00002:.6f}  TARGET:-23 LUFS    M:{'-120.7' if tenth < 24 else '-21.8'} S:-21.8"
                 for tenth in range(21, last_tenth + 1)]
        info = {"duration": 12.0, "streams": [{"type": "video", "fps": 30.0, "nominal_fps": 30.0, "variable_rate": False, "frames": 360,
                                               "start_time": 0.0}, {"type": "audio", "start_time": 2.0, "duration": 10.0}]}
        done = subprocess.CompletedProcess([], 0, b"", "\n".join(lines).encode())
        with patch("cutbridge.media.info", return_value=info), patch("cutbridge.media._run", return_value=done):
            return self.bridge.call("cutbridge_profile", {"path": str(self.clip)})

    def test_a_sound_that_starts_late_keeps_its_loudness_from_its_first_full_window(self):
        result = self.late_sound(120)
        loudness = result["tracks"]["loudness"]
        self.assertEqual((loudness["first_end_seconds"], loudness["momentary_lufs"]), (2.5, [-21.8] * 20))
        self.assertEqual(result["summaries"]["whole"]["momentary_lufs"], {"min": -21.8, "median": -21.8, "max": -21.8})
        self.assertEqual(result["measures"]["loudness"]["version"], 3)
        self.assertNotIn("integrated_lufs", loudness)   # the mocked log has no summary
        # Values are placed by their own time: none in the first two seconds, where nothing was measured.
        self.assertNotIn("momentary_lufs", profiles._summary(0, 60, Fraction(30), [], [], loudness["momentary_lufs"], Fraction(5, 2)))
        self.assertIn("momentary_lufs", profiles._summary(90, 150, Fraction(30), [], [], loudness["momentary_lufs"], Fraction(5, 2)))

    def test_the_file_beats_are_read_where_its_sound_lies(self):
        # 30 s of picture and 10 s of sound from 20 s: the grid is read over file seconds 20-30, not 0-10 (before any sound).
        info = {"duration": 30.0, "streams": [{"type": "video", "fps": 30.0, "nominal_fps": 30.0, "variable_rate": False, "frames": 900,
                                               "start_time": 0.0}, {"type": "audio", "start_time": 20.0, "duration": 10.0}]}

        def grid(path, cache, start=0.0, end=None):
            return {"first_beat": start + 0.25, "beat_seconds": 0.5, "start": start, "end": end}
        with patch("cutbridge.media.info", return_value=info), patch("cutbridge.media.beat_grid", side_effect=grid) as beats:
            result = self.bridge.call("cutbridge_profile", {"path": str(self.clip)})
        self.assertEqual(beats.call_args.kwargs, {"start": 20.0, "end": 30.0})
        measure = result["measures"]["cut_to_beat"]
        self.assertEqual((measure["covered"], measure["first_beat"]), ([20.0, 30.0], 20.25))
        self.assertEqual(result["tracks"]["cut_to_beat"], [])   # both cuts lie before the sound: no offset is measured
        # A sound shorter than 10 s once its late start is counted gives no grid.
        info["streams"][1]["start_time"] = 21.0
        with patch("cutbridge.media.info", return_value=info), patch("cutbridge.media.beat_grid", side_effect=grid) as beats:
            result = self.bridge.call("cutbridge_profile", {"path": str(self.clip)})
        beats.assert_not_called()
        self.assertIn("under 10 s", result["measures"]["cut_to_beat"]["absent"])

    def test_a_music_whose_sound_starts_late_is_read_where_its_sound_lies(self):
        # A 30 s music file whose 10 s of sound start at 20 s, its 0 s playing 1 s into the profiled file.
        late = {"duration": 30.0, "streams": [{"type": "video", "start_time": 0.0}, {"type": "audio", "start_time": 20.0, "duration": 10.0}]}
        music = Path(self.temp.name) / "music.mov"
        music.write_bytes(b"stubbed")
        own = media.info(self.clip, None)

        def info(path, cache):
            return late if Path(path) == music else own

        def grid(path, cache, start=0.0, end=None):
            return {"first_beat": start + 0.25, "beat_seconds": 0.5, "start": start, "end": end}
        with patch("cutbridge.media.info", side_effect=info), patch("cutbridge.media.beat_grid", side_effect=grid) as beats:
            result = self.bridge.call("cutbridge_profile", {"path": str(self.clip), "music": {"path": str(music), "start": 1}})
        self.assertEqual((Path(beats.call_args.args[0]), beats.call_args.kwargs), (music, {"start": 20.0, "end": 30.0}))
        measure = result["measures"]["cut_to_beat"]
        self.assertEqual((measure["beats"], measure["covered"], measure["first_beat"]), ("music", [21.0, 31.0], 21.25))
        late["streams"][1]["duration"] = 9.0   # a 30 s container holding 9 s of sound gives no grid
        with patch("cutbridge.media.info", side_effect=info), patch("cutbridge.media.beat_grid", side_effect=grid) as beats:
            result = self.bridge.call("cutbridge_profile", {"path": str(self.clip), "music": {"path": str(music)}})
        beats.assert_not_called()
        self.assertEqual(result["measures"]["cut_to_beat"]["absent"], "the music lasts 9.0 s; a beat grid needs at least 10 s")

    def test_a_sound_without_a_full_window_has_no_loudness(self):
        result = self.late_sound(23)   # 0.3 s of sound: no window was full
        self.assertNotIn("loudness", result["tracks"])
        self.assertEqual(result["measures"]["loudness"]["absent"], "no 400 ms window of the sound was measured")

    def workspace(self):
        folder = Path(tempfile.mkdtemp(dir=self.temp.name))
        self.bridge.call("cutbridge_direction", {"action": "init", "workspace": str(folder)})
        return folder

    def background(self, folder):
        receipt = self.bridge.call("cutbridge_profile", {"path": str(self.clip), "workspace": str(folder), "background": True})
        return receipt["job_id"], read_json(self.bridge.home / "responses" / f"{receipt['job_id']}.json")

    def stored_profiles(self, folder):
        listed = self.bridge.call("cutbridge_direction", {"action": "list", "workspace": str(folder)})["documents"]
        return [document for document in listed if document["type"] == "profile"]

    def test_a_profile_is_never_stored_after_its_job_was_served_failed(self):
        # A poller finds the job past its deadline while the measurement still runs: in this process after the grace period, in
        # another process (no owner thread there) at the deadline. No time passes: the poller's clock is moved.
        original = profiles.profile
        for poller, late in (("this process", 301), ("another process", 1)):
            with self.subTest(poller=poller):
                folder, gate = self.workspace(), threading.Event()
                with patch("cutbridge.profiles.profile", side_effect=lambda *args, **kwargs: (gate.wait(30), original(*args, **kwargs))[1]):
                    job, response = self.background(folder)
                    polling = self.bridge if poller == "this process" else Bridge(self.bridge.home)
                    with patch("cutbridge.assets.utc_now", return_value=parse_time(response["expires_utc"]) + timedelta(seconds=late)):
                        self.assertEqual(polling.job_status(job)["state"], "failed")
                    entries = sorted(path.name for path in (folder / "journal").iterdir())
                    gate.set()
                    self.bridge._profiles[job].join(30)
                reply = self.bridge.job_status(job)
                self.assertEqual((reply["state"], self.stored_profiles(folder)), ("failed", []))
                self.assertEqual(sorted(path.name for path in (folder / "journal").iterdir()), entries)
                self.assertEqual(list((folder / "documents").iterdir()), [])
                self.assertTrue(self.bridge.call("cutbridge_direction", {"action": "verify", "workspace": str(folder)})["ok"])

    def test_a_background_profile_is_stored_with_its_completed_reply(self):
        folder = self.workspace()
        job, response = self.background(folder)
        # Scene, loudness and beat passes of a file with sound whose container holds its frame count, plus a minute.
        self.assertEqual((parse_time(response["expires_utc"]) - parse_time(response["started_utc"])).total_seconds(), 4260)
        reply = self.bridge.wait(job, 30, 0.05)
        self.assertEqual(reply["state"], "completed", reply)
        (stored,) = self.stored_profiles(folder)
        self.assertEqual((reply["result"]["id"], reply["result"]["seq"]), (stored["id"], stored["seq"]))
        entry = read_json(folder / "journal" / f"{stored['seq']:06d}.json")
        self.assertEqual((entry["kind"], entry["refs"], entry["doc_type"]), ("put", [stored["id"]], "profile"))
        # A profile that cannot be stored completes with not_stored, and the journal is left as it was.
        entries = sorted(path.name for path in (folder / "journal").iterdir())
        with patch("cutbridge.direction.put_server", side_effect=ToolError("A document holds at most 262144 bytes; split it.")):
            job, _ = self.background(folder)
            reply = self.bridge.wait(job, 30, 0.05)
        self.assertEqual((reply["state"], "262144" in reply["result"]["not_stored"], "id" in reply["result"]), ("completed", True, False))
        self.assertEqual(sorted(path.name for path in (folder / "journal").iterdir()), entries)

    def test_a_background_profile_budget_counts_the_picture_pass(self):
        meta = media.info(self.clip, None)
        video = meta["streams"][0]
        self.assertEqual(profiles.job_seconds(meta, video, None, True) - profiles.job_seconds(meta, video, None), 1800)

    def test_a_background_profile_budget_counts_a_decoded_frame_count(self):
        info = {"duration": 12.0, "streams": [{"type": "video", "fps": 30.0, "nominal_fps": 30.0, "variable_rate": False, "frames": None},
                                              {"type": "audio"}]}
        with patch("cutbridge.media.info", return_value=info):
            job, response = self.background(self.workspace())
            self.bridge.wait(job, 30, 0.05)
        self.assertEqual((parse_time(response["expires_utc"]) - parse_time(response["started_utc"])).total_seconds(), 4260 + 1800)

    def test_a_profile_that_cannot_be_stored_is_still_returned(self):
        folder = Path(self.temp.name) / "direction"
        folder.mkdir()
        self.bridge.call("cutbridge_direction", {"action": "init", "workspace": str(folder)})
        with patch("cutbridge.direction.put_server", side_effect=ToolError("A document holds at most 262144 bytes; split it.")):
            result = self.bridge.call("cutbridge_profile", {"path": str(self.clip), "workspace": str(folder)})
        self.assertEqual(result["tracks"]["cuts"], [68, 142])
        self.assertIn("262144", result["not_stored"])
        self.assertNotIn("id", result)


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg and ffprobe are not on PATH")
class ProfileTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temp.name)
        cls.clips = {rate: make(cls.root / f"cuts-{index}.mov", rate, cuts_at(rate)) for index, rate in enumerate(RATES)}
        cls.mute = make(cls.root / "mute.mov", "30", cuts_at("30"), audio=False)
        cls.music = cls.root / "music.wav"
        subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", f"aevalsrc='{KICKS}':s=44100:d=12", "-y", str(cls.music)],
                       check=True, capture_output=True, timeout=60)
        cls.late_sound = shifted(cls.root / "late-sound.mov", 0, 0.2)
        cls.late_picture = shifted(cls.root / "late-picture.mov", 0.3, 0)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def setUp(self):
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop("CUTBRIDGE_OUTPUT_ROOT", None)
        self.home = Path(tempfile.mkdtemp(dir=self.root)) / "bridge"
        self.bridge = Bridge(self.home)

    def profile(self, path, **arguments):
        return self.bridge.call("cutbridge_profile", {"path": str(path), **arguments})

    def test_picture_measures_motion_light_and_palette_without_counting_cuts_as_motion(self):
        plain = self.profile(self.clips["30"])
        self.assertNotIn("picture", {**plain["tracks"], **plain["measures"]})
        self.assertNotIn("average_shot_seconds", plain["summaries"]["whole"])
        result = self.profile(self.clips["30"], picture=True)
        track, whole = result["tracks"]["picture"], result["summaries"]["whole"]
        self.assertEqual({len(track[name]) for name in profiles.PICTURE}, {24})       # 12 s in steps of 0.5 s
        self.assertEqual((track["step_seconds"], result["measures"]["picture"]["version"]), (0.5, 1))
        self.assertLess(max(track["motion"]), 1, "still shots: the jumps at the cuts are no motion")
        self.assertAlmostEqual(track["luma"][1], 28, delta=2)                          # stored 40 is 28 of 255
        self.assertAlmostEqual(track["luma"][6], 214, delta=2)
        self.assertEqual(whole["average_shot_seconds"], round(12 / 5, 2))
        for item in whole["palette"]:   # greys, within the rounding of 8-bit YUV
            channels = [int(item["color"][at:at + 2], 16) for at in (1, 3, 5)]
            self.assertLessEqual(max(channels) - min(channels), 4, item)
        self.assertAlmostEqual(sum(item["share"] for item in whole["palette"]), 1, delta=0.02)
        self.assertEqual(plain["tracks"], {key: value for key, value in result["tracks"].items() if key != "picture"})
        with patch("cutbridge.media._run", side_effect=AssertionError("measured again")):
            self.assertEqual(self.profile(self.clips["30"], picture=True)["tracks"]["picture"], track)
        self.assertEqual(words(result) & VERDICT, set())

    def test_picture_follows_what_moves_and_its_colours(self):
        # Two still seconds of red, then two of a moving pattern; 24 fps, so a step holds 12 frames.
        path = self.root / "red-then-moving.mkv"
        subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=c=0xc02020:s=320x180:r=24:d=2", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=24:d=2",
                        "-filter_complex", "[1]noise=alls=60:allf=t,format=yuv420p[m];[0]format=yuv420p[a];[a][m]concat=n=2[v]", "-map", "[v]",
                        "-c:v", "ffv1", "-y", str(path)], check=True, capture_output=True, timeout=60)
        result = self.profile(path, picture=True)
        motion = result["tracks"]["picture"]["motion"]
        self.assertEqual(len(motion), 8)
        self.assertLess(max(motion[:4]), 0.5)
        self.assertGreater(min(motion[4:]), 5)
        first = result["summaries"]["whole"]["palette"][0]
        red, green, blue = (int(first["color"][at:at + 2], 16) for at in (1, 3, 5))
        self.assertTrue(abs(red - 0xc0) <= 6 and abs(green - 0x20) <= 6 and abs(blue - 0x20) <= 6 and 0.45 <= first["share"] <= 0.6, first)

    def test_a_cold_picture_is_one_decoding_pass_that_seeds_the_scenes_and_the_count(self):
        # The clip is a Matroska copy: no frame count in the container, so the one pass must supply it.
        path = self.root / "one-pass.mkv"
        subprocess.run([FFMPEG, "-v", "error", "-i", str(self.clips["30"]), "-c", "copy", "-y", str(path)], check=True, capture_output=True, timeout=60)
        cache = self.bridge.media_cache()
        calls = []
        original = media._run

        def spy(command, timeout, cwd=None):
            calls.append(" ".join(map(str, command)))
            return original(command, timeout, cwd=cwd)
        with patch("cutbridge.media._run", side_effect=spy):
            result = self.profile(path, picture=True)
        video_passes = [call for call in calls if "0:v:0" in call and "-filter_complex" in call]
        self.assertEqual(len(video_passes), 1, calls)
        self.assertIn("scdet", video_passes[0])
        self.assertFalse(any("count_frames" in call for call in calls), calls)
        probe = json.loads(subprocess.run([shutil.which("ffprobe"), "-v", "error", "-count_frames", "-select_streams", "v:0", "-show_entries",
                                           "stream=nb_read_frames", "-of", "json", str(path)], check=True, capture_output=True).stdout)
        self.assertEqual(result["frames"], int(probe["streams"][0]["nb_read_frames"]))
        self.assertEqual(result["frames_source"], "decoded")
        # The scenes the pass seeded are the ones media.detect gives: same file, same threshold.
        entry = cache / f"{media.scenes_key(path, media.info(path, cache))}.json"
        seeded = json.loads(entry.read_text("utf-8"))
        entry.unlink()   # so that detect measures the file itself
        direct = media.detect(path, cache, "scenes")
        self.assertEqual({key: seeded[key] for key in ("changes", "count", "truncated", "short_shots")},
                         {key: direct[key] for key in ("changes", "count", "truncated", "short_shots")})

    def test_the_integrated_loudness_is_the_one_of_the_loudness_measure(self):
        result = self.profile(self.clips["30"], picture=True)
        measured = media.loudness(self.clips["30"], self.bridge.media_cache())["ranges"][0]["integrated_lufs"]
        self.assertAlmostEqual(result["tracks"]["loudness"]["integrated_lufs"], measured, delta=0.1)
        self.assertEqual(result["measures"]["loudness"]["version"], 3)

    def test_a_step_with_only_cut_frames_has_no_motion(self):
        path = make(self.root / "two-fps.mov", "2", [1, 2, 3], seconds=2, audio=False)
        with patch("cutbridge.media.detect", return_value={"truncated": False, "threshold": 10, "changes": [{"time": at / 2, "score": 60} for at in (1, 2, 3)]}):
            result = self.profile(path, picture=True)
        self.assertEqual(result["tracks"]["picture"]["motion"], [None] * 4)
        self.assertNotIn("motion", result["summaries"]["whole"])
        self.assertIn("luma", result["summaries"]["whole"])

    def test_picture_is_summarised_per_sequence_and_stored(self):
        folder = self.root / "picture-direction"
        self.bridge.call("cutbridge_direction", {"action": "init", "workspace": str(folder)})
        call = lambda **arguments: self.bridge.call("cutbridge_direction", {"workspace": str(folder), **arguments})
        intention = call(action="put", document={"cutbridge_doc": {"type": "intention", "version": 1}, "stance": "Dark, then light.", "sequences": [
            {"range": {"start": 0, "end": 60}, "purpose": "Dark."}, {"range": {"start": 75, "end": 135}, "purpose": "Light."}]})
        call(action="seal", id=intention["id"], timeline={"rate": "30/1", "length": 360})
        result = self.profile(self.clips["30"], picture=True, workspace=str(folder), intention=intention["id"])
        dark, light = result["summaries"]["sequences"]
        self.assertTrue(dark["luma"]["max"] < 40 < 200 < light["luma"]["min"], (dark, light))
        self.assertNotIn("palette", dark)
        self.assertEqual(call(action="get", id=result["id"])["document"]["tracks"]["picture"], result["tracks"]["picture"])

    def test_picture_summarises_short_sequences_and_non_half_second_clips(self):
        short_clip = make(self.root / "short-1p2s.mov", "30", [18], seconds=1.2, audio=False)
        folder = self.root / "short-picture-direction"
        self.bridge.call("cutbridge_direction", {"action": "init", "workspace": str(folder)})
        call = lambda **arguments: self.bridge.call("cutbridge_direction", {"workspace": str(folder), **arguments})
        intention = call(action="put", document={"cutbridge_doc": {"type": "intention", "version": 1}, "stance": "Short cut.", "sequences": [
            {"range": {"start": 6, "end": 27}, "purpose": "0.2 s to 0.9 s."}]})
        call(action="seal", id=intention["id"], timeline={"rate": "30/1", "length": 36})
        result = self.profile(short_clip, picture=True, workspace=str(folder), intention=intention["id"])
        self.assertEqual(len(result["tracks"]["picture"]["luma"]), 3)   # 0..0.5, 0.5..1.0, 1.0..1.2
        self.assertIn("luma", result["summaries"]["whole"])
        self.assertIn("motion", result["summaries"]["whole"])
        seq = result["summaries"]["sequences"][0]
        self.assertIn("luma", seq)
        self.assertIn("motion", seq)
        self.assertIn("saturation", seq)

    def test_cuts_are_exact_to_the_frame_at_each_rate(self):
        for rate, clip in self.clips.items():
            with self.subTest(rate=rate):
                result = self.profile(clip)
                exact = Fraction(rate)
                self.assertEqual(result["rate"], f"{exact.numerator}/{exact.denominator}")
                self.assertEqual(result["tracks"]["cuts"], cuts_at(rate))
                shots = result["tracks"]["shot_durations"]
                self.assertEqual(sum(shots), result["frames"])
                self.assertEqual(shots[1:-1], [b - a for a, b in zip(cuts_at(rate), cuts_at(rate)[1:])])
                whole = result["summaries"]["whole"]
                self.assertEqual((whole["cuts"], whole["shots"], whole["frames"]), (4, 5, result["frames"]))

    def test_cut_to_beat_offsets_in_milliseconds_and_frames(self):
        for rate, clip in self.clips.items():
            with self.subTest(rate=rate):
                result = self.profile(clip)
                exact = Fraction(rate)
                offsets = result["tracks"]["cut_to_beat"]
                self.assertEqual([item["cut"] for item in offsets], cuts_at(rate))
                for item, seconds, beat in zip(offsets, CUT_SECONDS, ("2.25", "4.75", "7.25", "9.75")):
                    expected = float((Fraction(item["cut"]) / exact - Fraction(beat)) * 1000)   # the frame's own distance to the beat
                    self.assertAlmostEqual(item["ms"], expected, delta=12)
                    self.assertAlmostEqual(item["frames"], item["ms"] / 1000 * float(exact), delta=0.02)
                self.assertGreater(offsets[2]["ms"], 60)   # the cut placed 100 ms after a beat (the frame grid moves it a little)
                self.assertEqual(result["measures"]["cut_to_beat"]["beats"], "file")
                self.assertAlmostEqual(result["measures"]["cut_to_beat"]["bpm"], 120, delta=0.1)

    def test_loudness_curve_every_half_second(self):
        loudness = self.profile(self.clips["30"])["tracks"]["loudness"]
        self.assertEqual(loudness["step_seconds"], 0.5)
        self.assertIn(len(loudness["momentary_lufs"]), (23, 24))
        self.assertTrue(all(-70 <= value <= 0 for value in loudness["momentary_lufs"]))
        self.assertGreater(max(loudness["momentary_lufs"]), -40)

    def test_rerun_in_a_fresh_cache_gives_the_same_profile(self):
        first = self.profile(self.clips["60000/1001"])
        other = Bridge(Path(tempfile.mkdtemp(dir=self.root)) / "bridge")
        second = other.call("cutbridge_profile", {"path": str(self.clips["60000/1001"])})
        self.assertEqual({key: first[key] for key in ("rate", "frames", "tracks", "summaries", "measures")},
                         {key: second[key] for key in ("rate", "frames", "tracks", "summaries", "measures")})

    def test_no_field_or_word_expresses_a_verdict(self):
        self.assertEqual(words(self.profile(self.clips["30"])) & VERDICT, set())

    def test_music_gives_the_beats_and_a_silent_file_has_no_loudness(self):
        alone = self.profile(self.mute)
        self.assertNotIn("cut_to_beat", alone["tracks"])
        self.assertNotIn("loudness", alone["tracks"])
        self.assertIn("absent", alone["measures"]["loudness"])
        # The music's 0 s plays at 0.1 s: beats at 0.35 + 0.5 k. Frame 68 (2.2667 s) is 83.3 ms before 2.35 s.
        result = self.profile(self.mute, music={"path": str(self.music), "start": 0.1})
        self.assertEqual(result["measures"]["cut_to_beat"]["beats"], "music")
        self.assertAlmostEqual(result["tracks"]["cut_to_beat"][0]["ms"], -83.3, delta=12)
        # A music whose sound starts 0.2 s into it, its 0 s at this file's 0 s: beats at 0.45 + 0.5 k s, read where the sound lies.
        late = self.profile(self.mute, music={"path": str(self.late_sound)})
        self.assertAlmostEqual(late["tracks"]["cut_to_beat"][0]["ms"], -183.3, delta=12)
        self.assertAlmostEqual(late["measures"]["cut_to_beat"]["covered"][0], 0.2, delta=0.001)

    def test_mixed_rate_sequences_and_stored_profile(self):
        folder = self.root / f"direction-{os.getpid()}"
        folder.mkdir()
        call = lambda **arguments: self.bridge.call("cutbridge_direction", {"workspace": str(folder), **arguments})
        call(action="init")
        intention = call(action="put", document={"cutbridge_doc": {"type": "intention", "version": 1}, "stance": "Two halves.",
                                                 "sequences": [{"range": {"start": 0, "end": 300}, "purpose": "Set up."},
                                                               {"range": {"start": 300, "end": 719}, "purpose": "Pay off."}]})
        call(action="seal", id=intention["id"], timeline={"rate": "60000/1001", "length": 719})
        # A 60 fps render of a 59.94 timeline: frame 300 of the timeline is 5.005 s, frame 300.3 of the file, snapped to 300.
        result = self.bridge.call("cutbridge_profile", {"path": str(self.clips["60"]), "workspace": str(folder),
                                                        "intention": intention["id"]})
        first, second = result["summaries"]["sequences"]
        self.assertEqual((first["id"], first["start"], first["end"], first["cuts"]), (intention["assigned"]["sequences"][0], 0, 300, 2))
        self.assertEqual((second["start"], second["end"], second["cuts"]), (300, 720, 2))
        stored = call(action="get", id=result["id"])
        self.assertEqual(stored["document"]["cutbridge_doc"], {"type": "profile", "version": 1})
        self.assertEqual(stored["document"]["tracks"], result["tracks"])
        self.assertEqual(stored["document"]["target"]["modified_ns"], str(self.clips["60"].stat().st_mtime_ns))
        self.assertTrue(call(action="verify")["ok"])
        self.assertEqual(read_json(folder / "journal" / f"{result['seq']:06d}.json")["doc_type"], "profile")

    def test_streams_that_start_at_different_times(self):
        # Sound 0.2 s late: beats at 0.45 + 0.5 k s from the first frame. Frame 68 (2.267 s) is 183 ms before 2.45 s,
        # frame 142 (4.733 s) 217 ms before 4.95 s; without the shift they would read +17 and -17 ms.
        late_sound = self.profile(self.late_sound)
        self.assertEqual(late_sound["tracks"]["cuts"], [68, 142])
        # The window ending at 0.5 s holds 0.3 s of sound (ebur128: -120.7, read -70 before): the first full one ends at 1.0 s.
        self.assertEqual(late_sound["tracks"]["loudness"]["first_end_seconds"], 1.0)
        for item, expected in zip(late_sound["tracks"]["cut_to_beat"], (-183.3, -216.7)):
            self.assertAlmostEqual(item["ms"], expected, delta=12)
        # Picture 0.3 s late: cuts still counted from the first frame; the file's own beats are not offered.
        late_picture = self.profile(self.late_picture)
        self.assertEqual(late_picture["tracks"]["cuts"], [68, 142])
        self.assertNotIn("cut_to_beat", late_picture["tracks"])
        self.assertIn("picture starts 0.3 s after the sound", late_picture["measures"]["cut_to_beat"]["absent"])
        self.assertAlmostEqual(late_picture["tracks"]["loudness"]["first_end_seconds"], 0.2)

    def test_a_picture_shorter_than_its_sound_is_counted_by_its_own_frames(self):
        # Matroska holds no frame count, and this file lasts 6 s (its sound) while its picture lasts 2 s: 60 frames, cut at 30.
        path = self.root / "short-picture.mkv"
        subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "nullsrc=s=160x90:r=30:d=2,geq=lum='if(lt(N,30),40,200)':cb=128:cr=128,format=yuv420p",
                        "-f", "lavfi", "-i", f"aevalsrc='{KICKS}':s=44100:d=6", "-c:v", "mpeg4", "-q:v", "2", "-c:a", "pcm_s16le", "-f", "matroska",
                        "-y", str(path)], check=True, capture_output=True, timeout=60)
        # A packet count cached by an earlier version is never read again (and its file is left to pruning).
        legacy = self.bridge.media_cache() / f"{media._key(path, 'video_frames')}.json"
        legacy.parent.mkdir(parents=True, exist_ok=True)
        write_json(legacy, {"kind": "video_frames", "frames": 999})
        result = self.profile(path)
        self.assertEqual((result["frames"], result["frames_source"], result["measures"]["shot_durations"]),
                         (60, "decoded", {"version": 3, "frames_source": "decoded"}))
        self.assertTrue(legacy.is_file())
        self.assertEqual((result["tracks"]["cuts"], result["tracks"]["shot_durations"]), ([30], [30, 30]))
        with self.assertRaisesRegex(ToolError, "not all inside the file"):
            self.bridge.call("cutbridge_evidence", {"kind": "clip", "path": str(path), "start_frame": 55, "frames": 10})
        # A container that holds the count is read, never counted.
        counted = make(self.root / "counted.mp4", "30", cuts_at("30"), audio=False)
        run = media._run

        def no_count(command, *args, **kwargs):
            self.assertFalse({"-count_packets", "-count_frames"} & set(command))
            return run(command, *args, **kwargs)
        with patch.object(media, "_run", no_count):
            result = self.profile(counted)
        self.assertEqual((result["frames"], result["frames_source"]), (360, "container"))

    def test_hidden_frames_are_not_counted(self):
        path = self.root / "alt-ref.webm"
        counted = alt_ref_webm(path)
        if counted is None:
            self.skipTest("this FFmpeg has no libvpx encoder")
        frames, packets = counted
        if packets <= frames:
            self.skipTest(f"this libvpx wrote no hidden frame ({packets} packets, {frames} frames)")
        result = self.profile(path)
        self.assertEqual((result["frames"], result["frames_source"], sum(result["tracks"]["shot_durations"])), (frames, "decoded", frames))
        clip = self.bridge.call("cutbridge_evidence", {"kind": "clip", "path": str(path), "start_frame": frames - 5, "frames": 5, "width": 160})
        self.assertEqual((clip["start_frame"], clip["frames"]), (frames - 5, 5))
        with self.assertRaisesRegex(ToolError, f"frames 0 to {frames - 1}"):
            self.bridge.call("cutbridge_evidence", {"kind": "clip", "path": str(path), "start_frame": frames - 4, "frames": 5, "width": 160})

    def test_music_too_short_for_a_beat_grid_leaves_the_rest_of_the_profile(self):
        short = make(self.root / "short.mov", "30", [60], seconds=5, audio=False)
        music = self.root / "music-5s.wav"
        subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", f"aevalsrc='{KICKS}':s=44100:d=5", "-y", str(music)],
                       check=True, capture_output=True, timeout=60)
        result = self.profile(short, music={"path": str(music)})
        self.assertEqual(result["tracks"]["cuts"], [60])
        self.assertNotIn("cut_to_beat", result["tracks"])
        self.assertEqual(result["measures"]["cut_to_beat"]["absent"], "the music lasts 5.0 s; a beat grid needs at least 10 s")
        self.assertNotIn("covered", result["measures"]["cut_to_beat"])
        with self.assertRaisesRegex(ToolError, "no audio"):   # music without a sound track is an error, not an absence
            self.profile(short, music={"path": str(self.mute)})
        covered = self.profile(self.mute, music={"path": str(self.music), "start": 0.1})["measures"]["cut_to_beat"]
        self.assertEqual((covered["version"], covered["covered"]), (2, [0.1, 12.1]))

    def test_background_profile_is_a_job_with_the_same_result(self):
        folder = self.root / f"background-{os.getpid()}"
        folder.mkdir()
        self.bridge.call("cutbridge_direction", {"action": "init", "workspace": str(folder)})
        with self.assertRaisesRegex(ToolError, "no intention abc"):   # refused before a job exists
            self.profile(self.clips["30"], workspace=str(folder), intention="abc", background=True)
        self.assertEqual(list((self.home / "responses").glob("*.json")), [])
        receipt = self.profile(self.clips["30"], workspace=str(folder), background=True)
        self.assertEqual(receipt["state"], "running")
        reply = self.bridge.wait(receipt["job_id"], 120, 0.1)
        self.assertEqual((reply["state"], reply["kind"]), ("completed", "profile"))
        direct = self.profile(self.clips["30"])
        self.assertEqual(reply["result"]["tracks"], direct["tracks"])
        stored = self.bridge.call("cutbridge_direction", {"action": "get", "workspace": str(folder), "id": reply["result"]["id"]})
        self.assertEqual(stored["document"]["cutbridge_doc"]["type"], "profile")

    def test_refusals(self):
        with patch("cutbridge.media.info", return_value={"duration": 12.0, "streams": [{"type": "video", "fps": 30.2, "nominal_fps": 30,
                                                                                         "variable_rate": True}]}):
            with self.assertRaisesRegex(ToolError, "variable frame rate"):
                self.profile(self.clips["30"])
        with self.assertRaisesRegex(ToolError, "video stream"):
            self.profile(self.music)
        for arguments, pattern in (({"intention": "abc"}, "needs the workspace"), ({"region_start": 1}, "pass intention"),
                                   ({"music": {"path": str(self.root / "missing.wav")}}, "does not exist")):
            with self.subTest(arguments=arguments), self.assertRaisesRegex(ToolError, pattern):
                self.profile(self.clips["30"], **arguments)


if __name__ == "__main__":
    unittest.main()
