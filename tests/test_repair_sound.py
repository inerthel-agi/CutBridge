"""Tests of the sound repairs (lot K, K5) and K2's sound part.

Proposals are made on the fake connector of test_edit_plan (through test_repair's case), extended with event gains, track volumes and
envelopes. Media is generated with FFmpeg in a temporary folder; the levels the arithmetic is checked against are measured by FFmpeg's own
filters (volume, ebur128, volumedetect, atrim), never by cutbridge.
"""

from pathlib import Path
import hashlib
import os
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

from cutbridge import media, quality, repair_sound   # noqa: E402
from cutbridge.bridge import Bridge   # noqa: E402
import test_repair as TR   # noqa: E402


def ffmpeg(*args):
    """FFmpeg's text output (stderr) for one filter chain run."""
    done = subprocess.run([media._tool("ffmpeg"), "-hide_banner", "-nostdin", *args], capture_output=True, text=True)
    if done.returncode:
        raise RuntimeError(done.stderr[-400:])
    return done.stderr


def tone(path, expr, seconds=3):
    """A stereo-free 48 kHz 16-bit WAV of one expression of t (FFmpeg aevalsrc)."""
    ffmpeg("-v", "error", "-y", "-f", "lavfi", "-i", f"aevalsrc={expr}:s=48000:d={seconds}", "-c:a", "pcm_s16le", str(path))


def levels(path, gain=0.0, span=None):
    """(true peak dBTP, integrated LUFS, mean dB) of the file with a gain applied, over span seconds when given, as FFmpeg measures them."""
    chain = ([f"atrim=start={span[0]}:end={span[1]}", "asetpts=PTS-STARTPTS"] if span else []) + [f"volume={gain}dB"]
    base = ",".join(chain)
    loud = ffmpeg("-i", str(path), "-map", "0:a:0", "-af", f"{base},ebur128=peak=true", "-f", "null", "-")
    mean = ffmpeg("-i", str(path), "-map", "0:a:0", "-af", f"{base},volumedetect", "-f", "null", "-")
    peak = float(re.search(r"True peak:\s*Peak:\s*(\S+) dBFS", loud)[1])
    integrated = float(re.findall(r"I:\s+(\S+) LUFS", loud)[-1])   # the summary comes last; earlier lines are running values
    return peak, integrated, float(re.search(r"mean_volume: (\S+) dB", mean)[1])


def identity(path):
    data = Path(path).read_bytes()
    stat = Path(path).stat()
    return {"path": str(path), "bytes": stat.st_size, "modified_ns": str(stat.st_mtime_ns), "sha256": hashlib.sha256(data).hexdigest()}


class SoundConnector(TR.Connector):
    """The fake with the 1.5 wire additions: event gain_db (set by edit_event), track volume_db and the volume envelope."""

    def _step(self, action, args, dry):
        if action == "edit_event" and "gain_db" in args:
            self._event(args["event_id"])["gain_db"] = float(args.pop("gain_db"))
        return super()._step(action, args, dry)

    def _project(self, params):
        result = super()._project(params)
        for entry in result.get("tracks", []):
            source = self.tracks[entry["track_index"]]
            entry["volume_db"] = source.get("volume_db", 0.0)
            entry["volume_envelope"] = {"points": [dict(point) for point in source["envelope"]]} if source.get("envelope") else None
        return result


