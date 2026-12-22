"""Frame interpolation (cutbridge_interpolate) with a stand-in for RIFE, so no graphics card is needed.

The stand-in follows RIFE's contract: `-i in -o out -m model -n N` writes N images named 00000001.png.. where output 4i is input i and the
others are "generated"; here every generated frame is a flat white image, so a test can tell generated frames from real ones.
"""
import hashlib
from datetime import timedelta
from fractions import Fraction
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from cutbridge import interpolate
from cutbridge.bridge import Bridge, read_json, timestamp, utc_now, write_json
from cutbridge.schemas import ToolError, validate_tool

from test_media import FFMPEG, HAVE_MEDIA_TOOLS, SKIP_REASON, ffmpeg
from test_profiles import alt_ref_webm

FAKE_RIFE = r'''
import shutil, sys
from pathlib import Path
args = sys.argv[1:]
source, target, count = Path(args[args.index("-i") + 1]), Path(args[args.index("-o") + 1]), int(args[args.index("-n") + 1])
frames = sorted(source.glob("*.png"))
factor = count // len(frames)
white = Path(__file__).with_name("white.png")
for j in range(count):
    shutil.copyfile(frames[min(j // factor, len(frames) - 1)] if j % factor == 0 or j // factor >= len(frames) - 1 else white, target / ("%08d.png" % (j + 1)))
sys.stderr.write("[0 Stand-in GPU]  fp16-p/s/a=1/1/1\n")
'''

os.environ.pop("CUTBRIDGE_CACHE_DIR", None)   # a developer's own cache must not receive test files


def mean_luma(video, index):
    """Mean luma (0..255) of one frame, decoded by ffmpeg."""
    done = subprocess.run([FFMPEG, "-v", "error", "-i", str(video), "-vf", f"select=eq(n\\,{index})", "-frames:v", "1", "-pix_fmt", "gray",
                           "-f", "rawvideo", "-"], capture_output=True, check=True)
    return sum(done.stdout) / len(done.stdout)


def probe(video, entry):
    done = subprocess.run([shutil.which("ffprobe"), "-v", "error", "-count_frames", "-select_streams", "v:0", "-show_entries", f"stream={entry}",
                           "-of", "csv=p=0", str(video)], capture_output=True, text=True, check=True)
    return done.stdout.strip()


def starts(video):
    """{codec_type: start_time} of a file's streams."""
    done = subprocess.run([shutil.which("ffprobe"), "-v", "error", "-show_entries", "stream=codec_type,start_time", "-of", "csv=p=0", str(video)],
                          capture_output=True, text=True, check=True)
    return {kind: float(start) for kind, start in (line.split(",") for line in done.stdout.split())}


