import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch

from cutbridge import direction, media, quality
from cutbridge.bridge import Bridge, write_json
from cutbridge.schemas import ToolError

FFMPEG = shutil.which("ffmpeg")

os.environ.pop("CUTBRIDGE_CACHE_DIR", None)   # a developer's own cache must not receive test files


def encoders():
    try:
        listing = subprocess.run([FFMPEG, "-hide_banner", "-encoders"], capture_output=True, text=True).stdout
    except (OSError, TypeError):
        return False
    return " mpeg4 " in listing and " aac " in listing


HAVE_MEDIA_TOOLS = bool(FFMPEG and shutil.which("ffprobe") and encoders())
SKIP_REASON = "FFmpeg, FFprobe and the mpeg4 and aac encoders are required"


def ffmpeg(*args):
    subprocess.run([FFMPEG, "-v", "error", "-y", *args], check=True)


class FakeBridge:
    """job_status answers from a dict: the receipts of the link checks, without a VEGAS connector."""

    def __init__(self, replies):
        self.replies = replies

    def job_status(self, job_id):
        return self.replies[job_id]


class ReceiptRulesTests(unittest.TestCase):
    """Pure checks of the receipt join: no FFmpeg."""

    identity = {"path": str(Path(tempfile.gettempdir()) / "render.mp4"), "bytes": 1000, "modified_ns": "5", "sha256": "0" * 64}

    def receipt(self, **changes):
        base = {"action": "render", "path": self.identity["path"], "start": 10.0, "duration": 6.0, "project_token": "t", "revision": "r",
                "project_fps": 30.0, "file": {"bytes": 1000, "modified_ns": "5"}}
        return {**base, **changes}

    def link(self, receipt, state="completed", kind=None):
        job = {"state": state, "result": receipt}
        if kind:
            job["action"] = kind
        return quality._render_link(FakeBridge({"job": job}), "job", self.identity)

    def test_matching_receipt_joins_with_its_region(self):
        link, receipt = self.link(self.receipt())
        self.assertEqual(link["status"], "joined")
        self.assertEqual(link["region"], {"start": 10.0, "duration": 6.0})
        self.assertIsNotNone(receipt)

    def test_replaced_file_is_stale(self):
        link, receipt = self.link(self.receipt(file={"bytes": 1000, "modified_ns": "6"}))
        self.assertEqual((link["status"], receipt), ("stale", None))

    def test_receipt_without_file_identity_is_unproven(self):
        receipt = self.receipt()
        del receipt["file"]
        link, joined = self.link(receipt)
        self.assertEqual((link["status"], joined), ("unproven", None))

    def test_another_path_is_refused_even_with_equal_identity(self):
        link, joined = self.link(self.receipt(path=str(Path(tempfile.gettempdir()) / "other.mp4")))
        self.assertEqual((link["status"], joined), ("refused", None))

    def test_wrong_kind_and_unfinished_jobs_are_refused_not_raised(self):
        self.assertEqual(self.link(self.receipt(action="preflight"))[0]["status"], "refused")
        self.assertEqual(self.link(self.receipt(), state="running")[0]["status"], "refused")
        link, _ = self.link(self.receipt(path=5), state="completed")
        self.assertEqual(link["status"], "refused")
        link, _ = self.link({"action": "render", "path": 5}, state="completed")
        self.assertEqual(link["status"], "unproven")   # no file identity: the older shape, never joined

    def test_non_finite_region_is_unproven(self):
        for value in (float("nan"), float("inf"), True, "10"):
            with self.subTest(value=value):
                link, joined = self.link(self.receipt(start=value))
                self.assertEqual((link["status"], joined), ("unproven", None))

    def test_unknown_job_is_a_refusal_not_an_exception(self):
        class Missing:
            def job_status(self, job_id):
                raise ToolError("No job with that id")
        link, joined = quality._render_link(Missing(), "job", self.identity)
        self.assertEqual((link["status"], joined), ("refused", None))

    def test_preflight_must_match_the_render(self):
        receipt = self.receipt(renderer="r")
        matching = {"action": "preflight", "renderer": "r", "template": None, "project_token": "t", "revision": "r", "truncated": False}
        bridge = FakeBridge({"p": {"state": "completed", "result": matching}})
        link, joined = quality._preflight_link(bridge, "p", receipt)
        self.assertEqual((link["status"], joined), ("joined", matching))
        self.assertIn("without the renderer and template", link["reason"])
        for change in ({"revision": "old"}, {"project_token": "other"}, {"renderer": "another"}):
            bridge.replies["p"]["result"] = {**matching, **change}
            self.assertEqual(quality._preflight_link(bridge, "p", receipt)[0]["status"], "mismatch", change)
        self.assertEqual(quality._preflight_link(bridge, "p", None)[0]["status"], "unproven")

    def test_preflight_missing_a_key_on_both_sides_is_unproven_not_matched(self):
        receipt = self.receipt(renderer="r")
        del receipt["project_token"]
        reply = {"action": "preflight", "renderer": "r", "template": None, "revision": "r", "truncated": False}
        bridge = FakeBridge({"p": {"state": "completed", "result": reply}})
        self.assertEqual(quality._preflight_link(bridge, "p", receipt)[0]["status"], "unproven")

    def test_preflight_template_is_compared_with_the_render_template(self):
        receipt = self.receipt(renderer="r", template={"name": "Shorts"})
        reply = {"action": "preflight", "renderer": "r", "project_token": "t", "revision": "r", "truncated": False}
        bridge = FakeBridge({"p": {"state": "completed", "result": {**reply, "template": "Long"}}})
        self.assertEqual(quality._preflight_link(bridge, "p", receipt)[0]["status"], "mismatch")
        bridge.replies["p"]["result"] = {**reply, "template": "Shorts"}
        self.assertEqual(quality._preflight_link(bridge, "p", receipt)[0]["status"], "joined")