class SoundCase(TR.ProposalCase):
    def setUp(self):
        super().setUp()
        self.vegas.stop()
        self.vegas = SoundConnector(self.bridge.home)
        self.addCleanup(self.vegas.stop)
        self.tone = self.edit / "tone.wav"
        tone(self.tone, "0.5*sin(2*PI*440*t)")
        self.bed = self.edit / "bed.wav"
        tone(self.bed, "0.25*sin(2*PI*220*t)")
        self.target = identity(self.tone)

    def add(self, track_index, path, gain=0.0, start=0.0, duration=3.0):
        number = self.vegas._make(self.vegas._track("audio", track_index), {"path": str(path), "start": start, "duration": duration, "offset": 0.0})["event_id"]
        self.vegas.events[number]["gain_db"] = gain
        return number

    def finding(self, n, code, value, limit, unit="dBTP", **extra):
        return {"n": n, "domain": "audio", "code": code, "severity": "warning", "certainty": "measured", "message": f"{code}: {value} {unit}",
                "source": "test", "next": "look", "value": value, "limit": limit, "unit": unit, **extra}

    def sound_audit(self, findings, measures=None, link=None, coverage=(), key=None):
        key = key or hashlib.sha256(repr((findings, measures, link, coverage)).encode()).hexdigest()[:24]   # one audit per content, as the store keeps it
        audit = {"target": self.target, "verdict": "review", "scope": "render", "counts": {"blocker": 0, "warning": len(findings), "info": 0, "by_domain": {}},
                 "measures": measures or {}, "recipe": {"check_version": 4}, "links": {"render": link} if link else {}, "coverage": list(coverage),
                 "findings": findings, "audit_key": key}
        return quality._store(self.workspace(), audit, {"agent": "test"})

    def only(self, audit, sound=None, snapshot=None, **extra):
        """The one proposal of an audit: its stored body, with its id."""
        reply = self.propose(audit, snapshot or self.capture("before"), sound=sound or {}, **extra)
        self.assertEqual(len(reply["proposals"]), 1, reply)
        return self.doc(reply["proposals"][0]["proposal"]), reply["proposals"][0]["proposal"]