@unittest.skipUnless(HAVE_MEDIA_TOOLS, SKIP_REASON)
class InterpolationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        base = cls.base = Path(cls.temp.name)
        # 4 s at 30 fps with one hard cut at 2 s (frame 60): a bright pattern, then flat dark red. Sound: a 440 Hz tone.
        cls.source = base / "source.mp4"
        ffmpeg("-f", "lavfi", "-i", "testsrc2=s=160x90:r=30:d=2", "-f", "lavfi", "-i", "color=c=0x400000:s=160x90:r=30:d=2",
               "-f", "lavfi", "-i", "sine=f=440:r=48000:d=4", "-filter_complex", "[0][1]concat=n=2:v=1[v]", "-map", "[v]", "-map", "2:a",
               "-c:v", "mpeg4", "-q:v", "2", "-g", "30", "-c:a", "aac", str(cls.source))
        tools = base / "tools" / "rife"
        tools.mkdir(parents=True)
        (tools / "fake_rife.py").write_text(FAKE_RIFE, encoding="utf-8")
        ffmpeg("-f", "lavfi", "-i", "color=c=white:s=160x90", "-frames:v", "1", str(tools / "white.png"))
        if os.name == "nt":
            cls.rife = tools / "rife-ncnn-vulkan.cmd"
            cls.rife.write_text(f'@"{sys.executable}" "%~dp0fake_rife.py" %*\r\n', encoding="utf-8")
        else:
            cls.rife = tools / "rife-ncnn-vulkan"
            cls.rife.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$(dirname "$0")/fake_rife.py" "$@"\n', encoding="utf-8")
            cls.rife.chmod(0o755)
        cls.home = base / "bridge"
        cls.bridge = Bridge(cls.home)
        cls.digest = hashlib.sha256(cls.source.read_bytes()).hexdigest()

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def setUp(self):
        patcher = patch.dict(os.environ, {"CUTBRIDGE_RIFE": str(self.rife), "CUTBRIDGE_INTERPOLATION_ENCODER": "mpeg4"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_job(self, **arguments):
        receipt = self.bridge.call("cutbridge_interpolate", {"path": str(self.source), **arguments})
        self.assertEqual(receipt["state"], "running")
        for _ in range(600):
            reply = self.bridge.job_status(receipt["job_id"])
            if reply["state"] != "running":
                return receipt, reply
            time.sleep(0.1)
        self.fail("the interpolation job did not finish")

    def test_factor_3_triples_the_frames_copies_the_sound_and_holds_across_the_cut(self):
        output = self.base / "x3.mp4"
        receipt, reply = self.run_job(output=str(output), factor=3)
        self.assertEqual(reply["state"], "completed", reply)
        result = reply["result"]
        self.assertEqual((result["factor"], result["frames_in"], result["frames_out"], result["encoder"], result["gpu"]), (3, 120, 360, "mpeg4", "Stand-in GPU"))
        self.assertEqual((receipt["source_fps"], receipt["output_fps"]), (30.0, 90.0))
        self.assertGreaterEqual(result["cuts"], 1)
        self.assertEqual(probe(output, "r_frame_rate"), "90/1")
        self.assertEqual(probe(output, "nb_read_frames"), "360")
        streams = subprocess.run([shutil.which("ffprobe"), "-v", "error", "-show_entries", "stream=codec_name", "-of", "csv=p=0", str(output)],
                                 capture_output=True, text=True).stdout.split()
        self.assertIn("aac", streams)                       # sound copied, not re-encoded
        self.assertGreater(mean_luma(output, 1), 200)       # a generated frame inside a shot: the stand-in's white image
        self.assertLess(mean_luma(output, 3 * 59 + 1), 200)  # the frames "generated" across the cut are a hold of the last frame before it
        self.assertLess(mean_luma(output, 3 * 59 + 2), 200)
        self.assertEqual(hashlib.sha256(self.source.read_bytes()).hexdigest(), self.digest)   # the source is never written
        self.assertEqual([entry.name for entry in self.base.iterdir() if "cutbridge-interpolation" in entry.name], [])

    def test_blocks_start_at_cuts_and_the_frame_count_still_adds_up(self):
        output = self.base / "x2-blocks.mp4"
        with patch.object(interpolate, "block_size", lambda width, height, factor: 40):
            _, reply = self.run_job(output=str(output), factor=2)
        self.assertEqual(reply["state"], "completed", reply)
        self.assertGreaterEqual(reply["result"]["blocks"], 2)
        self.assertEqual(probe(output, "nb_read_frames"), "240")

    def test_blocks_seek_from_the_files_start(self):
        # Both streams start near 0.5 s (the sound at 0.478 s: AAC priming); every frame has its own luma (30 + 1.5 n), no cut.
        source = self.base / "late-both.mp4"
        ffmpeg("-itsoffset", "0.5", "-f", "lavfi", "-i", "nullsrc=s=160x90:r=30:d=4,geq=lum='30+1.5*N':cb=128:cr=128,format=yuv420p",
               "-itsoffset", "0.5", "-f", "lavfi", "-i", "sine=f=440:r=48000:d=4", "-c:v", "mpeg4", "-q:v", "2", "-g", "30", "-c:a", "aac", str(source))
        found = starts(source)
        lead = found["video"] - min(found.values())
        seeks, real = [], interpolate._ffmpeg

        def recorded(args, timeout, cwd=None):
            if "-ss" in args:
                seeks.append(args[args.index("-ss") + 1])
            return real(args, timeout, cwd)
        output = self.base / "x2-late-both.mp4"
        with patch.object(interpolate, "block_size", lambda width, height, factor: 40), patch.object(interpolate, "_ffmpeg", recorded):
            _, reply = self.run_job(path=str(source), output=str(output), factor=2)
        self.assertEqual(reply["state"], "completed", reply)
        self.assertEqual(reply["result"]["blocks"], 2)   # [0, 40, 120]: no cut, so the last block takes the rest
        self.assertEqual(seeks, [f"{(first - 0.5) / 30 + lead:.6f}" for first in (0, 40)])   # the picture starts 0.022 s in: frame 0 is sought too
        for first in (0, 40, 100):   # output frame 2k is source frame k (the stand-in copies real frames to even places)
            self.assertAlmostEqual(mean_luma(output, 2 * first), mean_luma(source, first), delta=4, msg=f"source frame {first}")

    def late_picture(self, name):
        """The picture starts 0.5 s after the sound, with the hard cut at its frame 60 (file time 2.5 s); interpolated x2."""
        source = self.base / f"{name}.mp4"
        ffmpeg("-f", "lavfi", "-i", "testsrc2=s=160x90:r=30:d=2", "-f", "lavfi", "-i", "color=c=0x400000:s=160x90:r=30:d=2",
               "-f", "lavfi", "-i", "sine=f=440:r=48000:d=5", "-filter_complex", "[0][1]concat=n=2:v=1,setpts=PTS+0.5/TB[v]",
               "-map", "[v]", "-map", "2:a", "-c:v", "mpeg4", "-q:v", "2", "-g", "30", "-c:a", "aac", str(source))
        output = self.base / f"x2-{name}.mp4"
        _, reply = self.run_job(path=str(source), output=str(output), factor=2)
        self.assertEqual(reply["state"], "completed", reply)
        return source, output

    def test_a_picture_that_starts_after_the_sound_holds_across_its_cut(self):
        _, output = self.late_picture("late-picture-cut")
        self.assertLess(mean_luma(output, 2 * 59 + 1), 200)   # a hold across the cut at frame 60, not a generated frame

    def test_a_picture_that_starts_after_the_sound_keeps_its_sync(self):
        source, output = self.late_picture("late-picture-sync")
        before, after = starts(source), starts(output)
        self.assertAlmostEqual(after["video"] - after["audio"], before["video"] - before["audio"], delta=0.03)

    def test_a_picture_shorter_than_its_sound_counts_its_own_frames(self):
        # Matroska holds no frame count, and this file lasts 6 s (its sound) while its picture holds 60 frames.
        source = self.base / "short-picture.mkv"
        ffmpeg("-f", "lavfi", "-i", "testsrc2=s=160x90:r=30:d=2", "-f", "lavfi", "-i", "sine=f=440:r=48000:d=6", "-c:v", "mpeg4", "-q:v", "2",
               "-c:a", "aac", "-f", "matroska", str(source))
        self.assertEqual(interpolate.check(source, self.base / "media-cache", self.base / "short.mp4", 2, self.home)["frames"], 60)

    def test_hidden_frames_are_not_planned(self):
        # VP8 alt-ref packets decode to no picture: blocks follow the decoded frames, not the packets.
        source = self.base / "alt-ref.webm"
        counted = alt_ref_webm(source)
        if counted is None:
            self.skipTest("this FFmpeg has no libvpx encoder")
        frames, packets = counted
        if packets <= frames:
            self.skipTest(f"this libvpx wrote no hidden frame ({packets} packets, {frames} frames)")
        output = self.base / "alt-ref-2x.mp4"
        _, reply = self.run_job(path=str(source), output=str(output), factor=2)
        self.assertEqual((reply["state"], reply["result"]["frames_in"]), ("completed", frames), reply.get("error"))
        self.assertEqual(probe(output, "nb_read_frames"), str(2 * frames))

    def test_block_planning(self):
        self.assertEqual(interpolate.plan_blocks(100, [10, 50, 70], 40), [0, 50, 100])
        self.assertEqual(interpolate.plan_blocks(100, [], 40), [0, 40, 100])
        self.assertEqual(interpolate.plan_blocks(100, [60], 40), [0, 60, 100])
        self.assertEqual(interpolate.plan_blocks(80, [], 40), [0, 80])
        for frames, cuts in ((108_000, []), (108_000, [5, 50_000]), (1000, [990])):   # a long shot without cuts: 30 min at 60 fps
            bounds = interpolate.plan_blocks(frames, cuts, 150)
            self.assertEqual((bounds[0], bounds[-1]), (0, frames))
            self.assertLessEqual(max(z - a for a, z in zip(bounds, bounds[1:])), 300, "no block exceeds twice the size the disk check counts")
        self.assertGreaterEqual(interpolate.block_size(7680, 4320, 6), interpolate.MIN_BLOCK)
        self.assertLessEqual(interpolate.block_size(160, 90, 2), interpolate.MAX_BLOCK)

    def test_a_split_inside_a_shot_is_interpolated_across_but_a_cut_still_holds(self):
        output = self.base / "x2-seams.mp4"
        with patch.object(interpolate, "block_size", lambda width, height, factor: 20):   # blocks [0, 20, 60, 80, 120]: 20 and 80 split a shot
            _, reply = self.run_job(output=str(output), factor=2)
        self.assertEqual((reply["state"], reply["result"]["blocks"]), ("completed", 4), reply)
        self.assertEqual(probe(output, "nb_read_frames"), "240")
        self.assertGreater(mean_luma(output, 2 * 19 + 1), 200)   # between frames 19 and 20: generated, not a held frame (one stutter per split)
        self.assertLess(mean_luma(output, 2 * 59 + 1), 200)      # between frames 59 and 60, the hard cut: still a hold

    def test_an_output_folder_with_an_apostrophe_works(self):
        folder = self.base / "O'Brien"
        folder.mkdir()
        output = folder / "x2.mp4"
        with patch.object(interpolate, "block_size", lambda width, height, factor: 40):   # several chunks to join
            _, reply = self.run_job(output=str(output), factor=2)
        self.assertEqual(reply["state"], "completed", reply)
        self.assertEqual(probe(output, "nb_read_frames"), "240")

    def test_a_failure_served_by_another_process_keeps_the_output_unpublished(self):
        from cutbridge.assets import finish_download
        output = self.base / "served-failure.mp4"
        encode = interpolate._encode

        def poller_gives_up(*args, **kwargs):
            # While the owner still works, a poll in another process finds the job past its deadline and stores a failure.
            for reply in (self.home / "responses").glob("*.json"):
                stored = read_json(reply)
                if stored.get("kind") == "frame_interpolation" and stored.get("state") == "running":
                    finish_download(reply, {"id": stored["id"], "state": "failed", "kind": "frame_interpolation", "error": "lost"})
            return encode(*args, **kwargs)
        with patch.object(interpolate, "_encode", poller_gives_up):
            _, reply = self.run_job(output=str(output), factor=2)   # served failed at once, while the owner still works
            for owner in list(self.bridge._interpolations.values()):
                owner.join(60)
        reply = self.bridge.job_status(reply["id"])
        self.assertEqual((reply["state"], reply["error"]), ("failed", "lost"))
        self.assertFalse(output.exists(), "a job served as failed never publishes its output")
        self.assertEqual([entry.name for entry in self.base.iterdir() if "cutbridge-interpolation" in entry.name], [])

    def test_refusals_come_before_any_work(self):
        output = self.base / "refused.mp4"
        with self.assertRaisesRegex(ToolError, "factor must be 2, 3, 4 or 6"):
            validate_tool("cutbridge_interpolate", {"path": str(self.source), "output": str(output), "factor": 5})
        with self.assertRaisesRegex(ToolError, "must differ"):
            validate_tool("cutbridge_interpolate", {"path": str(self.source), "output": str(self.source), "overwrite": True})
        with self.assertRaisesRegex(ToolError, ".mp4, .m4v, .mov or .mkv"):
            validate_tool("cutbridge_interpolate", {"path": str(self.source), "output": str(self.base / "x.avi")})
        existing = self.base / "existing.mp4"
        existing.write_bytes(b"keep")
        with self.assertRaisesRegex(ToolError, "file exists"):
            validate_tool("cutbridge_interpolate", {"path": str(self.source), "output": str(existing)})
        with tempfile.TemporaryDirectory() as bare, patch.dict(os.environ, {"CUTBRIDGE_RIFE": str(self.base / "missing")}), \
                patch.object(interpolate.shutil, "which", lambda name: None):
            with self.assertRaisesRegex(ToolError, "needs RIFE"):
                interpolate.find_rife(Path(bare) / "bridge")
        self.assertFalse(output.exists())
        self.assertEqual(existing.read_bytes(), b"keep")

    def test_the_panel_choice_decides_when_factor_is_omitted(self):
        def online(choice, age=0):
            write_json(self.home / "heartbeat.json", {"connector": "VEGAS", "version": "0.0.0",
                       "updated_utc": timestamp(utc_now() - timedelta(seconds=age)), "busy": False,
                       "process_id": 1, **({} if choice is None else {"interpolation": choice})})
        output = self.base / "panel.mp4"
        online("off")
        with self.assertRaisesRegex(ToolError, "Off in the CutBridge panel"):
            self.bridge.call("cutbridge_interpolate", {"path": str(self.source), "output": str(output)})
        online(None)
        with self.assertRaisesRegex(ToolError, "cannot be read"):
            self.bridge.call("cutbridge_interpolate", {"path": str(self.source), "output": str(output)})
        online(4, age=600)                                  # stale heartbeat from a closed VEGAS must not launch a job
        with self.assertRaisesRegex(ToolError, "cannot be read"):
            self.bridge.call("cutbridge_interpolate", {"path": str(self.source), "output": str(output)})
        online(2)
        _, reply = self.run_job(output=str(output))
        self.assertEqual((reply["state"], reply["result"]["factor"]), ("completed", 2), reply)
        self.assertEqual(probe(output, "r_frame_rate"), "60/1")
        online("off")                                       # an explicit factor overrides Off: the user asked for this one
        _, reply = self.run_job(output=str(self.base / "override.mp4"), factor=4)
        self.assertEqual((reply["state"], reply["result"]["factor"]), ("completed", 4), reply)

    def test_codec_chooses_the_encoder_and_the_share_warnings(self):
        tried = []

        def fake_ffmpeg(args, timeout):
            tried.append(args[args.index("-c:v") + 1])
            if tried[-1].endswith("_nvenc"):
                raise ToolError("no NVENC")
        with patch.dict(os.environ, {"CUTBRIDGE_INTERPOLATION_ENCODER": ""}), patch.object(interpolate, "_ffmpeg", fake_ffmpeg):
            for codec, expected in (("h264", ["h264_nvenc", "libx264"]), ("hevc", ["hevc_nvenc", "libx265"]),
                                    ("auto", ["hevc_nvenc", "h264_nvenc", "libx264"])):
                tried.clear()
                interpolate._encode("p", Fraction(60), Path("c.mp4"), codec)
                self.assertEqual(tried, expected)
        with self.assertRaisesRegex(ToolError, "codec"):
            validate_tool("cutbridge_interpolate", {"path": str(self.source), "output": str(self.base / "bad.mp4"), "codec": "vp9"})

    def test_a_failing_rife_fails_the_job_and_leaves_nothing_behind(self):
        output = self.base / "broken.mp4"
        broken = self.base / "tools" / "rife-broken"
        broken.mkdir(exist_ok=True)
        script = broken / ("rife-ncnn-vulkan.cmd" if os.name == "nt" else "rife-ncnn-vulkan")
        script.write_text("@exit /b 3\r\n" if os.name == "nt" else "#!/bin/sh\nexit 3\n", encoding="utf-8")
        script.chmod(0o755)
        with patch.dict(os.environ, {"CUTBRIDGE_RIFE": str(script)}):
            _, reply = self.run_job(output=str(output), factor=2)
        self.assertEqual(reply["state"], "failed")
        self.assertIn("RIFE produced 0 of", reply["error"])
        self.assertFalse(output.exists())
        self.assertEqual([entry.name for entry in self.base.iterdir() if "cutbridge-interpolation" in entry.name], [])


if __name__ == "__main__":
    unittest.main()