class TimelineTests(unittest.TestCase):
    """The preflight's findings placed on the file: no FFmpeg."""

    def place(self, findings, **result):
        audit = quality.Audit({})
        preflight = {"findings": findings, "problems": sum(1 for item in findings if item["severity"] == "problem"),
                     "warnings": sum(1 for item in findings if item["severity"] == "warning"), "truncated": False, **result}
        quality._timeline(audit, {"status": "joined"}, preflight, {"start": 10.0, "duration": 6.0})
        return audit

    def test_a_gap_inside_the_region_is_a_blocker_at_its_file_time(self):
        audit = self.place([{"severity": "problem", "code": "gap", "message": "No video from 12 to 13 s.", "start": 12.0, "end": 13.0}])
        finding = audit.findings[0]
        self.assertEqual((finding["domain"], finding["severity"], finding["start"], finding["end"]), ("editing", "blocker", 2.0, 3.0))
        self.assertEqual((finding["timeline_start"], finding["timeline_end"]), (12.0, 13.0))

    def test_faults_outside_the_region_stay_visible_but_do_not_condemn_the_file(self):
        audit = self.place([{"severity": "problem", "code": "gap", "message": "x", "start": start, "end": end} for start, end in ((2.0, 10.0), (16.0, 18.0))])
        self.assertEqual([item["severity"] for item in audit.findings], ["info", "info"])
        self.assertTrue(all(item["message"].startswith("Outside the exported region") and "start" not in item for item in audit.findings))

    def test_a_fault_across_the_edge_is_cut_to_the_file(self):
        finding = self.place([{"severity": "warning", "code": "source_overrun", "message": "x", "start": 8.0, "end": 11.0, "event_id": "7", "track_index": 1}]).findings[0]
        self.assertEqual((finding["start"], finding["end"], finding["event_id"], finding["track_index"]), (0.0, 1.0, "7", 1))

    def test_what_concerns_the_export_itself_is_no_fault_of_the_file(self):
        audit = self.place([{"severity": "warning", "code": code, "message": "x"} for code in quality.ABOUT_THE_EXPORT])
        self.assertEqual({item["severity"] for item in audit.findings}, {"info"})

    def test_a_cut_listing_is_truncated_never_measured(self):
        audit = self.place([{"severity": "warning", "code": "gap", "message": "x"}] * 200, warnings=260, truncated=True)
        self.assertEqual((audit.coverage[0]["status"], audit.coverage[0]["required"]), ("truncated", True))
        self.assertIn("260", audit.coverage[0]["detail"])
        self.assertEqual(quality._verdict(audit.findings, audit.coverage), "incomplete")

    def test_an_unknown_code_is_kept(self):
        self.assertEqual(self.place([{"severity": "problem", "code": "new_check", "message": "x"}]).findings[0]["domain"], "effects")


class RulesTests(unittest.TestCase):
    def finding(self, severity):
        return {"severity": severity, "certainty": "measured"}

    def test_precedence_is_fail_then_incomplete_then_review_then_pass(self):
        measured = {"status": "measured", "required": True}
        missing = {"status": "unavailable", "required": True}
        optional = {"status": "unavailable", "required": False}
        self.assertEqual(quality._verdict([self.finding("blocker")], [missing]), "fail")
        self.assertEqual(quality._verdict([self.finding("warning")], [missing]), "incomplete")
        self.assertEqual(quality._verdict([self.finding("warning")], [measured, optional]), "review")
        self.assertEqual(quality._verdict([self.finding("info")], [measured, optional]), "pass")
        self.assertEqual(quality._verdict([], [{"status": "human_required", "required": False}]), "pass")

    def test_finite_only(self):
        for value in (float("nan"), float("-inf"), True, "1", None):
            self.assertFalse(quality._finite(value))
        self.assertTrue(quality._finite(0))

    def test_incidents_beyond_the_list_are_counted_not_dropped(self):
        audit, seen = quality.Audit({}), []
        audit.several(list(range(25)), seen.append, lambda more, first: seen.append((more, first)))
        self.assertEqual(seen, [*range(20), (5, 20)])

    def test_pages_keep_order_and_stay_under_the_document_limit(self):
        findings = [{"n": number, "message": "é" * 300} for number in range(1, 2501)]
        pages = quality._pages(findings)
        self.assertGreater(len(pages), 2)
        self.assertEqual([item for page in pages for item in page], findings)
        for page in pages:
            self.assertLess(len(direction.canonical(page)) + 40 * len(page), direction.MAX_DOCUMENT - 40_000)


def black_when(expression, seconds=4, rate="30"):
    return f"testsrc2=s=160x90:r={rate}:d={seconds},drawbox=w=160:h=90:color=black:t=fill:enable='{expression}'"