class LevelTests(SoundCase):
    def test_peak_gain_prediction_agrees_with_ffmpeg_before_and_after_a_real_apply(self):
        number = self.add(0, self.tone)
        peak0 = levels(self.tone)[0]
        before = self.capture("before")
        body, proposal = self.only(self.sound_audit([self.finding(1, "true_peak_above", peak0, peak0 - 3.0)]), snapshot=before)
        self.assertEqual(body["status"], "ready", body["blocked_by"])
        self.assertEqual((body["change"]["kind"], body["change"]["to"]), ("gain", -3.0))
        self.assertAlmostEqual(body["predicted"]["predicted"], peak0 - 3.0, places=3)
        preview = self.call("preview", proposal=proposal)
        done = self.apply(proposal, preview_id=preview["preview_id"], expected_revision=self.vegas.revision())
        self.assertEqual(done["state"], "completed", done)
        self.assertEqual(self.vegas.events[number]["gain_db"], -3.0)
        peak1 = levels(self.tone, self.vegas.events[number]["gain_db"])[0]
        self.assertAlmostEqual(peak1, body["predicted"]["predicted"], delta=0.1)   # the prediction is the measure plus the change
        after = self.capture("after")
        render = self.sound_audit([], measures={"true_peak_dbfs": peak1}, link=self.link(), key="f" * 24)
        verdict = self.call("verify", proposal=proposal, before=before, after=after, render=render)
        self.assertEqual((verdict["recommendation"], verdict["objective_met"], verdict["collateral"]), ("keep", True, 0), verdict)
        self.assertTrue(verdict["output"].startswith("checked on render"), verdict["output"])

    def test_the_gain_goes_to_the_event_that_the_measured_region_holds(self):
        self.add(0, self.tone, duration=1.0)
        later = self.add(0, self.tone, start=1.0, duration=1.0)
        link = self.link(region={"start": 1.0, "duration": 1.0})
        body, _ = self.only(self.sound_audit([self.finding(1, "true_peak_above", -3.0, -6.0)], link=link), sound={"path": str(self.tone), "clipped": False})
        self.assertEqual(body["status"], "ready", body)
        self.assertEqual((body["change"]["kind"], body["change"]["event"]), ("gain", later))
        whole, _ = self.only(self.sound_audit([self.finding(1, "true_peak_above", -3.0, -6.0)]), sound={"path": str(self.tone), "clipped": False})   # both were measured: the track carries them
        self.assertEqual(whole["change"]["kind"], "volume")

    def test_a_volume_on_the_second_sound_track_is_planned_for_that_track(self):
        self.add(0, self.bed)
        self.add(1, self.tone)
        body, proposal = self.only(self.sound_audit([self.finding(1, "loudness_below", -20.0, -16.0, unit="LUFS")]))
        self.assertEqual((body["status"], body["change"]["kind"]), ("ready", "volume"), body["blocked_by"])
        self.assertEqual([(track["order"], track["key"]) for track in self.doc(body["plan"])["tracks"]], [(0, "above0"), (1, "sound")])
        step = self.call("preview", proposal=proposal)
        self.assertEqual(step["verdict"], "ready", step)
        params = next(step["params"] for step in self.vegas.received[-1]["steps"] if step["action"] == "set_audio")
        self.assertEqual((params["track_index"], params["volume_db"]), (body["change"]["track"], body["change"]["to"]))

    def test_loudness_below_raises_the_track_volume_and_the_fresh_measure_matches(self):
        track = 0
        self.add(track, self.tone)
        loud0 = levels(self.tone)[1]
        before = self.capture("before")
        body, proposal = self.only(self.sound_audit([self.finding(1, "loudness_below", loud0, loud0 + 4.0, unit="LUFS")]), snapshot=before)
        self.assertEqual((body["status"], body["change"]["kind"], body["change"]["to"]), ("ready", "volume", 4.0), body.get("blocked_by"))
        preview = self.call("preview", proposal=proposal)
        self.assertEqual(self.apply(proposal, preview_id=preview["preview_id"], expected_revision=self.vegas.revision())["state"], "completed")
        self.assertEqual(self.vegas.tracks[track]["volume_db"], 4.0)
        loud1 = levels(self.tone, self.vegas.tracks[track]["volume_db"])[1]
        self.assertAlmostEqual(loud1, loud0 + 4.0, delta=0.1)
        render = self.sound_audit([], measures={"integrated_lufs": loud1}, link=self.link(), key="a" * 24)
        verdict = self.call("verify", proposal=proposal, before=before, after=self.capture("after"), render=render)
        self.assertEqual(verdict["recommendation"], "keep", verdict)

    def test_a_change_above_the_bound_is_a_review_not_a_plan(self):
        self.add(0, self.tone)
        body, _proposal = self.only(self.sound_audit([self.finding(1, "loudness_below", -40.0, -16.0, unit="LUFS")]))
        self.assertEqual(body["status"], "review")
        self.assertIn("12 dB bound", body["blocked_by"][0])
        self.assertNotIn("plan", body)

    def test_two_events_on_two_tracks_are_a_review_that_names_both(self):
        self.add(0, self.tone)
        self.add(1, self.tone)
        body, _proposal = self.only(self.sound_audit([self.finding(1, "true_peak_above", -1.0, -4.0)]))
        self.assertEqual(body["status"], "review")
        self.assertEqual(sorted(item["track"] for item in body["candidates"]), [0, 1])

    def test_no_event_of_the_file_is_unresolved_and_so_is_a_value_inside_its_limit(self):
        body, _proposal = self.only(self.sound_audit([self.finding(1, "true_peak_above", -1.0, -4.0)]))
        self.assertEqual(body["status"], "unresolved")
        self.assertIn("no audio event", body["blocked_by"][0])
        self.add(0, self.tone)
        body, _proposal = self.only(self.sound_audit([self.finding(2, "true_peak_above", -5.0, -4.0)]))
        self.assertEqual(body["status"], "unresolved")
        self.assertIn("not outside its limit", body["blocked_by"][0])

    def test_an_event_gain_that_is_not_reported_is_a_review(self):
        number = self.add(0, self.tone)
        self.vegas.events[number]["gain_db"] = None
        body, _proposal = self.only(self.sound_audit([self.finding(1, "true_peak_above", -1.0, -4.0)]))
        self.assertEqual(body["status"], "review")
        self.assertIn("not reported", body["blocked_by"][0])


