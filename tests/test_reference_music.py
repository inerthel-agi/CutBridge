"""Reference music (lot L, task L4): cut-to-beat offsets and sections read from music.py's pulse, with the uncertainty it reports.

Synthetic FFmpeg media with clicks at known beats and cuts at known offsets, in temporary folders; skipped without FFmpeg.
"""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from cutbridge import direction
from cutbridge.bridge import Bridge

FFMPEG = shutil.which("ffmpeg")
HAVE_FFMPEG = bool(FFMPEG and shutil.which("ffprobe"))
SKIP_REASON = "FFmpeg and ffprobe are required"
CLICKS = "aevalsrc='0.9*sin(2*PI*1000*t)*gte(t,0.4)*lt(mod(t,0.5),0.02)':s=8000:d=12"   # 120 BPM: a click every 0.5 s from 0.5 s
TEMPO = ("aevalsrc='0.9*sin(2*PI*1000*t)*(lt(t,6)*gte(t,0.6)*lt(mod(t,0.6667),0.02)+gte(t,6.5)*lt(mod(t-6,0.5),0.02))':s=8000:d=12")
# A first shot of 0.6 s, then 0.5 s shots: every cut lies 0.1 s after a click, so the cut-to-beat offset is 100 ms.
CUT_STEPS = [("red", 0.6)] + [("blue", 0.5), ("white", 0.5)] * 11
FIX = {}
TEMP = None


def ffmpeg(*args):
    subprocess.run([FFMPEG, "-v", "error", "-y", *args], check=True)


def clicked(path, spec, sound):
    """Solid shots (colour, seconds) with the audio of the FFmpeg source `sound`, ending with the shortest stream. At 10 fps every cut
    of these fixtures (0.1 s steps) still falls on a frame, with fewer frames to decode."""
    parts = [f"color=c={colour}:s=320x180:r=10:d={seconds},format=yuv420p[v{k}]" for k, (colour, seconds) in enumerate(spec)]
    graph = ";".join(parts) + ";" + "".join(f"[v{k}]" for k in range(len(spec))) + f"concat=n={len(spec)}:v=1:a=0[v]"
    ffmpeg("-f", "lavfi", "-i", sound, "-filter_complex", graph, "-map", "[v]", "-map", "0:a", "-shortest", "-c:a", "aac",
           "-c:v", "mpeg4", "-q:v", "2", str(path))
    return path


def setUpModule():
    global TEMP
    if not HAVE_FFMPEG:
        return
    TEMP = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    root = Path(TEMP.name)
    FIX["clicked"] = clicked(root / "clicked.mp4", CUT_STEPS, CLICKS)                       # 120 BPM clicks under cuts 100 ms after beats
    FIX["silent"] = clicked(root / "silent.mp4", CUT_STEPS, "anullsrc=r=8000:cl=mono:d=12")   # the same cuts, no sound
    FIX["stem"] = root / "clicks.wav"                                                       # the clicks alone, as a music stem
    ffmpeg("-f", "lavfi", "-i", CLICKS, str(FIX["stem"]))
    FIX["tempo"] = clicked(root / "tempo.mp4", [("red", 6), ("blue", 6)], TEMPO)            # 90 BPM, then 120 BPM


def tearDownModule():
    if TEMP is not None:
        TEMP.cleanup()


@unittest.skipUnless(HAVE_FFMPEG, SKIP_REASON)
class MusicOfReferences(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop("CUTBRIDGE_OUTPUT_ROOT", None)
        os.environ.pop("CUTBRIDGE_HOME", None)
        os.environ["CUTBRIDGE_CACHE_DIR"] = str(TEMP.name) + os.sep + "cache"
        self.bridge = Bridge(self.root / "bridge")
        self.folder = self.root / "edit" / "reference"
        self.folder.mkdir(parents=True)
        self.bridge.call("cutbridge_direction", {"action": "init", "workspace": str(self.folder)})
        self.media = self.root / "Media"
        self.media.mkdir()

    def call(self, action, **request):
        return self.bridge.call("cutbridge_reference", {"action": action, "workspace": str(self.folder), "request": request})

    def reference(self, name, source):
        """A traits reference of a copy of the fixture: (reference id, path)."""
        path = self.media / name
        shutil.copyfile(source, path)
        return self.call("add", path=str(path), allowed_use="traits")["reference"], path

    def music(self, ref, **request):
        """The music measures of the reference's analysis, measured now."""
        workspace = direction.Workspace(self.folder, self.bridge.home)
        analysis_id = self.call("measure", reference=ref, **request)["analysis"]
        document, modified = workspace.read(analysis_id, workspace.index()[analysis_id])
        self.assertFalse(modified)
        return document["measures"]["music"]

    def test_cut_to_beat_offsets_are_read_from_the_pulse_at_their_known_distance(self):
        ref, _path = self.reference("clicked.mp4", FIX["clicked"])
        music = self.music(ref)
        self.assertGreaterEqual(music["cut_to_beat_ms"]["n"], 15, music)
        self.assertLessEqual(abs(music["cut_to_beat_ms"]["p50"] - 100.0), 40.0, music)   # every cut lies 0.1 s after a click
        self.assertLessEqual(abs(music["pulse"]["bpm"][0] - 120.0), 2.0, music)
        self.assertEqual(music["tempo"], "one tempo")
        self.assertEqual(music["source"], "mixed track")
        self.assertEqual(set(music["pulse"]["confidence"]), {"high", "medium", "low"})   # the uncertainty music reports, as counts
        self.assertGreaterEqual(music["pulse"]["uncovered_seconds"], 0.0)
        self.assertTrue(all(item["origin"] == "inferred" for item in music["sections"]))   # a section is a guess until a person labels it

    def test_a_silent_reference_says_no_pulse_and_its_cuts_are_not_measured(self):
        ref, _path = self.reference("silent.mp4", FIX["silent"])
        music = self.music(ref)
        self.assertIsNone(music["cut_to_beat_ms"])
        self.assertTrue(music["reason"].startswith("no pulse"), music)

    def test_a_user_music_stem_supplies_the_beats_of_a_silent_reference(self):
        ref, _path = self.reference("silent-stem.mp4", FIX["silent"])
        stem = self.media / "clicks.wav"
        shutil.copyfile(FIX["stem"], stem)
        music = self.music(ref, stems={"aligned": True, "music": str(stem)})
        self.assertEqual(music["source"], "user stem, aligned as the user states")
        self.assertGreaterEqual(music["cut_to_beat_ms"]["n"], 15, music)
        self.assertLessEqual(abs(music["cut_to_beat_ms"]["p50"] - 100.0), 40.0, music)

    def test_a_variable_tempo_keeps_its_pulse_and_names_each_tempo(self):
        ref, _path = self.reference("tempo.mp4", FIX["tempo"])
        music = self.music(ref)
        self.assertTrue(music["tempo"].startswith("variable: each segment keeps its own tempo and phase"), music)
        self.assertGreater(music["pulse"]["segments"], 1, music)
        self.assertLessEqual(abs(music["pulse"]["bpm"][0] - 90.0), 4.0, music)
        self.assertLessEqual(abs(music["pulse"]["bpm"][1] - 120.0), 4.0, music)


if __name__ == "__main__":
    unittest.main()