@unittest.skipUnless(HAVE_MEDIA_TOOLS, SKIP_REASON)
class AuditTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.base = Path(cls.temp.name)
        cls.bridge = Bridge(cls.base / "bridge")
        cls.clean = cls.make("clean.mp4", "testsrc2=s=160x90:r=30:d=4", "sine=d=4,afade=t=out:st=3.5:d=0.4")
        cls.black = cls.make("black.mp4", black_when("between(t,1,1.5)+between(t,2,2.5)+between(t,3,3.5)"))

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    @classmethod
    def make(cls, name, *inputs, codec=("-c:v", "mpeg4", "-q:v", "2", "-c:a", "aac"), extra=()):
        out = cls.base / name
        ffmpeg(*[part for item in inputs for part in ("-f", "lavfi", "-i", item)], *codec, *extra, str(out))
        return out

    def audit(self, path=None, **arguments):
        return self.bridge.call("cutbridge_quality_check", {**({"path": str(path)} if path else {}), **arguments})

    def found(self, result, code):
        return [item for item in result["findings"] if item["code"] == code]

    def cover(self, result, check):
        return next((item for item in result["coverage"] if item["check"] == check), {"status": "measured" if check in result["measured"] else "absent"})

    def workspace(self):
        folder = self.base / f"edit-{uuid.uuid4().hex[:8]}"
        self.bridge.call("cutbridge_direction", {"action": "init", "workspace": str(folder)})
        return folder

    # The verdict and its limits

    def test_a_clean_render_passes_and_says_what_nobody_measured(self):
        result = self.audit(self.clean, expect={"width": 160, "height": 90, "fps": 30, "allowed_black": []})
        self.assertEqual((result["verdict"], result["counts"]["warning"], result["scope"]), ("pass", 0, "render"), result["findings"])
        self.assertIn("nothing about the timeline", self.cover(result, "timeline")["detail"])
        self.assertEqual(result["human_pending"], 3)
        self.assertEqual({item["check"] for item in result["coverage"] if item["status"] == "human_required"}, set(quality.HUMAN))
        self.assertEqual((result["target"]["path"], len(result["target"]["sha256"]), result["current"]), (str(self.clean), 64, True))
        for check in ("streams", "decode", "black", "still_picture", "light_flashes", "short_shots", "silence", "sound_cuts", "level_jumps", "loudness", "av_ends"):
            self.assertIn(check, result["measured"])
        self.assertLess(len(json.dumps(result, separators=(",", ":"))), 4096)

    def test_the_ends_of_sound_and_picture_follow_40_and_100_ms(self):
        # PCM keeps the length asked for to the sample; AAC would round it to its frames.
        cases = [(delta, side) for side in (-1, 1) for delta in (0.040, 0.041, 0.100, 0.101)]
        for delta, side in cases:
            with self.subTest(delta=delta, side=side):
                source = self.make(f"ends{side}{delta}.mov", "testsrc2=s=160x90:r=25:d=2", f"sine=r=48000:d={2 + side * delta:.3f}", codec=("-c:v", "mpeg4", "-c:a", "pcm_s16le"))
                result = self.audit(source)
                finding = self.found(result, "audio_ends_early" if side < 0 else "audio_ends_late")
                expected = [] if delta == 0.040 else ["blocker"] if delta == 0.101 else ["warning"]
                self.assertEqual([item["severity"] for item in finding], expected)
                if finding:
                    self.assertAlmostEqual(finding[0]["value"], delta, places=3)
                    self.assertAlmostEqual(finding[0]["end"] - finding[0]["start"], delta, places=3)
                self.assertEqual([item["severity"] for item in self.found(self.audit(source, expect={"max_av_end_delta_seconds": 0.2}), finding[0]["code"] if finding else "none")], [])

    def test_expected_streams_that_are_missing_are_blockers(self):
        silent = self.make("picture.mp4", "testsrc2=s=160x90:r=30:d=2")
        self.assertEqual(self.found(self.audit(silent, expect={"lufs_min": -20}), "audio_missing")[0]["severity"], "blocker")
        self.assertEqual(self.audit(silent)["verdict"], "pass")   # nothing asked for sound
        tone = self.make("tone.m4a", "sine=d=2")
        result = self.audit(tone, expect={"width": 160, "cuts": [1.0]})
        self.assertEqual(self.found(result, "video_missing")[0]["severity"], "blocker")
        self.assertEqual(self.cover(self.audit(tone), "picture")["status"], "not_applicable")

    def test_a_broken_file_never_passes(self):
        bad = self.base / "corrupt.mp4"
        bad.write_bytes(b"not a video at all" * 100)
        with self.assertRaises(ToolError):
            self.audit(bad)
        data = self.make("whole.mkv", "testsrc2=s=160x90:r=30:d=4").read_bytes()
        cut = self.base / "cut.mkv"
        cut.write_bytes(data[:len(data) // 2])
        self.assertEqual(self.audit(cut)["verdict"], "fail")

    def test_a_cover_picture_is_never_measured_as_the_picture(self):
        cover, song = self.make("cover.png", "color=c=red:s=64x64:d=1", codec=("-frames:v", "1")), self.base / "song.m4a"
        ffmpeg("-i", str(self.clean), "-i", str(cover), "-map", "0:a", "-map", "1:v", "-c:a", "copy", "-c:v", "mjpeg", "-disposition:v:0", "attached_pic", str(song))
        with self.assertRaisesRegex(ToolError, "cover picture"):
            self.audit(song)

    def test_one_frame_and_a_long_unicode_path(self):
        self.assertNotEqual(self.audit(self.make("one.mp4", "color=c=white:s=160x90:r=30:d=0.034", extra=("-frames:v", "1")))["verdict"], "fail")
        folder = self.base / ("dossier-é-数字-" + "x" * 60)
        folder.mkdir()
        copy = folder / "clip é 数.mp4"
        shutil.copyfile(self.clean, copy)
        self.assertEqual(self.audit(copy)["target"]["path"], str(copy))

    # Black and intent

    def test_black_follows_what_was_declared(self):
        unknown, none, planned = (self.audit(self.black, **more) for more in (
            {}, {"expect": {"allowed_black": []}}, {"expect": {"allowed_black": [{"start": at - 0.1, "end": at + 0.6} for at in (1, 2, 3)]}}))
        self.assertEqual([item["severity"] for item in self.found(unknown, "black")], ["warning"] * 3)
        self.assertEqual((none["verdict"], none["counts"]["blocker"]), ("fail", 3))
        self.assertEqual((planned["counts"]["blocker"], self.found(planned, "black_outside_allowed")), (0, []))
        self.assertIn("3 left out because expect.allowed_black", self.found(planned, "declared")[0]["message"])
        self.assertEqual(self.found(unknown, "still_picture"), [])   # one cause, one finding

    def test_a_single_black_frame_keeps_its_number_at_ntsc_rates(self):
        for rate in ("24000/1001", "30000/1001", "60000/1001", "25", "60"):
            with self.subTest(rate=rate):
                result = self.audit(self.make(f"gap{rate.replace('/', '_')}.mp4", black_when("eq(n,45)", 3, rate)))
                finding = self.found(result, "black_flash")[0]
                self.assertEqual((finding["frame"], finding["end_frame"], finding["certainty"]), (45, 46, "likely"))
                self.assertEqual([self.found(result, code) for code in ("light_flash", "short_shot")], [[], []])

    # Picture

    def test_holds_repeats_flashes_and_bars_are_found_at_their_frames(self):
        # Lossless: the first frames of a hold still settle in a lossy encode, so its edges are then a few frames off.
        hold = self.make("hold.mkv", "testsrc2=s=160x90:r=30:d=3", codec=("-vf", "loop=loop=30:size=1:start=45,setpts=N/30/TB", "-c:v", "ffv1"))
        finding = self.found(self.audit(hold), "still_picture")[0]
        self.assertEqual((finding["frame"], finding["end_frame"]), (44, 75))   # frame 44, shown 30 more times
        meant = self.audit(hold, intent={"still": [{"start": 1.4, "end": 2.6}]})
        self.assertEqual((self.found(meant, "still_picture"), len(self.found(meant, "declared"))), ([], 1))
        once = self.make("once.mkv", "testsrc2=s=160x90:r=30:d=3", codec=("-vf", "loop=loop=1:size=1:start=45,setpts=N/30/TB", "-c:v", "ffv1"))
        self.assertEqual([item["frame"] for item in self.found(self.audit(once), "repeated_frame")], [45])
        slow = self.audit(self.make("slow.mkv", "testsrc2=s=160x90:r=30:d=3,fps=60", codec=("-c:v", "ffv1")))
        self.assertEqual((self.found(slow, "lower_source_rate")[0]["value"], self.found(slow, "repeated_frame"), slow["verdict"]), (30, [], "pass"))
        flash = self.make("flash.mp4", "testsrc2=s=160x90:r=30:d=3,drawbox=w=160:h=90:color=white:t=fill:enable='between(n,45,46)'")
        found = self.found(self.audit(flash), "light_flash")
        self.assertEqual([(item["frame"], item["end_frame"]) for item in found], [(45, 47)])
        self.assertEqual(self.found(self.audit(flash, intent={"flashes": [1.5]}), "light_flash"), [])
        both = self.audit(self.make("both.mp4", "testsrc2=s=160x90:r=30:d=3,drawbox=w=160:h=90:color=white:t=fill:enable='between(n,45,46)',"
                                    "drawbox=w=160:h=90:color=black:t=fill:enable='eq(n,47)'"), expect={"allowed_black": [{"start": 1.4, "end": 1.7}]})
        self.assertEqual([item["frame"] for item in self.found(both, "light_flash")], [45])   # the black is planned, the white is not
        bars = self.audit(self.make("bars.mp4", "testsrc2=s=120x90:r=30:d=2,pad=160:90:20:0"))
        self.assertIn("left 12.", self.found(bars, "black_borders")[0]["message"])

    def test_cuts_that_were_not_expected_are_listed(self):
        two = self.make("cuts.mp4", "testsrc2=s=160x90:r=30:d=1", "mandelbrot=s=160x90:r=30", "testsrc2=s=160x90:r=30:d=1", codec=(
            "-filter_complex", "[1:v]trim=duration=1[m];[0:v]setsar=1[a];[m]setsar=1[b];[2:v]setsar=1[c];[a][b][c]concat=n=3:v=1[v]", "-map", "[v]", "-c:v", "mpeg4", "-q:v", "2"))
        result = self.audit(two, expect={"cuts": [1.0]})
        self.assertEqual([round(item["start"]) for item in self.found(result, "cut_unexpected")], [2])
        self.assertEqual(self.found(self.audit(two, expect={"cuts": [1.0, 2.0]}), "cut_unexpected"), [])

    # Sound

    def test_silence_clicks_jumps_and_hard_ends(self):
        quiet = self.make("quiet.wav", "aevalsrc='if(between(t,1,2),0,0.3*sin(2*PI*220*t))':d=4:s=48000", codec=())
        result = self.audit(quiet)
        self.assertEqual([(round(item["start"], 1), round(item["end"], 1)) for item in self.found(result, "silence")], [(1.0, 2.0)])
        self.assertEqual(self.found(self.audit(quiet, intent={"silence": [{"start": 1, "end": 2}]}), "silence"), [])
        self.assertEqual(len(self.found(result, "sound_cut_at_end")), 1)
        click = self.audit(self.make("click.wav", "aevalsrc='0.5*sin(2*PI*220*t+gte(t,2.0011)*2.2)':d=4:s=48000", codec=()))
        self.assertEqual([round(item["start"], 1) for item in self.found(click, "sound_click")], [2.0])
        jump = self.audit(self.make("jump.wav", "aevalsrc='if(lt(t,2),0.02,0.4)*sin(2*PI*220*t)':d=4:s=48000", codec=()))
        self.assertEqual([(round(item["start"], 1), item["severity"]) for item in self.found(jump, "level_jump")], [(2.0, "info")])

    def test_music_is_compared_with_speech_only_from_stems(self):
        speech = self.make("speech.wav", "aevalsrc='0.2*sin(2*PI*220*t)*between(t,1.2,3.2)':d=4:s=48000", codec=())
        loud = self.make("music.wav", "aevalsrc='if(lt(t,2),0.02,0.15)*sin(2*PI*110*t)':d=4:s=48000", codec=())
        stems = [{"path": str(speech), "role": "speech"}, {"path": str(loud), "role": "music"}]
        finding = self.found(self.audit(self.clean, stems=stems), "music_over_speech")[0]
        self.assertEqual((round(finding["start"], 1), round(finding["end"], 1)), (2.0, 3.2))
        self.assertAlmostEqual(finding["value"], 2.5, delta=0.2)
        self.assertEqual(self.cover(self.audit(self.clean), "music_under_speech")["status"], "not_applicable")
        alone = self.audit(self.clean, stems=stems[:1])
        self.assertEqual((self.cover(alone, "music_under_speech")["status"], alone["verdict"]), ("unavailable", "incomplete"))
        silent = self.make("no-track.mp4", "testsrc2=s=160x90:r=30:d=4")
        requested = self.audit(silent, stems=stems)
        coverage = self.cover(requested, "music_under_speech")
        self.assertEqual((requested["verdict"], coverage["status"], coverage["required"]), ("incomplete", "unavailable", True))
        self.assertTrue(self.found(requested, "audio_absent"))

    def test_beats_are_read_from_steady_music_only(self):
        asked = self.audit(self.clean, music={"path": str(self.clean)})   # 4 s: too short for a grid, and it was asked for
        self.assertEqual((self.cover(asked, "beats")["status"], asked["verdict"]), ("unavailable", "incomplete"))
        audit = quality.Audit({})
        grid = (0.0, 0.5, (0, 60), "music")
        quality._beats(audit, (grid, {"thirds": [0.4, 0.4, 0.39], "bpm": 120.0}), [{"time": 1.0}, {"time": 2.2}], 30, 0.0)
        self.assertEqual((audit.findings[0]["value"], audit.findings[0]["limit"], audit.findings[0]["severity"]), (1, 2, "info"))
        audit = quality.Audit({})
        quality._beats(audit, (grid, {"thirds": [0.4, 0.4, 0.1], "bpm": 120.0}), [{"time": 2.2}], 30, 0.0)
        self.assertEqual((audit.findings, audit.coverage[0]["status"]), ([], "unavailable"))

    # A pass that fails

    def test_a_failed_pass_costs_its_own_checks_and_never_passes(self):
        for name, checks in (("scenes", ("short_shots", "still_picture", "borders")), ("silences", ("silence", "sound_cuts"))):
            real = media.detect

            def broken(path, cache, kind, **more):
                if kind == name:
                    raise RuntimeError("exploded")
                return real(path, cache, kind, **more)
            with self.subTest(name=name), patch("cutbridge.quality.media.detect", side_effect=broken):
                result = self.audit(self.clean)
                self.assertEqual(result["verdict"], "incomplete")
                for check in checks:
                    self.assertEqual((self.cover(result, check)["status"], self.cover(result, check)["required"]), ("unavailable", True))
                self.assertIn("black", result["measured"])

    def test_a_list_cut_upstream_is_truncated(self):
        real = media.detect
        with patch("cutbridge.quality.media.detect", side_effect=lambda path, cache, kind, **more: {**real(path, cache, kind, **more), "truncated": True, "count": 1500}):
            result = self.audit(self.clean)
        self.assertEqual([self.cover(result, check)["status"] for check in ("silence", "short_shots")], ["truncated"] * 2)
        self.assertEqual(result["verdict"], "incomplete")

    def test_a_file_that_changes_during_or_after_the_measure_keeps_nothing(self):
        source = self.make("moving.mp4", "testsrc2=s=160x90:r=30:d=2")
        folder, real = self.workspace(), media.render_check

        def touch(*arguments, **more):
            os.utime(source, ns=(time.time_ns(), time.time_ns() + 10**9))
            return real(*arguments, **more)
        with patch("cutbridge.quality.media.render_check", side_effect=touch), self.assertRaisesRegex(ToolError, "changed while it was measured"):
            self.audit(source, workspace=str(folder))
        verdict = quality._verdict
        with patch("cutbridge.quality._verdict", side_effect=lambda *arguments: (os.utime(source, ns=(1, 2 * 10**18)), verdict(*arguments))[1]):
            with self.assertRaisesRegex(ToolError, "changed before its audit was kept"):
                self.audit(source, workspace=str(folder))
        self.assertEqual(self.bridge.call("cutbridge_direction", {"action": "list", "workspace": str(folder), "type": "audit"})["documents"], [])

    # Links

    def linked(self, preflight=None, **changes):
        """The clean file as VEGAS would have exported it from project second 10."""
        metadata = self.clean.stat()
        render = {"action": "render", "path": str(self.clean), "start": 10.0, "duration": 4.0, "project_token": "t", "revision": "r", "renderer": "MAGIX AVC", "project_fps": 30.0,
                  "template": {"name": "HD"}, "warnings": ["The template resamples."], "file": {"bytes": metadata.st_size, "modified_ns": str(metadata.st_mtime_ns)}, **changes}
        checked = {"action": "preflight", "project_token": "t", "revision": "r", "renderer": "MAGIX AVC", "template": "HD", "problems": 0, "warnings": 1, "truncated": False,
                   "findings": [{"severity": "warning", "code": "blended_frames", "message": "x", "start": 11.0, "end": 12.0, "track_index": 0, "event_id": "5"}], **(preflight or {})}
        jobs = {"a" * 32: {"state": "completed", "result": render}, "b" * 32: {"state": "completed", "result": checked}}
        with patch.object(self.bridge, "job_status", side_effect=jobs.__getitem__):
            return self.audit(self.clean, render_job_id="a" * 32, preflight_job_id="b" * 32)

    def test_a_linked_audit_gives_project_times(self):
        result = self.linked()
        self.assertEqual((result["scope"], result["links"]["render"]["status"], result["links"]["preflight"]["status"]), ("linked", "joined", "joined"))
        finding = self.found(result, "blended_frames")[0]
        self.assertEqual([finding[key] for key in ("start", "frame", "timeline_start", "timeline_frame", "event_id")], [1.0, 30, 11.0, 330, "5"])
        self.assertIn("timeline", result["measured"])
        self.assertEqual(len(self.found(result, "export_warning")), 1)
        self.assertLess(len(json.dumps(result, separators=(",", ":"))), 4096)

    def test_a_link_that_does_not_hold_makes_the_audit_incomplete(self):
        for changes, status in (({"file": {"bytes": 1, "modified_ns": "1"}}, "stale"), ({"path": str(self.black)}, "refused")):
            result = self.linked(**changes)
            self.assertEqual((result["links"]["render"]["status"], result["links"]["preflight"]["status"], result["scope"], result["verdict"]), (status, "unproven", "render", "incomplete"))
        self.assertEqual(self.linked({"revision": "older"})["links"]["preflight"]["status"], "mismatch")
        result = self.audit(self.clean, render_job_id=uuid.uuid4().hex)
        self.assertEqual((result["links"]["render"]["status"], result["verdict"]), ("refused", "incomplete"))

    def test_a_picture_that_starts_late_keeps_file_and_project_times_apart(self):
        audit = quality.Audit({})
        quality._timeline(audit, {"status": "joined"}, {"findings": [{"severity": "problem", "code": "gap", "message": "x", "start": 11.0, "end": 11.5}], "problems": 1, "warnings": 0},
                          {"start": 10.0, "duration": 6.0}, 0.1)
        self.assertEqual([audit.findings[0][key] for key in ("start", "end", "timeline_start")], [1.1, 1.6, 11.0])   # the file's clock starts with the sound

    def test_a_file_shorter_than_its_region_or_at_another_rate_is_said(self):
        result = self.linked(duration=6.0, project_fps=60.0)
        self.assertEqual([len(self.found(result, code)) for code in ("region_length_differs", "rate_differs_from_project")], [1, 1])

    # Keeping and reading

    def test_an_audit_is_kept_once_and_read_back_without_decoding(self):
        folder = self.workspace()
        first = self.audit(self.black, workspace=str(folder), limit=1)
        again = self.audit(self.black, workspace=str(folder), offset=1, limit=2, audit_key=first["audit_key"])
        self.assertEqual(first["audit"], again["audit"])
        self.assertEqual([first["findings"][0]["id"], again["findings"][0]["id"]], [f"{first['audit']}_q1", f"{first['audit']}_q2"])
        with patch("cutbridge.media._run", side_effect=AssertionError("decoded")):
            read = Bridge(self.base / "bridge").call("cutbridge_quality_check", {"workspace": str(folder), "audit": first["audit"]})
        for key in ("verdict", "audit_key", "counts", "coverage", "measured", "target", "total"):
            self.assertEqual(read[key], first[key])
        self.assertEqual((read["current"], "measured_utc" in read), (True, True))
        self.assertTrue(self.bridge.call("cutbridge_direction", {"action": "verify", "workspace": str(folder)})["ok"])
        slashes = self.audit(str(self.black).replace("\\", "/"), workspace=str(folder), limit=1)   # the same file, written the other way
        self.assertEqual((slashes["audit"], slashes["audit_key"]), (first["audit"], first["audit_key"]))
        with self.assertRaisesRegex(ToolError, "no audit"):
            self.audit(workspace=str(folder), audit="0" * 16)

    def test_same_size_and_time_cannot_reuse_measurements_for_different_content(self):
        codec = ("-c:v", "rawvideo", "-pix_fmt", "yuv420p")
        source = self.make("same.avi", "testsrc2=s=96x54:r=25:d=2", codec=codec)
        replacement = self.make("other.avi", "color=black:s=96x54:r=25:d=2", codec=codec)
        folder, stamp = self.workspace(), source.stat()
        arguments = {"workspace": str(folder), "expect": {"allowed_black": []}}
        first = self.audit(source, **arguments)
        self.assertEqual(first["verdict"], "pass")
        self.assertTrue(media.render_check(source, self.bridge.media_cache(), expect=arguments["expect"])["ok"])
        with patch("cutbridge.media._run", side_effect=AssertionError("unchanged media decoded twice")):
            self.assertEqual(self.audit(source, **arguments)["audit"], first["audit"])
        source.write_bytes(replacement.read_bytes())
        os.utime(source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        self.assertEqual((source.stat().st_size, source.stat().st_mtime_ns), (stamp.st_size, stamp.st_mtime_ns))
        second = self.audit(source, **arguments)
        self.assertNotEqual(first["target"]["sha256"], second["target"]["sha256"])
        self.assertEqual(second["verdict"], "fail")
        self.assertTrue(self.found(second, "black_outside_allowed"))
        self.assertFalse(self.audit(workspace=str(folder), audit=first["audit"])["current"])
        report = self.bridge.call("cutbridge_direction", {"action": "report", "workspace": str(folder)})
        page = Path(report["path"]).read_text("utf-8")
        self.assertIn("changed on disk since it was measured: same size and date, other content", page)
        self.assertNotIn("It was measured with", page)   # two equal sizes and dates side by side would deny the change
        self.assertFalse(media.render_check(source, self.bridge.media_cache(), expect=arguments["expect"])["ok"])

    def test_equal_size_stem_replacement_invalidates_its_level_measurements(self):
        speech = self.make("voice.wav", "aevalsrc=0.2*sin(2*PI*220*t):d=4:s=48000", codec=())
        music = self.make("bed.wav", "aevalsrc=0.01*sin(2*PI*110*t):d=4:s=48000", codec=())
        stems = [{"path": str(speech), "role": "speech"}, {"path": str(music), "role": "music"}]
        before = self.audit(self.clean, stems=stems)
        self.assertFalse(self.found(before, "music_over_speech"))
        stamp = music.stat()
        shutil.copyfile(speech, music)
        os.utime(music, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        self.assertEqual(music.stat().st_size, stamp.st_size)
        after = self.audit(self.clean, stems=stems)
        self.assertTrue(self.found(after, "music_over_speech"))
        self.assertNotEqual(after["audit_key"], before["audit_key"])

    def test_concurrent_publication_keeps_one_audit_and_one_set_of_pages(self):
        folder = self.workspace()
        audit, _ = quality._audit(self.bridge, {"path": str(self.black)}, None)
        start = Barrier(2)
        def publish(_):
            ws = direction.Workspace(folder, self.bridge.home)
            start.wait(timeout=5)
            return quality._store(ws, audit, None)
        with patch.object(quality, "DOCUMENT_BYTES", 1), ThreadPoolExecutor(2) as pool:
            ids = list(pool.map(publish, range(2)))
        self.assertEqual(ids[0], ids[1])
        docs = direction.Workspace(folder, self.bridge.home).index()
        self.assertEqual(sum(doc["type"] == "audit_page" for doc in docs.values()), len(audit["findings"]) - 1)
        self.assertTrue(self.bridge.call("cutbridge_direction", {"action": "verify", "workspace": str(folder)})["ok"])

    def test_a_kept_audit_says_when_the_file_is_no_longer_the_one_measured(self):
        folder, source = self.workspace(), self.base / "same-path.mp4"
        shutil.copyfile(self.clean, source)
        old = self.audit(source, workspace=str(folder))["audit"]
        shutil.copyfile(self.black, source)
        new = self.audit(source, workspace=str(folder))
        self.assertNotEqual(old, new["audit"])
        read = self.audit(workspace=str(folder), audit=old)
        self.assertEqual((read["current"], read["verdict"]), (False, "pass"))   # history: what it said stands, about the file that was there
        source.unlink()
        self.assertIsNone(self.audit(workspace=str(folder), audit=old)["current"])

    def test_a_large_audit_is_split_and_a_lost_page_is_said(self):
        folder, ws = self.workspace(), None
        ws = direction.Workspace(folder, self.bridge.home)
        findings = [{"n": number, "domain": "effects", "code": "gap", "severity": "blocker" if number < 3 else "warning", "certainty": "measured", "message": "m" * 300, "source": "s"}
                    for number in range(1, 1501)]
        audit, _ = quality._audit(self.bridge, {"path": str(self.clean)}, None)
        audit = {**audit, "findings": findings, "counts": {"blocker": 2, "warning": 1498, "info": 0, "by_domain": {"effects": 1500}}, "verdict": "fail"}
        audit_id = quality._store(ws, audit, None)
        seen, offset, sizes = [], 0, []
        while offset is not None:
            page = self.audit(workspace=str(folder), audit=audit_id, offset=offset, limit=100)
            seen += [item["n"] for item in page["findings"]]
            sizes.append(len(json.dumps(page)))
            offset = page["next_offset"]
        self.assertEqual(seen, list(range(1, 1501)))
        self.assertLess(max(sizes), 32_000)
        pages = [path for path in (folder / "documents").iterdir() if '"audit_page"' in path.read_text("utf-8")]
        pages[0].unlink()
        damaged = self.audit(workspace=str(folder), audit=audit_id, limit=1)
        self.assertEqual((damaged["verdict"], self.cover(damaged, "kept_findings")["status"]), ("fail", "incomplete"))
        self.assertIn("findings are lost", self.cover(damaged, "kept_findings")["detail"])
        self.assertEqual([quality.without({**audit, "verdict": verdict}, 3, 1)["verdict"] for verdict in ("pass", "review", "incomplete")], ["incomplete"] * 3)

    def test_a_workspace_that_cannot_be_written_is_said_and_the_measure_stands(self):
        folder = self.workspace()
        with patch("cutbridge.direction.put_server_locked", side_effect=OSError("disk full")):
            result = self.audit(self.clean, workspace=str(folder))
        self.assertEqual((result["not_stored"], "audit" in result, result["verdict"]), ("disk full", False, "pass"))
        with self.assertRaises(ToolError):
            self.audit(self.clean, workspace=str(self.base))   # not a workspace: refused before anything is decoded

    def test_paging_refuses_another_audit_and_counts_blockers_left(self):
        first = self.audit(self.black, expect={"allowed_black": []}, limit=1)
        self.assertEqual((first["counts"]["blocker"], first["blockers_after_page"], first["next_offset"]), (3, 2, 1))
        with self.assertRaisesRegex(ToolError, "audit_key does not match"):
            self.audit(self.black, offset=1, audit_key=first["audit_key"])
        self.assertEqual({item["domain"] for item in self.audit(self.black, domain="video")["findings"]}, {"video"})

    def test_a_background_audit_gives_the_foreground_result(self):
        folder = self.workspace()
        job = self.audit(self.black, workspace=str(folder), background=True)["job_id"]
        self.assertRegex(job, "^[0-9a-f]{32}$")
        deadline = time.monotonic() + 60
        while (status := self.bridge.job_status(job))["state"] == "running" and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertEqual((status["state"], status["kind"]), ("completed", "quality_check"))
        self.assertEqual(status["result"], self.audit(self.black, workspace=str(folder)))

    def test_an_audit_that_ends_after_its_deadline_was_served_keeps_nothing(self):
        folder, real = self.workspace(), quality._audit

        def late(*arguments):
            measured = real(*arguments)
            response = next(path for path in (self.bridge.home / "responses").glob("*.json") if json.loads(path.read_text("utf-8")).get("state") == "running")
            stored = json.loads(response.read_text("utf-8"))
            write_json(response, {**stored, "expires_utc": "2020-01-01T00:00:00Z"})
            self.assertEqual(self.bridge.job_status(stored["id"])["state"], "failed")   # a poller is told first
            return measured
        with patch("cutbridge.quality._audit", side_effect=late):
            job = self.audit(self.clean, workspace=str(folder), background=True)["job_id"]
            self.bridge._audits[job].join(60)
        self.assertEqual(self.bridge.job_status(job)["state"], "failed")
        self.assertEqual(self.bridge.call("cutbridge_direction", {"action": "list", "workspace": str(folder)})["documents"], [])

    # The direction

    def test_a_kit_and_an_unnamed_memory_case_are_compared(self):
        folder = self.workspace()
        put = lambda document: self.bridge.call("cutbridge_direction", {"action": "put", "workspace": str(folder), "document": document})["id"]
        kit = put({"cutbridge_doc": {"type": "kit", "version": 1}, "name": "k", "palette": {"colours": [{"color": "#7b2ff7"}], "tolerance_distance": 20},
                   "rhythm": {"average_shot_seconds": 1.0, "tolerance_seconds": 0.2}, "loudness": {"integrated_lufs": -14, "tolerance_lu": 1}})
        put({"cutbridge_doc": {"type": "intention", "version": 1}, "stance": "calm", "kit": kit})
        result = self.audit(self.clean, workspace=str(folder))
        self.assertEqual([len(self.found(result, code)) for code in ("kit_colour_absent", "kit_rhythm_differs", "kit_loudness_differs")], [1, 1, 1])
        self.assertIn("direction", result["measured"])
        self.assertEqual(self.cover(self.audit(self.clean), "direction")["status"], "not_applicable")

    def test_render_check_keeps_its_reply(self):
        cache = self.base / "cache-plain"
        expect = {"width": 1920, "allowed_black": [], "cuts": [1.0]}
        plain, structured = (media.render_check(self.black, cache, expect=expect, structured=flag) for flag in (False, True))
        self.assertFalse({"findings", "scene_changes", "scene_changes_total"} & plain.keys())
        for name, severity in (("problems", "problem"), ("warnings", "warning")):
            self.assertEqual(plain[name], [item["message"] for item in structured["findings"] if item["severity"] == severity])


if __name__ == "__main__":
    unittest.main()