class ClipTests(SoundCase):
    def test_a_clipped_source_is_detected_by_flat_tops_and_refused(self):
        clipped = self.edit / "clipped.wav"
        tone(clipped, "2*sin(2*PI*440*t)")
        self.assertEqual(repair_sound.clipped(self.tone), 0)
        self.assertGreater(repair_sound.clipped(clipped), 0)
        self.target = identity(clipped)
        self.add(0, clipped)
        peak = levels(clipped)[0]
        body, _proposal = self.only(self.sound_audit([self.finding(1, "true_peak_above", peak, peak - 3.0)]), sound={"path": str(clipped)})
        self.assertEqual(body["status"], "unresolved")
        self.assertIn("clipped flat tops", body["blocked_by"][0])
        self.assertNotIn("plan", body)

    def test_a_caller_who_knows_the_source_is_clipped_refuses_without_a_scan(self):
        self.add(0, self.tone)
        peak = levels(self.tone)[0]
        body, _proposal = self.only(self.sound_audit([self.finding(1, "true_peak_above", peak, peak - 3.0)]), sound={"clipped": True})
        self.assertEqual((body["status"], body["predicted"]["clipping"]), ("unresolved", "given by the caller"))


class DuckTests(SoundCase):
    def duck_finding(self, **extra):
        return self.finding(1, "music_over_speech", 6.0, 12.0, unit="dB", **{"timeline_start": 0.6, "timeline_end": 2.4, **extra})

    def test_a_duck_over_the_speech_span_is_ready_and_writes_the_predicted_depth(self):
        self.add(0, self.bed)
        body, proposal = self.only(self.sound_audit([self.duck_finding()]), sound={"music": str(self.bed)})
        self.assertEqual(body["status"], "ready", body["blocked_by"])
        self.assertEqual(body["change"]["kind"], "duck")
        self.assertAlmostEqual(body["predicted"]["predicted"], 12.0, places=3)   # the gap 6 dB plus the 6 dB duck
        plan = self.doc(body["plan"])
        self.assertEqual(plan["ducks"][0]["speech"], [{"start": 15, "end": 60}])   # 0.6 s and 2.4 s at 25 fps
        preview = self.call("preview", proposal=proposal)
        self.assertEqual(self.apply(proposal, preview_id=preview["preview_id"], expected_revision=self.vegas.revision())["state"], "completed")
        envelope = self.vegas.tracks[0]["envelope"]
        depth = min(point["volume_db"] for point in envelope)
        self.assertAlmostEqual(depth, body["change"]["depth_db"], places=2)
        before = levels(self.bed, 0.0, (0.6, 2.4))[2]
        after = levels(self.bed, depth, (0.6, 2.4))[2]
        self.assertAlmostEqual(after - before, depth, delta=0.05)   # FFmpeg's own level change over the span

    def test_a_duck_is_kept_when_the_fresh_stems_show_no_masked_span(self):
        self.add(0, self.bed)
        before = self.capture("before")
        body, proposal = self.only(self.sound_audit([self.duck_finding()]), sound={"music": str(self.bed)}, snapshot=before)
        preview = self.call("preview", proposal=proposal)
        self.apply(proposal, preview_id=preview["preview_id"], expected_revision=self.vegas.revision())
        coverage = [{"check": "music_under_speech", "domain": "audio", "status": "measured", "required": True}]
        render = self.sound_audit([], coverage=coverage, link=self.link())
        verdict = self.call("verify", proposal=proposal, before=before, after=self.capture("after"), render=render)
        self.assertEqual((verdict["recommendation"], verdict["objective_met"]), ("keep", True), verdict)

    def test_one_duck_over_several_spans_is_as_deep_as_its_most_masked_passage_needs(self):
        self.add(0, self.bed)
        findings = [self.duck_finding(timeline_start=0.4, timeline_end=1.2), self.finding(2, "music_over_speech", 3.0, 12.0, unit="dB", timeline_start=1.6, timeline_end=2.4),
                    self.finding(3, "music_over_speech", 1.0, 12.0, unit="dB", timeline_start=2.6, timeline_end=2.9)]      # the last one lies outside the spans
        speech = [{"start": 0.52, "end": 1.2}, {"start": 1.72, "end": 2.4}]
        before = self.capture("before")
        reply = self.propose(self.sound_audit(findings), before, sound={"music": str(self.bed), "speech": speech}, findings=[1])["proposals"]
        body, proposal = self.doc(reply[0]["proposal"]), reply[0]["proposal"]
        self.assertEqual((body["status"], body["change"]["depth_db"], body["baseline"]), ("ready", -9.0, {"measured": 3.0}), body["blocked_by"])
        preview = self.call("preview", proposal=proposal)
        self.apply(proposal, preview_id=preview["preview_id"], expected_revision=self.vegas.revision())
        coverage = [{"check": "music_under_speech", "domain": "audio", "status": "measured", "required": True}]
        # The audit reads 0.4 s blocks: a passage that is still masked can start before the span it covers.
        render = self.sound_audit([self.finding(1, "music_over_speech", 9.0, 12.0, unit="dB", timeline_start=1.6, timeline_end=2.4)], coverage=coverage, link=self.link())
        verdict = self.call("verify", proposal=proposal, before=before, after=self.capture("after"), render=render)
        self.assertEqual((verdict["recommendation"], verdict["objective_met"]), ("revert", False), verdict)

    def test_a_masked_passage_without_a_place_on_the_timeline_counts_too(self):
        self.add(0, self.bed)
        findings = [self.finding(number, "music_over_speech", gap, 12.0, unit="dB", start=number, end=number + 0.8) for number, gap in ((1, 6.0), (2, 3.0))]     # an audit that no render receipt places
        body, _proposal = self.only(self.sound_audit(findings), sound={"music": str(self.bed), "speech": [{"start": 0.6, "end": 2.4}]}, findings=[1])
        self.assertEqual((body["status"], body["change"]["depth_db"]), ("ready", -9.0), body["blocked_by"])

    def test_one_passage_past_the_bound_keeps_the_whole_duck_for_a_person(self):
        self.add(0, self.bed)
        more = self.finding(2, "music_over_speech", -4.0, 12.0, unit="dB", timeline_start=1.6, count=3)        # "3 more places", with the smallest gap among them
        reply = self.propose(self.sound_audit([self.duck_finding(timeline_end=1.2), more]), self.capture("before"), findings=[1],
                             sound={"music": str(self.bed), "speech": [{"start": 0.6, "end": 1.2}, {"start": 2.0, "end": 2.4}]})["proposals"]
        body = self.doc(reply[0]["proposal"])
        self.assertEqual(body["status"], "review")
        self.assertIn("16.0 dB needed", body["blocked_by"][0])

    def test_an_envelope_that_a_duck_would_replace_is_a_review_for_the_user(self):
        self.add(0, self.bed)
        self.vegas.tracks[0]["envelope"] = [{"time": 0.0, "volume_db": -3.0}, {"time": 2.0, "volume_db": -1.0}]
        body, _proposal = self.only(self.sound_audit([self.duck_finding()]), sound={"music": str(self.bed)})
        self.assertEqual(body["status"], "review")
        self.assertIn("would replace it", body["blocked_by"][0])
        self.assertNotIn("plan", body)

    def test_missing_music_stem_leaves_the_balance_unverified(self):
        self.add(0, self.bed)
        body, _proposal = self.only(self.sound_audit([self.duck_finding()]))
        self.assertEqual(body["status"], "review")
        self.assertIn("balance is unverified", body["blocked_by"][0])

    def test_a_masked_span_without_a_timeline_position_is_unresolved(self):
        self.add(0, self.bed)
        finding = self.finding(1, "music_over_speech", 6.0, 12.0, unit="dB")
        body, _proposal = self.only(self.sound_audit([finding]), sound={"music": str(self.bed)})
        self.assertEqual(body["status"], "unresolved")
        self.assertIn("sound.speech", body["blocked_by"][0])


