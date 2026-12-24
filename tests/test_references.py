"""Reference analysis (lot L): identity, measures against known cuts, selections, kits, departures, stems and the command line.
Synthetic FFmpeg media in temporary folders."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from cutbridge import analysis, clocks, direction, discovery, references, report, server
from cutbridge.bridge import Bridge
from cutbridge.editorial import helped
from cutbridge.schemas import ToolError

FFMPEG = shutil.which("ffmpeg")
HAVE_FFMPEG = bool(FFMPEG and shutil.which("ffprobe"))
SKIP_REASON = "FFmpeg and ffprobe are required"
ROOT = Path(__file__).resolve().parents[1]
SINE = "aevalsrc='0.5*sin(2*PI*440*t)*(lt(t,4)+gte(t,8))':s=48000:d=12"   # silent from 4 s to 8 s
TEMPI = ("aevalsrc='0.8*sin(2*PI*1000*t)*exp(-30*mod(t,0.5))*lt(t,12)"
         "+0.8*sin(2*PI*1000*t)*exp(-30*mod(t-12,0.6667))*gte(t,12)':s=44100:d=24")   # clicks: 120 BPM, then 90 BPM
TRAITS = {"trait": "pacing", "use": "follow", "why": "pace", "by": "user"}
SAVED_CACHE = os.environ.get("CUTBRIDGE_CACHE_DIR")
FIX = {}
TEMP = None


def ffmpeg(*args):
    subprocess.run([FFMPEG, "-v", "error", "-y", *args], check=True)


def solids(path, spec, audio=False):
    """Solid 320x180 shots at 30 fps, one per (colour, seconds) of spec; with audio, a tone silent from 4 s to 8 s (12 s long)."""
    parts = [f"color=c={colour}:s=320x180:r=30:d={seconds},format=yuv420p[v{k}]" for k, (colour, seconds) in enumerate(spec)]
    graph = ";".join(parts) + ";" + "".join(f"[v{k}]" for k in range(len(spec))) + f"concat=n={len(spec)}:v=1:a=0[v]"
    head = ["-f", "lavfi", "-i", SINE] if audio else []
    ffmpeg(*head, "-filter_complex", graph, "-map", "[v]", *(["-map", "0:a", "-c:a", "aac"] if audio else []),
           "-c:v", "mpeg4", "-q:v", "2", str(path))
    return path


def setUpModule():
    global TEMP
    if not HAVE_FFMPEG:
        return
    TEMP = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    root = Path(TEMP.name)
    os.environ["CUTBRIDGE_CACHE_DIR"] = str(root / "cache")   # the developer's cache must not receive test files
    # Red 3 s, blue 3 s, white 3 s, black 3 s, with the silence: the cuts are at 3, 6 and 9 s.
    FIX["cuts"] = solids(root / "cuts.mp4", [("red", 3), ("blue", 3), ("white", 3), ("black", 3)], audio=True)
    # Red 8 s, then blue and white alternating for six 1 s shots: one long take among fast cuts, no sound.
    FIX["long"] = solids(root / "long.mp4", [("red", 8)] + [("blue" if k % 2 == 0 else "white", 1) for k in range(6)])
    # Same mean shot length (3 s) as "cuts" but 1 s and 5 s shots: a different distribution.
    FIX["uneven"] = solids(root / "uneven.mp4", [("red", 1), ("blue", 5), ("white", 1), ("black", 5)])
    # Red 3 s fading to black over the last second: a fade, not a cut.
    FIX["fade"] = root / "fade.mp4"
    ffmpeg("-f", "lavfi", "-i", "color=c=red:s=320x180:r=30:d=3,fade=t=out:st=2:d=1,format=yuv420p", "-c:v", "mpeg4", "-q:v", "2", str(FIX["fade"]))
    # A moving test pattern against a still grey field, and the same grey with synthetic noise.
    FIX["moving"] = root / "moving.mp4"   # a white box crossing the frame at 200 px per second
    ffmpeg("-filter_complex", "color=c=black:s=320x180:r=30:d=4[bg];color=c=white:s=60x60:r=30:d=4[box];"
           "[bg][box]overlay=x='mod(200*t,320)':y=60:shortest=1,format=yuv420p", "-c:v", "mpeg4", "-q:v", "2", str(FIX["moving"]))
    FIX["still"] = root / "still.mp4"
    ffmpeg("-f", "lavfi", "-i", "color=c=gray:s=320x180:r=30:d=4", "-c:v", "mpeg4", "-q:v", "2", str(FIX["still"]))
    FIX["noisy"] = root / "noisy.mp4"
    ffmpeg("-f", "lavfi", "-i", "color=c=gray:s=320x180:r=30:d=4,noise=alls=30:allf=t", "-c:v", "mpeg4", "-q:v", "2", str(FIX["noisy"]))
    # Two audio-only stems: a quiet and a loud tone, four seconds each.
    FIX["quiet"], FIX["loud"] = root / "quiet.wav", root / "loud.wav"
    ffmpeg("-f", "lavfi", "-i", "aevalsrc='0.05*sin(2*PI*220*t)':s=48000:d=4", str(FIX["quiet"]))
    ffmpeg("-f", "lavfi", "-i", "aevalsrc='0.5*sin(2*PI*220*t)':s=48000:d=4", str(FIX["loud"]))
    # Variable frame rate: two 2 s shots, the second written at every other frame.
    FIX["vfr"] = root / "vfr.mp4"
    ffmpeg("-filter_complex", "color=c=red:s=320x180:r=30:d=2[a];color=c=blue:s=320x180:r=30:d=2[b];[a][b]concat=n=2:v=1:a=0,"
           "setpts='if(gte(N,60),60+(N-60)*2,N)/30/TB'[out]", "-map", "[out]", "-fps_mode", "vfr", "-c:v", "mpeg4", "-q:v", "2", str(FIX["vfr"]))
    # Black 2 s, then white 2 s: one hard cut whose frame differs by the whole luma range.
    FIX["hardcut"] = solids(root / "hardcut.mp4", [("black", 2), ("white", 2)])
    # A black picture with clicks at 120 BPM for 12 s, then at 90 BPM for 12 s: two tempi in one mixed track.
    FIX["tempi"] = root / "tempi.mp4"
    ffmpeg("-f", "lavfi", "-i", "color=c=black:s=320x180:r=30:d=24", "-f", "lavfi", "-i", TEMPI, "-map", "0:v", "-map", "1:a",
           "-c:v", "mpeg4", "-q:v", "2", "-c:a", "aac", str(FIX["tempi"]))


def tearDownModule():
    if SAVED_CACHE is None:   # left behind, it would name a deleted folder for every module that runs after this one
        os.environ.pop("CUTBRIDGE_CACHE_DIR", None)
    else:
        os.environ["CUTBRIDGE_CACHE_DIR"] = SAVED_CACHE
    if TEMP is not None:
        TEMP.cleanup()


@unittest.skipUnless(HAVE_FFMPEG, SKIP_REASON)
class ReferenceTests(unittest.TestCase):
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

    def copy(self, name, source):
        target = self.media / name
        shutil.copyfile(source, target)
        return target

    def add(self, path, **request):
        return self.call("add", path=str(path), **request)

    def traited(self, path, **request):
        """A reference that may carry traits, added and measured."""
        ref = self.add(path, allowed_use="traits", **request)["reference"]
        self.call("measure", reference=ref)
        return ref

    def document(self, doc_id):
        workspace = direction.Workspace(self.folder, self.bridge.home)
        document, modified = workspace.read(doc_id, workspace.index()[doc_id])
        self.assertFalse(modified)
        return document

    def types(self):
        return sorted({info["type"] for info in direction.Workspace(self.folder, self.bridge.home).index().values()})

    def test_add_records_the_sha256_of_the_bytes_and_reuses_the_same_file(self):
        path = self.copy("cuts.mp4", FIX["cuts"])
        digest = hashlib.sha256(path.read_bytes()).hexdigest()    # independent of the module's own hashing
        first = self.add(path, title="Cuts")
        self.assertEqual(self.document(first["reference"])["target"]["sha256"], digest)
        self.assertEqual(first["status"], "current")
        again = self.add(path, title="Cuts")
        self.assertTrue(again["reused"])
        self.assertEqual(again["reference"], first["reference"])

    def test_a_touched_file_with_the_same_bytes_is_the_same_reference(self):
        path = self.copy("touched.mp4", FIX["cuts"])
        first = self.add(path)
        os.utime(path, (1_000_000_000, 1_000_000_000))            # new time, same bytes
        again = self.add(path)
        self.assertTrue(again["reused"])
        self.assertEqual(again["reference"], first["reference"])

    def test_a_replaced_file_is_changed_and_a_new_add_supersedes_without_touching_the_old_analysis(self):
        path = self.copy("ref.mp4", FIX["cuts"])
        old = self.add(path)["reference"]
        analysed = self.call("measure", reference=old)["analysis"]
        shutil.copyfile(FIX["long"], path)                         # same path, different bytes
        listed = {row["reference"]: row for row in self.call("list")["references"]}
        self.assertEqual(listed[old]["status"], "changed")
        with self.assertRaises(ToolError):
            self.call("measure", reference=old)                    # stale: it must be added again
        new = self.add(path)
        self.assertEqual(new["superseded"], old)
        self.assertNotEqual(new["reference"], old)
        with self.assertRaises(ToolError):
            self.call("measure", reference=old)                    # superseded reference
        found = self.call("compare", references=[new["reference"]], candidate={"analysis": analysed})
        self.assertIn(analysed, [item["source"] for item in found["sources"]])   # the old analysis still reads

    def test_the_same_bytes_at_a_new_path_reuse_the_measure_and_keep_both_paths(self):
        first_path = self.copy("cuts.mp4", FIX["cuts"])
        first = self.add(first_path, allowed_use="traits")
        analysed = self.call("measure", reference=first["reference"])["analysis"]
        second_path = self.copy("copy.mp4", FIX["cuts"])
        second = self.add(second_path, allowed_use="traits")
        self.assertEqual(second["analyses_for_these_bytes"], 1)
        again = self.call("measure", reference=second["reference"])
        self.assertTrue(again["reused"])
        self.assertEqual(again["analysis"], analysed)
        self.assertEqual(self.document(second["reference"])["target"]["path"], str(second_path))
        self.assertEqual(self.document(first["reference"])["target"]["path"], str(first_path))
        self.assertEqual({row["reference"]: row["analyses"] for row in self.call("list")["references"]}[second["reference"]], 1)

    def test_a_missing_file_keeps_a_usable_description_and_its_analysis(self):
        path = self.copy("gone.mp4", FIX["cuts"])
        ref = self.add(path)["reference"]
        analysed = self.call("measure", reference=ref)["analysis"]
        path.unlink()
        self.assertEqual({row["reference"]: row["status"] for row in self.call("list")["references"]}[ref], "missing")
        with self.assertRaises(ToolError) as caught:
            self.call("measure", reference=ref)
        self.assertIn("missing", str(caught.exception))
        # A new process (new Bridge on the same home) still reads the description, its analysis and a kit from it.
        other = Bridge(self.root / "bridge")
        self.assertEqual(other.call("cutbridge_reference", {"action": "compare", "workspace": str(self.folder),
                                                            "request": {"references": [ref]}})["sources"][0]["analysis"], analysed)

    def test_compare_warns_when_a_file_is_gone(self):
        path = self.copy("warn.mp4", FIX["cuts"])
        ref = self.add(path)["reference"]
        self.call("measure", reference=ref)
        path.unlink()
        reply = self.call("compare", references=[ref])
        self.assertTrue(any("missing" in text for text in reply["warnings"]))
        self.assertIsNone(reply["grade"])

    def test_measure_recovers_the_known_cuts_shot_lengths_and_light(self):
        ref = self.add(self.copy("cuts.mp4", FIX["cuts"]))["reference"]
        result = self.call("measure", reference=ref)
        doc = self.document(result["analysis"])
        cutting, picture = doc["measures"]["cutting"], doc["measures"]["picture"]
        self.assertEqual(cutting["boundaries"], 3)
        for found, truth in zip(cutting["change_points"], (3.0, 6.0, 9.0)):
            self.assertLess(abs(found - truth), 1 / 30 + 0.05)              # ground truth: the generated cut times
        self.assertEqual(cutting["shot_seconds"]["n"], 4)
        self.assertLess(abs(cutting["shot_seconds"]["p50"] - 3.0), 0.1)
        self.assertLess(abs(cutting["longest_share"] - 0.25), 0.02)
        self.assertGreater(picture["luma"]["p90"], 150)                    # white is near 235
        self.assertLess(picture["luma"]["p10"], 60)                        # black is near 16
        self.assertIn("dark", picture["flags"])
        self.assertLess(picture["motion"]["p90"], 1.0)                     # the three cuts are scene changes, not motion
        self.assertTrue(doc["measures"]["sample"]["short"])                # four shots: a short sample is said so
        self.assertTrue(any(note.startswith("short sample") for note in doc["limits"]))
        self.assertEqual(cutting["transitions"]["status"], "provisional")  # boundaries, not hard cuts
        self.assertIsNone(cutting["transitions"]["hard_cuts"])

    def test_a_fade_is_reported_as_provisional_not_as_a_hard_cut(self):
        cutting = self.document(self.call("measure", reference=self.add(self.copy("fade.mp4", FIX["fade"]))["reference"])["analysis"])["measures"]["cutting"]
        self.assertEqual(cutting["transitions"]["status"], "provisional")
        self.assertIsNone(cutting["transitions"]["hard_cuts"])
        self.assertIsNone(cutting["transitions"]["gradual"])
        self.assertIsInstance(cutting["boundaries"], int)

    def test_one_long_take_does_not_set_the_pace_and_the_alternation_is_counted(self):
        ref = self.add(self.copy("long.mp4", FIX["long"]))["reference"]
        doc = self.document(self.call("measure", reference=ref)["analysis"])
        cutting = doc["measures"]["cutting"]
        self.assertEqual(cutting["shot_seconds"]["n"], 7)
        self.assertLess(abs(cutting["shot_seconds"]["p50"] - 1.0), 0.1)         # the median is the fast shots
        self.assertLess(abs(cutting["longest_share"] - 8 / 14), 0.03)            # the take holds 8 of 14 s
        self.assertLess(abs(cutting["alternation"]["share"] - 0.8), 0.01)        # hand count: 4 of 5 triples alternate
        self.assertEqual(cutting["alternation"]["triples"], 5)
        self.assertIsNone(doc["measures"]["sound"].get("pauses"))
        self.assertEqual(doc["measures"]["sound"]["reason"], "the file has no audio stream")   # no audio: a reason, not zero
        self.assertIsNone(doc["measures"]["music"]["cut_to_beat_ms"])

    def test_unreadable_picture_is_left_out_of_the_shots_and_counted(self):
        ref = self.add(self.copy("cuts.mp4", FIX["cuts"]))["reference"]
        halves = [{"core": ["0", "6"], "read": ["0", "6"]}, {"core": ["6", "12"], "read": ["6", "12"]}]
        original = analysis.analyse

        def failing(path, cache, clock, unit, cancelled=None):
            result = original(path, cache, clock, unit, cancelled)
            if unit.get("kind") == "picture" and unit["core"][0] == "6":   # the second half fails to decode
                result.update(observations=[], cuts_us=[], unreadable=[], measures=analysis._empty_measures(), box=None)
                analysis._unreadable(result, clocks.exact("6"), clocks.exact("12"), "decode failed")
            return result
        with patch.object(analysis, "windows", return_value=halves), patch.object(analysis, "analyse", side_effect=failing):
            reply = self.call("measure", reference=ref)
        doc = self.document(reply["analysis"])
        self.assertEqual(doc["measures"]["sample"]["unreadable_seconds"], 6.0)
        self.assertEqual(doc["measures"]["cutting"]["shot_seconds"]["n"], 2)          # the two readable shots only
        self.assertEqual(reply["unreadable_seconds"], 6.0)
        self.assertTrue(any(note.startswith("unreadable picture") for note in doc["limits"]))

    def test_a_cancelled_measure_stores_nothing(self):
        path = self.copy("cancel.mp4", FIX["cuts"])
        with self.assertRaises(ToolError) as caught:
            references._analyse(SimpleNamespace(cache=self.bridge.media_cache()), path, [], lambda: True)
        self.assertIn("nothing was stored", str(caught.exception))
        self.assertNotIn("reference_analysis", self.types())

    def test_a_background_measure_is_a_job_with_the_same_result(self):
        ref = self.add(self.copy("job.mp4", FIX["cuts"]))["reference"]
        started = self.call("measure", reference=ref, background=True)
        self.assertIn("job_id", started)
        reply = {}
        for _ in range(50):
            reply = self.bridge.call("cutbridge_job_status", {"job_id": started["job_id"], "wait_seconds": 30})
            if reply.get("state") in ("completed", "failed"):
                break
        self.assertEqual(reply.get("state"), "completed", reply)
        self.assertEqual(reply["result"]["boundaries"], 3)
        self.assertIn(reply["result"]["analysis"], direction.Workspace(self.folder, self.bridge.home).index())

    def test_matched_range_measures_only_its_own_picture(self):
        ref = self.add(self.copy("range.mp4", FIX["cuts"]), ranges=[{"start": "3", "end": "6"}])["reference"]   # the blue third
        doc = self.document(self.call("measure", reference=ref)["analysis"])
        self.assertEqual(doc["clipped_to"], [{"start": "3", "end": "6"}])
        self.assertEqual(doc["measures"]["cutting"]["boundaries"], 0)
        self.assertEqual(doc["measures"]["cutting"]["shot_seconds"]["n"], 1)
        self.assertTrue(doc["measures"]["sample"]["short"])
        self.assertLess(doc["measures"]["picture"]["luma"]["p90"], 100)           # blue; the whole file's white measures above 150

    def test_motion_is_measured_and_a_still_is_flagged(self):
        moving = self.document(self.call("measure", reference=self.add(self.copy("moving.mp4", FIX["moving"]))["reference"])["analysis"])["measures"]["picture"]
        still = self.document(self.call("measure", reference=self.add(self.copy("still.mp4", FIX["still"]))["reference"])["analysis"])["measures"]["picture"]
        self.assertGreater(moving["motion"]["p50"], still["motion"]["p50"] + 1.0)
        self.assertIn("still", still["flags"])
        self.assertNotIn("still", moving["flags"])

    def test_grain_reads_as_texture_and_is_never_named_grain(self):
        clean = self.document(self.call("measure", reference=self.add(self.copy("clean.mp4", FIX["still"]))["reference"])["analysis"])["measures"]["picture"]
        noisy_doc = self.document(self.call("measure", reference=self.add(self.copy("noisy.mp4", FIX["noisy"]))["reference"])["analysis"])
        self.assertGreater(noisy_doc["measures"]["picture"]["detail"]["p50"], clean["detail"]["p50"])
        self.assertNotIn("grain", json.dumps(noisy_doc["measures"]).lower())
        self.assertTrue(any("film grain" in note for note in noisy_doc["limits"]))

    def test_the_cut_frame_is_left_out_of_the_motion_distribution(self):
        ref = self.add(self.copy("hardcut.mp4", FIX["hardcut"]))["reference"]
        doc = self.document(self.call("measure", reference=ref)["analysis"])
        self.assertEqual(doc["measures"]["cutting"]["boundaries"], 1)
        self.assertEqual(len(doc["samples"]["motion"]), 2)                  # one mean per shot
        self.assertLess(max(doc["samples"]["motion"]), 1.0)                 # the cut frame alone would differ by about 255 luma
        self.assertLess(doc["measures"]["picture"]["motion"]["p90"], 1.0)

    def test_a_sound_with_two_tempi_reads_as_variable_with_a_confidence_per_segment(self):
        ref = self.add(self.copy("tempi.mp4", FIX["tempi"]))["reference"]
        music = self.document(self.call("measure", reference=ref)["analysis"])["measures"]["music"]
        self.assertTrue(music["tempo"].startswith("variable"), music["tempo"])
        tempi = {round(seg["bpm"]) for seg in music["segments"]}
        self.assertTrue(any(abs(bpm - 120) <= 3 for bpm in tempi) and any(abs(bpm - 90) <= 3 for bpm in tempi), tempi)
        self.assertTrue(all(seg["confidence"] in ("high", "medium", "low") for seg in music["segments"]))
        self.assertEqual(music["segments_total"], len(music["segments"]))

    def test_a_trait_without_a_category_is_asked_about_and_a_classified_one_is_not(self):
        cuts = self.traited(self.copy("categories.mp4", FIX["cuts"]))
        reply = self.call("select", reference=cuts, traits=[{"trait": "pacing", "use": "follow", "why": "even cuts", "by": "user"},
                                                            {"trait": "colour", "use": "follow", "why": "red", "by": "user", "category": "style"}])
        self.assertEqual([question["trait"] for question in reply["questions"]], ["pacing"])
        self.assertEqual({row["trait"]: row["category"] for row in reply["traits"]}, {"pacing": None, "colour": "style"})
        classified = self.call("select", reference=cuts, traits=[{"trait": "pacing", "use": "follow", "why": "x", "by": "user", "category": "constraint"}])
        self.assertNotIn("questions", classified)
        self.assertEqual(self.document(classified["selection"])["traits"][0]["category"], "constraint")
        with self.assertRaises(ToolError):
            self.call("select", reference=cuts, traits=[{"trait": "pacing", "use": "follow", "why": "x", "by": "user", "category": "mood"}])

    def test_a_deleted_reference_keeps_its_analysis_readable_and_a_kit_is_refused_with_the_reason(self):
        cuts = self.traited(self.copy("deleted.mp4", FIX["cuts"]))
        analysis_id = self.call("measure", reference=cuts)["analysis"]
        pace = self.call("select", reference=cuts, traits=[{"trait": "pacing", "use": "follow", "why": "pace", "by": "user"}])["selection"]
        os.remove(self.folder / "documents" / f"{cuts}.json")
        got = self.bridge.call("cutbridge_direction", {"action": "get", "workspace": str(self.folder), "id": analysis_id})
        self.assertFalse(got["modified_outside_cutbridge"])
        self.assertEqual(got["document"]["reference"], cuts)
        self.assertIn("cutting", got["document"]["measures"])
        with self.assertRaisesRegex(ToolError, "missing from the workspace.*still read by id"):
            self.call("kit", selections=[pace])
        with self.assertRaisesRegex(ToolError, "missing from the workspace"):
            self.call("select", reference=cuts, traits=[{"trait": "pacing", "use": "follow", "why": "x", "by": "user"}])

    def test_a_kit_never_draws_traits_from_bytes_the_reference_no_longer_holds(self):
        path = self.copy("swap.mp4", FIX["cuts"])                        # 3 s shots
        old = self.traited(path)
        pace = self.call("select", reference=old, traits=[{"trait": "pacing", "use": "follow", "why": "pace", "by": "user"}])["selection"]
        shutil.copyfile(FIX["long"], path)                               # same path, other bytes, not yet added again
        with self.assertRaisesRegex(ToolError, "no longer holds the bytes"):
            self.call("kit", selections=[pace])
        new = self.add(path, allowed_use="traits")                       # supersedes the old reference
        self.assertEqual(new["superseded"], old)
        self.call("measure", reference=new["reference"])
        with self.assertRaisesRegex(ToolError, "select the traits again"):
            self.call("kit", selections=[pace])                          # the selection still describes the old bytes
        fresh = self.call("select", reference=new["reference"], traits=[{"trait": "pacing", "use": "follow", "why": "pace", "by": "user"}])["selection"]
        kit = self.call("kit", selections=[fresh])
        self.assertLess(kit["draft"]["rhythm"]["average_shot_seconds"], 2.0)   # the new bytes: shots of about 1 s
        self.assertEqual(kit["references"][0]["reference"], new["reference"])

    def test_stems_are_measured_as_given_and_never_separated(self):
        ref = self.add(self.copy("cuts.mp4", FIX["cuts"]), allowed_use="traits")["reference"]
        plain = self.call("measure", reference=ref)["analysis"]
        with self.assertRaises(ToolError):
            self.call("measure", reference=ref, stems={"aligned": False, "dialogue": str(FIX["quiet"])})
        reply = self.call("measure", reference=ref, stems={"aligned": True, "dialogue": str(FIX["quiet"]), "music": str(FIX["loud"])})
        self.assertNotEqual(reply["analysis"], plain)                        # other stems, another analysis
        self.assertFalse(reply["reused"])
        stems = self.document(reply["analysis"])["measures"]["sound"]["stems"]
        self.assertEqual(stems["origin"], "user")
        self.assertLess(stems["dialogue"]["integrated_lufs"], stems["music"]["integrated_lufs"] - 15)   # 20 dB apart, as generated
        self.assertNotEqual(stems["dialogue"]["integrated_lufs"], self.document(plain)["measures"]["sound"]["loudness"]["integrated_lufs"])
        self.assertEqual(self.document(plain)["measures"]["music"]["source"], "mixed track")
        self.assertEqual(self.document(reply["analysis"])["measures"]["music"]["source"], "user stem, aligned as the user states")   # beats from the stem
        again = self.call("measure", reference=ref, stems={"aligned": True, "dialogue": str(FIX["quiet"]), "music": str(FIX["loud"])})
        self.assertTrue(again["reused"])
        self.assertEqual(again["analysis"], reply["analysis"])

    def test_departures_flag_equal_means_with_different_shapes_and_compare_has_no_grade(self):
        ref = self.add(self.copy("cuts.mp4", FIX["cuts"]))["reference"]
        self.call("measure", reference=ref)
        uneven = self.copy("uneven.mp4", FIX["uneven"])
        out = self.call("departures", reference=ref, candidate={"path": str(uneven)})
        row = next(item for item in out["rows"] if item["measure"] == "shot_seconds")
        self.assertLess(abs(row["reference"]["mean"] - row["candidate"]["mean"]), 0.2)   # the means are equal
        self.assertTrue(row["different"])
        self.assertLess(abs(row["distance"] - 0.5), 0.1)                                 # hand count: 0.5 for these two shapes
        self.assertIn("shot_seconds", out["not_chosen"])
        compared = self.call("compare", references=[ref], candidate={"path": str(uneven)})
        self.assertIsNone(compared["grade"])
        self.assertEqual(compared["table"][0]["measure"], "picture.motion")

    def test_a_stored_departure_report_is_in_the_review_page_with_counts_and_no_grade(self):
        ref = self.add(self.copy("cuts.mp4", FIX["cuts"]))["reference"]
        self.call("measure", reference=ref)
        out = self.call("departures", reference=ref, candidate={"path": str(self.copy("uneven.mp4", FIX["uneven"]))}, store=True)
        self.assertIn("reference_departures", self.types())
        self.assertEqual(self.document(out["stored"])["rows"][0]["measure"], out["rows"][0]["measure"])
        page, _count = report._page(direction.Workspace(self.folder, self.bridge.home), self.bridge, [])
        self.assertIn("Reference departures", page)
        self.assertIn("values, median", page)
        self.assertNotIn("similarity", page.lower())

    def test_alternation_skips_only_the_triples_that_contain_a_missing_colour(self):
        self.assertEqual(references._alternation(["#ff0000", "#0000ff", "#ff0000", "#0000ff", "#ff0000"])["share"], 1.0)
        # The shot without a colour sits in every triple: none is counted (dropping it would shift the others into triples).
        self.assertIsNone(references._alternation(["#ff0000", "#0000ff", None, "#0000ff", "#ff0000"])["share"])

    def test_distance_is_the_kolmogorov_smirnov_gap(self):
        self.assertEqual(references.distance([2, 2, 2, 2], [1, 3, 1, 3]), 0.5)
        self.assertEqual(references.distance([1, 2, 3], [3, 2, 1]), 0.0)
        self.assertEqual(references.distance([1.0], [5.0]), 1.0)
        with self.assertRaises(ValueError):
            references.distance([], [1.0])

    def test_traits_pacing_and_colour_come_from_different_references_with_a_credited_note(self):
        cuts = self.traited(self.copy("cuts.mp4", FIX["cuts"]))
        long_ref = self.traited(self.copy("long.mp4", FIX["long"]))
        pace = self.call("select", reference=cuts, traits=[{"trait": "pacing", "use": "follow", "why": "even cuts", "by": "user"},
                                                           {"trait": "light", "use": "follow", "why": "bright whites", "by": "user"}])
        colour = self.call("select", reference=long_ref, traits=[{"trait": "colour", "use": "follow", "why": "red opener", "by": "agent"}])
        kit = self.call("kit", selections=[pace["selection"], colour["selection"]], name="Trailer kit")
        self.assertAlmostEqual(kit["draft"]["rhythm"]["average_shot_seconds"], 3.0, delta=0.1)
        reds = [item["color"] for item in kit["draft"]["palette"]["colours"]]
        self.assertTrue(any(int(c[1:3], 16) > 200 and int(c[3:5], 16) < 60 and int(c[5:7], 16) < 60 for c in reds))   # red, from the long reference
        self.assertTrue(any("median" in note["text"] for note in kit["notes"]))                                   # the average is a median
        note = next(item for item in kit["notes"] if item["trait"] == "light")
        self.assertEqual((note["reference"], note["selection"]), (cuts, pace["selection"]))  # credited, not invented
        self.assertFalse(kit["adopted"])
        self.assertIsNone(kit["stored"])
        self.assertNotIn("kit", self.types())                                              # not stored unless asked

    def test_two_references_offering_one_trait_are_a_choice_until_named(self):
        cuts = self.traited(self.copy("cuts.mp4", FIX["cuts"]))
        long_ref = self.traited(self.copy("long.mp4", FIX["long"]))
        a = self.call("select", reference=cuts, traits=[{"trait": "colour", "use": "follow", "why": "a", "by": "user"}])["selection"]
        b = self.call("select", reference=long_ref, traits=[{"trait": "colour", "use": "follow", "why": "b", "by": "user"}])["selection"]
        open_kit = self.call("kit", selections=[a, b])
        self.assertEqual(open_kit["conflicts"][0]["trait"], "colour")
        self.assertNotIn("palette", open_kit["draft"])
        chosen = self.call("kit", selections=[a, b], choices=[{"trait": "colour", "reference": long_ref}])
        self.assertIn("palette", chosen["draft"])
        self.assertEqual(chosen["conflicts"], [])

    def test_two_selections_of_one_reference_with_the_same_trait_are_a_conflict_until_one_is_named(self):
        cuts = self.traited(self.copy("cuts.mp4", FIX["cuts"]))
        a = self.call("select", reference=cuts, traits=[{"trait": "colour", "use": "follow", "why": "a", "by": "user"}])["selection"]
        b = self.call("select", reference=cuts, traits=[{"trait": "colour", "use": "follow", "why": "b", "by": "user"}])["selection"]
        self.assertEqual(self.call("kit", selections=[a, b])["conflicts"][0]["trait"], "colour")
        chosen = self.call("kit", selections=[a, b], choices=[{"trait": "colour", "selection": b}])
        self.assertIn("palette", chosen["draft"])
        self.assertEqual(chosen["conflicts"], [])

    def test_a_kit_takes_no_loudness_from_a_file_without_sound_and_says_why(self):
        silent = self.traited(self.copy("long.mp4", FIX["long"]))
        sel = self.call("select", reference=silent, traits=[{"trait": "loudness", "use": "follow", "why": "level", "by": "user"}])["selection"]
        kit = self.call("kit", selections=[sel])
        self.assertNotIn("loudness", kit["draft"])
        self.assertIn("no audio stream", kit["notes"][0]["text"])

    def test_a_user_loudness_that_contradicts_the_measure_is_used_and_shown(self):
        cuts = self.traited(self.copy("cuts.mp4", FIX["cuts"]))
        sel = self.call("select", reference=cuts, traits=[{"trait": "loudness", "use": "follow", "value": -6.0, "why": "club level", "by": "user"}])["selection"]
        kit = self.call("kit", selections=[sel])
        self.assertEqual(kit["draft"]["loudness"]["integrated_lufs"], -6.0)
        self.assertIn("difference", kit["notes"][0]["text"])
        self.assertIn("LUFS", kit["notes"][0]["text"])
        self.assertIn("the user's -6.0 LUFS", kit["notes"][0]["text"])
        mine = self.call("select", reference=cuts, traits=[{"trait": "loudness", "use": "follow", "value": -9.0, "why": "a guess", "by": "agent"}])["selection"]
        note = self.call("kit", selections=[mine])["notes"][0]["text"]
        self.assertIn("the agent's -9.0 LUFS", note)                          # an agent's value is never credited to the person
        self.assertNotIn("user", note)

    def test_a_stored_kit_round_trips_and_passes_the_kit_rules(self):
        cuts = self.traited(self.copy("cuts.mp4", FIX["cuts"]))
        pace = self.call("select", reference=cuts, traits=[{"trait": "pacing", "use": "follow", "why": "pace", "by": "user"}])["selection"]
        draft = self.call("kit", selections=[pace], name="Round trip")["draft"]
        stored = self.call("kit", selections=[pace], name="Round trip", store=True)["stored"]
        kit = self.document(stored["kit"])
        self.assertEqual({key: kit[key] for key in draft}, draft)
        self.assertEqual(direction.verify(direction.Workspace(self.folder, self.bridge.home), self.bridge)["problems"], [])

    def test_a_trait_needs_allowed_use_traits_and_nothing_is_stored_without_it(self):
        ref = self.add(self.copy("cuts.mp4", FIX["cuts"]))["reference"]                  # allowed_use unknown
        self.call("measure", reference=ref)
        with self.assertRaises(ToolError) as caught:
            self.call("select", reference=ref, traits=[TRAITS])
        self.assertIn("allowed_use", str(caught.exception))
        self.assertNotIn("reference_selection", self.types())

    def test_a_trait_value_is_a_finite_number_or_short_text(self):
        ref = self.traited(self.copy("values.mp4", FIX["cuts"]))
        for bad in ([1, 2], {"a": 1}, "", True, "x" * 257):
            with self.assertRaises(ToolError):
                self.call("select", reference=ref, traits=[{**TRAITS, "value": bad}])
        self.assertNotIn("reference_selection", self.types())
        self.call("select", reference=ref, traits=[{**TRAITS, "trait": "colour", "value": "warm"}])
        self.call("select", reference=ref, traits=[{**TRAITS, "value": 2.5}])

    def test_a_pacing_value_of_zero_is_refused_by_the_kit_rules(self):
        ref = self.traited(self.copy("zero.mp4", FIX["cuts"]))
        sel = self.call("select", reference=ref, traits=[{**TRAITS, "value": 0}])["selection"]
        with self.assertRaises(ToolError):
            self.call("kit", selections=[sel])

    def test_a_text_value_on_a_numeric_trait_is_refused_at_select_and_nothing_is_dropped(self):
        ref = self.traited(self.copy("fast.mp4", FIX["cuts"]))
        for trait in ("pacing", "loudness"):
            with self.assertRaisesRegex(ToolError, "takes a number"):
                self.call("select", reference=ref, traits=[{**TRAITS, "trait": trait, "value": "fast"}])
        self.assertNotIn("reference_selection", self.types())

    def test_a_palette_of_three_near_equal_shares_still_drafts_a_kit(self):
        # three colours held 0.3336 s, 0.3336 s and 0.3328 s: rounding each to the nearest thousandth gives a sum of 1.001
        pieces = [(0.0, 0.3336, {"palette": [{"color": "#ff0000", "share": 1.0}]}),
                  (0.3336, 0.6672, {"palette": [{"color": "#00ff00", "share": 1.0}]}),
                  (0.6672, 1.0, {"palette": [{"color": "#0000ff", "share": 1.0}]})]
        shares = [item["share"] for item in references._picture(pieces)[0]["palette"]["colours"]]
        self.assertLessEqual(sum(shares), 1.0)
        self.assertTrue(all(abs(share * 1000 - round(share * 1000)) < 1e-9 for share in shares))

    def test_a_stored_kit_is_written_only_when_asked_and_links_its_selections(self):
        cuts = self.traited(self.copy("cuts.mp4", FIX["cuts"]))
        selection = self.call("select", reference=cuts, traits=[{"trait": "loudness", "use": "follow", "why": "level", "by": "user"}])["selection"]
        stored = self.call("kit", selections=[selection], store=True)["stored"]
        self.assertIn("kit", self.types())
        self.assertIn("reference_kit", self.types())
        self.assertEqual(self.document(stored["kit"])["cutbridge_doc"]["type"], "kit")
        self.assertEqual(self.document(stored["reference_kit"])["selections"], [selection])

    def test_the_command_line_gives_the_same_kit_as_the_bridge(self):
        cuts = self.traited(self.copy("cuts.mp4", FIX["cuts"]))
        pace = self.call("select", reference=cuts, traits=[{"trait": "pacing", "use": "follow", "why": "pace", "by": "user"}])["selection"]
        mcp = self.call("kit", selections=[pace], name="Same kit")["draft"]
        command = [sys.executable, "-m", "cutbridge", "--home", str(self.bridge.home), "--call", "cutbridge_reference", "--arguments",
                   json.dumps({"action": "kit", "workspace": str(self.folder), "request": {"selections": [pace], "name": "Same kit"}})]
        env = {key: value for key, value in os.environ.items() if key != "CUTBRIDGE_HOME"}
        done = subprocess.run(command, capture_output=True, timeout=120, cwd=str(self.root), env={**env, "PYTHONPATH": str(ROOT)})
        self.assertEqual(done.returncode, 0, done.stderr.decode(errors="replace"))
        self.assertEqual(json.loads(done.stdout.decode())["draft"], mcp)

    def test_choosing_traits_leaves_the_memory_folder_alone(self):
        cuts = self.traited(self.copy("cuts.mp4", FIX["cuts"]))
        self.call("select", reference=cuts, traits=[{"trait": "pacing", "use": "follow", "why": "pace", "by": "user"}])
        folder = direction.memory_folder(self.bridge, create=False)
        self.assertTrue(not folder.exists() or not any(folder.iterdir()))

    def test_bad_input_is_refused_before_anything_is_stored(self):
        path = self.copy("cuts.mp4", FIX["cuts"])
        before = self.types()
        with self.assertRaises(ToolError):
            self.add(self.media / "absent.mp4")
        with self.assertRaises(ToolError):
            self.add(path, ranges=[{"start": "5", "end": "4"}])
        with self.assertRaises(ToolError):
            self.add(path, ranges=[{"start": "0", "end": "60"}])          # past the 12 s file
        ref = self.add(path, allowed_use="traits")["reference"]
        with self.assertRaises(ToolError):
            self.call("select", reference=ref, traits=[TRAITS])            # not measured yet
        self.call("measure", reference=ref)
        with self.assertRaises(ToolError):
            self.call("select", reference=ref, traits=[{**TRAITS, "why": "  "}])
        with self.assertRaises(ToolError):
            self.call("departures", reference=ref, selection=ref, candidate={"path": str(path)})
        self.assertIn("reference", self.types())
        self.assertEqual(before, [])

    def test_unicode_path_and_variable_frame_rate_are_measured_and_labelled(self):
        accented = self.copy("Séquence été.mp4", FIX["cuts"])
        ref = self.add(accented)["reference"]
        analysed = self.call("measure", reference=ref)["analysis"]
        self.assertEqual(self.document(ref)["target"]["path"], str(accented))
        vfr = self.copy("vfr.mp4", FIX["vfr"])
        doc = self.document(self.call("measure", reference=self.add(vfr)["reference"])["analysis"])
        self.assertTrue(any("variable frame rate" in note for note in doc["limits"]))
        self.assertTrue(analysed)

    def test_list_pages_and_refuses_a_cursor_from_an_older_state(self):
        for name in ("a.mp4", "b.mp4"):
            self.add(self.copy(name, FIX["long"]))
        first = self.bridge.call("cutbridge_reference", {"action": "list", "workspace": str(self.folder), "limit": 1, "request": {}})
        self.assertEqual(first["total"], 2)
        self.assertEqual(len(first["references"]), 1)
        self.assertIsNotNone(first["next_cursor"])
        second = self.bridge.call("cutbridge_reference", {"action": "list", "workspace": str(self.folder), "limit": 1,
                                                          "cursor": first["next_cursor"], "request": {}})
        self.assertEqual(len(second["references"]), 1)
        self.add(self.copy("c.mp4", FIX["long"]))
        with self.assertRaises(ToolError):
            self.bridge.call("cutbridge_reference", {"action": "list", "workspace": str(self.folder), "limit": 1,
                                                     "cursor": first["next_cursor"], "request": {}})

    def list_rows(self, **request):
        return self.call("list", **request)["references"]

    def test_list_reads_no_file_while_size_and_time_match_and_reads_one_that_changed(self):
        path = self.copy("stat.mp4", FIX["cuts"])
        self.add(path)
        stamp = os.stat(path).st_mtime_ns
        original = path.read_bytes()
        counted = references.media.file_sha256
        with patch.object(references.media, "file_sha256", wraps=counted) as hashed:
            rows = self.list_rows()
            self.assertEqual(hashed.call_count, 0)
            self.assertEqual((rows[0]["status"], rows[0]["checked"]), ("current", "stat"))
            os.utime(path, (1_000_000_000, 1_000_000_000))   # time changed, bytes not: one read decides it
            rows = self.list_rows()
            self.assertEqual(hashed.call_count, 1)
            self.assertEqual((rows[0]["status"], rows[0]["checked"]), ("current", "hash"))
            hashed.reset_mock()
            self.list_rows(verify=True)
            self.assertEqual(hashed.call_count, 1)
        # Same size and same time with other bytes: the stat check cannot see it, so only verify does.
        path.write_bytes(bytes(b ^ 1 for b in original))
        os.utime(path, ns=(stamp, stamp))
        self.assertEqual(self.list_rows()[0]["status"], "current")
        self.assertEqual(self.list_rows(verify=True)[0]["status"], "changed")
        self.assertEqual(self.list_rows(status="changed", verify=True)[0]["checked"], "hash")

    def test_a_kit_draft_is_adopted_only_by_an_intention_and_a_fresh_process_reads_it(self):
        cuts = self.traited(self.copy("kit-cuts.mp4", FIX["cuts"]))
        pace = self.call("select", reference=cuts, traits=[{"trait": "pacing", "use": "follow", "why": "pace", "by": "user"}])["selection"]
        stored = self.call("kit", selections=[pace], name="Adopt me", store=True)["stored"]
        self.assertFalse(self.call("kit", selections=[pace], name="Adopt me")["adopted"])
        put = self.bridge.call("cutbridge_direction", {"action": "put", "workspace": str(self.folder),
                                                       "document": {"cutbridge_doc": {"type": "intention", "version": 1}, "stance": "Quick cuts.",
                                                                    "kit": stored["kit"]}})
        intention = put["id"]
        command = [sys.executable, "-m", "cutbridge", "--home", str(self.bridge.home), "--call", "cutbridge_direction", "--arguments",
                   json.dumps({"action": "get", "workspace": str(self.folder), "id": intention})]
        env = {key: value for key, value in os.environ.items() if key != "CUTBRIDGE_HOME"}
        done = subprocess.run(command, capture_output=True, timeout=120, cwd=str(self.root), env={**env, "PYTHONPATH": str(ROOT)})
        self.assertEqual(done.returncode, 0, done.stderr.decode(errors="replace"))
        self.assertEqual(json.loads(done.stdout.decode())["document"]["kit"], stored["kit"])
        kit = self.document(stored["kit"])
        self.assertEqual(kit["name"], "Adopt me")
        self.assertEqual(direction.verify(direction.Workspace(self.folder, self.bridge.home), self.bridge)["problems"], [])

    def test_a_stored_profile_is_a_candidate_for_compare_and_departures(self):
        cuts = self.traited(self.copy("cuts.mp4", FIX["cuts"]))
        profile = self.bridge.call("cutbridge_profile", {"path": str(self.media / "cuts.mp4"), "workspace": str(self.folder)})["id"]
        reply = self.call("compare", references=[cuts], candidate={"profile": profile})
        source = next(item for item in reply["sources"] if item["source"] == profile)
        self.assertTrue(source["stored"])
        shots = next(row for row in next(item for item in reply["table"] if item["measure"] == "cutting.shot_seconds")["rows"] if row["source"] == profile)
        self.assertLessEqual(abs(shots["p50"] - 3.0), 0.3, shots)   # the fixture's shots are 3 s each
        departures = self.call("departures", reference=cuts, candidate={"profile": profile})
        row = next(item for item in departures["rows"] if item["measure"] == "shot_seconds")
        self.assertFalse(row["different"], row)
        self.assertEqual(departures["candidate"], profile)

    def test_an_audit_candidate_names_why_no_distribution_is_compared(self):
        class Stored:
            def document(self, doc_id, *types):
                if types != ("audit",) or doc_id != "audit_1":
                    raise ToolError("no such audit")
                return {"verdict": "review"}, {}
        found = references._candidate(Stored(), {"audit": "audit_1"}, lambda: False)
        self.assertEqual((found["samples"], found["measures"]), ({}, {}))
        self.assertIn("review", found["reason"])
        with self.assertRaises(ToolError):
            references._candidate(Stored(), {"audit": "audit_2", "analysis": "x"}, lambda: False)

    def test_contradictory_grades_from_two_references_are_one_question(self):
        cuts = self.traited(self.copy("cuts.mp4", FIX["cuts"]))
        long = self.traited(self.copy("long.mp4", FIX["long"]))
        grades = [self.call("select", reference=ref, traits=[{"trait": "colour", "use": "follow", "why": "warm grade", "by": "user"}])["selection"]
                  for ref in (cuts, long)]
        reply = self.call("kit", selections=grades, name="Grade")
        self.assertEqual(len(reply["conflicts"]), 1, reply)
        self.assertEqual(reply["conflicts"][0]["trait"], "colour")
        self.assertIn("question", reply["conflicts"][0])
        self.assertNotIn("palette", reply["draft"])
        resolved = self.call("kit", selections=grades, name="Grade", choices=[{"trait": "colour", "reference": cuts}])
        self.assertEqual(resolved["conflicts"], [])
        self.assertIn("palette", resolved["draft"])

    def cli(self, tool, arguments):
        """A command line in its own process, on this bridge's home."""
        command = [sys.executable, "-m", "cutbridge", "--home", str(self.bridge.home), "--call", tool, "--arguments", json.dumps(arguments)]
        env = {key: value for key, value in os.environ.items() if key != "CUTBRIDGE_HOME"}
        return subprocess.run(command, capture_output=True, timeout=120, cwd=str(self.root), env={**env, "PYTHONPATH": str(ROOT)})

    def test_a_kit_approved_in_one_session_is_read_by_a_new_process_in_another_project(self):
        path = self.copy("kit-cuts.mp4", FIX["cuts"])
        cuts = self.traited(path)
        pace = self.call("select", reference=cuts, traits=[{"trait": "pacing", "use": "follow", "why": "pace", "by": "user"}])["selection"]
        stored = self.call("kit", selections=[pace], name="Approved", store=True)["stored"]
        self.bridge.call("cutbridge_direction", {"action": "put", "workspace": str(self.folder),
                                                 "document": {"cutbridge_doc": {"type": "intention", "version": 1}, "stance": "Quick cuts.",
                                                              "kit": stored["kit"]}})
        kit = self.document(stored["kit"])
        path.unlink()   # the reference file is gone; its analysis is kept
        done = self.cli("cutbridge_reference", {"action": "kit", "workspace": str(self.folder), "request": {"selections": [pace], "name": "Approved"}})
        self.assertEqual(done.returncode, 0, done.stderr.decode(errors="replace"))
        reply = json.loads(done.stdout.decode())
        self.assertEqual([(item["reference"], item["status"]) for item in reply["references"]], [(cuts, "missing")])
        self.assertEqual(reply["draft"]["rhythm"], kit["rhythm"])
        other = self.root / "other-project" / "edit"
        other.mkdir(parents=True)
        self.bridge.call("cutbridge_direction", {"action": "init", "workspace": str(other)})
        fields = {key: value for key, value in kit.items() if key not in direction.ENVELOPE}
        put = self.cli("cutbridge_direction", {"action": "put", "workspace": str(other),
                                               "document": {"cutbridge_doc": {"type": "kit", "version": kit["cutbridge_doc"]["version"]}, **fields}})
        self.assertEqual(put.returncode, 0, put.stderr.decode(errors="replace"))
        got = self.cli("cutbridge_direction", {"action": "get", "workspace": str(other), "id": json.loads(put.stdout.decode())["id"]})
        self.assertEqual(got.returncode, 0, got.stderr.decode(errors="replace"))
        self.assertEqual(direction.kit_digest(json.loads(got.stdout.decode())["document"]), direction.kit_digest(kit))

    def test_the_reference_tool_entry_and_help_stay_small(self):
        entry = next(tool for tool in server.TOOLS if tool["name"] == "cutbridge_reference")
        self.assertLess(len(json.dumps(entry).encode()), 1024)   # measured 691 bytes in 1.5.0
        self.assertLess(len(json.dumps(discovery.describe(["cutbridge_reference"])).encode()), 3584)   # measured 2970 bytes
        for action in ("compare", "measure", "kit", "departures"):
            self.assertLess(len(json.dumps(helped("cutbridge_reference", action)).encode()), 2048)   # measured 1345 to 1512 bytes


if __name__ == "__main__":
    unittest.main()