class EndAndAuditTests(SoundCase):
    def test_a_stream_that_ends_early_asks_for_a_fresh_export_and_no_plan(self):
        finding = self.finding(1, "audio_ends_early", 0.4, None, unit="s")
        finding.pop("limit")
        body, _proposal = self.only(self.sound_audit([finding]))
        self.assertEqual(body["status"], "review")
        self.assertIn("export again", body["blocked_by"][0])
        self.assertNotIn("plan", body)

    def test_an_unrelated_gain_change_beside_the_repair_is_collateral_and_stops_the_run(self):
        number = self.add(0, self.tone)
        other = self.add(0, self.bed)
        peak0 = levels(self.tone)[0]
        before = self.capture("before")
        body, proposal = self.only(self.sound_audit([self.finding(1, "true_peak_above", peak0, peak0 - 3.0)]), snapshot=before)
        preview = self.call("preview", proposal=proposal)
        self.apply(proposal, preview_id=preview["preview_id"], expected_revision=self.vegas.revision())
        self.vegas.events[other]["gain_db"] = -6.0   # an unrelated level change on the other clip
        after = self.capture("after")
        render = self.sound_audit([], measures={"true_peak_dbfs": levels(self.tone, self.vegas.events[number]["gain_db"])[0]}, link=self.link())
        verdict = self.call("verify", proposal=proposal, before=before, after=after, render=render)
        self.assertEqual((verdict["recommendation"], verdict["collateral"]), ("unresolved", 1), verdict)
        self.assertEqual(self.call("status", proposal=proposal)["stop"]["reason"], "collateral")

    def test_verify_without_a_fresh_render_claims_nothing(self):
        number = self.add(0, self.tone)
        peak0 = levels(self.tone)[0]
        before = self.capture("before")
        body, proposal = self.only(self.sound_audit([self.finding(1, "true_peak_above", peak0, peak0 - 3.0)]), snapshot=before)
        preview = self.call("preview", proposal=proposal)
        self.apply(proposal, preview_id=preview["preview_id"], expected_revision=self.vegas.revision())
        verdict = self.call("verify", proposal=proposal, before=before, after=self.capture("after"))
        self.assertEqual(verdict["recommendation"], "unresolved")
        self.assertIn("not claimed", verdict["output"])
        self.assertEqual(self.vegas.events[number]["gain_db"], -3.0)


class RenderTests(unittest.TestCase):
    """K2's sound part: a real audit of a generated render at 30 fps, read against a 25 fps project, whose sound starts 0.8 s late."""

    def test_findings_of_a_late_sound_at_another_rate_land_on_the_project_frame(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            root = Path(folder)
            with patch.dict(os.environ):
                for name in ("CUTBRIDGE_CACHE_DIR", "CUTBRIDGE_OUTPUT_ROOT", "CUTBRIDGE_MEMORY"):
                    os.environ.pop(name, None)
                bridge = Bridge(root / "bridge")
                mp4 = root / "late.mp4"
                try:
                    ffmpeg("-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=160x90:rate=30", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
                           "-filter_complex", "[1:a]adelay=800|800[a]", "-map", "0:v", "-map", "[a]", "-t", "3", "-c:v", "mpeg4", "-c:a", "aac", str(mp4))
                except RuntimeError as error:
                    self.skipTest(f"the mpeg4 and aac encoders are needed: {error}")
                stat = mp4.stat()
                receipt = {"action": "render", "path": str(mp4), "start": 2.0, "duration": 3.0, "project_token": "t", "revision": "r",
                           "project_fps": 25.0, "file": {"bytes": stat.st_size, "modified_ns": str(stat.st_mtime_ns)}}
                jobs = {"a" * 32: {"state": "completed", "result": receipt}}
                with patch.object(bridge, "job_status", side_effect=jobs.__getitem__):
                    audit, _before = quality._audit(bridge, {"path": str(mp4), "render_job_id": "a" * 32}, None)
        findings = {item["code"]: item for item in audit["findings"]}
        self.assertIn("rate_differs_from_project", findings)
        silence = findings["silence"]
        self.assertEqual((silence["start"], silence["timeline_start"]), (0.0, 2.0))
        self.assertEqual(silence["timeline_frame"], 50)   # 2.0 s of the project at 25 fps, not of the file at 30 fps
        self.assertEqual(audit["links"]["render"]["status"], "joined")


if __name__ == "__main__":
    unittest.main()
