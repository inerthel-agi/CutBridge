"""--summary: the compact form keeps what a decision needs and stays within 4 KiB for the reference sizes."""

import json
import unittest

from cutbridge import summary
from cutbridge.schemas import ToolError

LONG = "D:\\Media\\" + "a long folder name\\" * 7 + "show.mp4"
PT, REV, JOB = "0" * 32, "0" * 16, "a" * 32


def size(value):
    return len(json.dumps(value, ensure_ascii=True, separators=(",", ":")).encode("ascii"))


def project_reply():
    tracks = [{"track_index": index, "type": "video", "name": f"V{index}", "mute": False, "solo": False, "event_count": 500,
               "start": 0.0, "end": 600.0, "events": [{"event_id": str(number), "start": float(number), "duration": 1.0,
                                                       "name": "clip " + "x" * 40, "track_index": index} for number in range(500)]}
              for index in range(3)]
    return {"job_id": JOB, "state": "completed", "result": {"path": "D:\\Media\\show.veg", "duration": 600.0, "video": {"width": 1920},
                                                            "markers": 2, "track_count": 3, "event_count": 1500, "project_token": PT,
                                                            "revision": REV, "tracks_truncated": False, "returned_events": 0,
                                                            "tracks": tracks}}


def dry_run_reply(steps=64, partial=(10, 40)):
    rows = []
    for index in range(steps):
        status = "partial" if index in partial else "ready"
        rows.append({"index": index, "action": "ripple", "status": status, "makes": [f"$0.{index}"], "effect": "text",
                     "unverified": ["text", "envelope"] if status == "partial" else [], "warnings": ["w" * 60] * 3,
                     "reason": "partial: a time-stretched source is not modelled" if status == "partial" else ""})
    listed = [{"change": "changed", "event_id": str(number), "track_index": 0, "steps": [0], "before": {"start": 1}, "after": {"start": 0}}
              for number in range(200)]
    introduced = [{"code": "gap", "severity": "problem", "message": "gap of 2 s", "start": 3.0, "end": 5.0, "track_index": 0,
                   "event_ids": ["1"], "step": 0} for _ in range(3)]
    introduced += [{"code": "overlap", "severity": "warning", "message": "overlap", "start": 1.0, "end": 2.0, "track_index": 1,
                    "event_ids": ["2"], "step": 1} for _ in range(50)]
    return {"job_id": JOB, "state": "completed", "result": {
        "preview": True, "applied": False, "verdict": "partial", "project_token": PT, "revision": REV, "timeline_unchanged": True,
        "preview_id": "c" * 32, "step_count": steps, "steps_ready": steps - len(partial), "steps_partial": len(partial), "steps_blocked": 0,
        "steps_not_evaluated": 0, "blocked_step": None, "duration": {"before": 8.0, "after": 6.0},
        "event_count": {"before": 4, "after": 4}, "track_count": {"before": 2, "after": 2}, "steps": rows,
        "events": {"created": 0, "deleted": 0, "changed": 200, "listed": listed, "truncated": True},
        "moves": [{"step": index, "shift_seconds": -2.0, "events": 2, "tracks": [0, 1], "from": 5.0} for index in range(30)],
        "tracks": {"affected": [0, 1], "created": []}, "markers": {"before": 1, "after": 1, "moved": 0},
        "issues": {"introduced": introduced, "introduced_total": len(introduced), "resolved_total": 1, "preexisting": [],
                   "preexisting_total": 0},
        "timing_ms": {"read": 12, "forecast": 3}, "limits": "text " * 40}}


def quality_reply(findings=200):
    measured = ["streams", "decode", "av_ends", "black", "still_picture", "repeated_frames", "light_flashes", "exposure", "borders", "short_shots",
                "loudness", "silence", "sound_cuts", "level_jumps"]
    coverage = [{"check": name, "domain": "video", "status": "human_required", "detail": "Watch it once. " * 4} for name in ("watch_and_listen", "sync_by_eye", "effects_by_eye")]
    coverage += [{"check": name, "domain": "editing", "status": "not_applicable", "detail": "no expect given"} for name in ("expected_format", "unexpected_cuts", "beats", "direction")]
    coverage.append({"check": "timeline", "domain": "effects", "status": "truncated", "required": True, "detail": "the preflight found 260 faults and lists 200"})
    items = []
    for number in range(findings):
        severity = "blocker" if number in (5, 90, 150) else "warning"
        items.append({"id": f"{'f' * 24}_q{number + 1}", "n": number + 1, "domain": "sync", "code": "audio_ends_early",
                      "severity": severity, "certainty": "measured", "message": "Audio ends 75 ms before the picture: " + "m" * 40,
                      "start": 5.93, "end": 6.0, "frame": 178, "value": 0.075, "limit": 0.04, "unit": "s",
                      "source": "FFmpeg stream times", "next": "Re-render with audio that ends with the picture."})
    return {"job_id": JOB, "state": "completed", "kind": "quality_check", "result": {
        "kind": "quality", "verdict": "fail", "scope": "render", "audit_key": "e" * 24, "target": {"path": LONG, "sha256": "5" * 64},
        "current": True, "measures": {"duration": 6.0, "frames": 180}, "counts": {"blocker": 3, "warning": findings - 3, "info": 0},
        "measured": measured, "coverage": coverage, "findings": items, "total": findings, "offset": 0, "next_offset": 20, "human_pending": 2,
        "links": {}, "warnings": []}}


class SummaryTests(unittest.TestCase):
    def test_a_project_of_1500_events_is_listed_by_track_within_4_kib(self):
        # A track summary was sent (summary: true): its events are dropped and counted, as an older connector's full reply would be.
        compact = summary.compact("vegas_get_project", project_reply(), {"summary": True})
        self.assertLessEqual(size(compact), 4096)
        self.assertTrue(all("events" not in track for track in compact["result"]["tracks"]))
        self.assertEqual(compact["result"]["project_token"], PT)
        self.assertEqual(compact["result"]["revision"], REV)
        self.assertEqual(compact["job_id"], JOB)
        self.assertEqual([track["event_count"] for track in compact["result"]["tracks"]], [500, 500, 500])
        self.assertTrue(all(track["events_left_out"] == 500 for track in compact["result"]["tracks"]))
        self.assertTrue(any("vegas_get_project" in note for note in compact["omitted"]))

    def test_a_page_of_events_keeps_its_events_so_it_can_be_read(self):
        compact = summary.compact("vegas_get_project", project_reply(), {"offset": 0, "limit": 5})
        self.assertLessEqual(size(compact), 4096)
        for track in compact["result"]["tracks"]:
            self.assertEqual(len(track["events"]), 5, "the first events of the page are kept")
            self.assertEqual(track["events_total"], 500)
        self.assertTrue(any("495 of 500 not shown" in note and "without --summary" in note for note in compact["omitted"]), compact["omitted"])

    def test_a_track_list_cut_by_summary_points_to_track_indices_not_offset(self):
        tracks = [{"track_index": index, "type": "audio", "name": "A", "mute": False, "solo": False, "event_count": 2,
                   "start": 0.0, "end": 9.0} for index in range(12)]
        compact = summary.compact("vegas_get_project", {"state": "completed", "result": {"tracks": tracks, "project_token": PT}},
                                  {"summary": True})
        self.assertEqual(len(compact["result"]["tracks"]), 5)
        self.assertEqual(compact["result"]["tracks_total"], 12)
        self.assertTrue(any("track_indices" in note for note in compact["omitted"]))
        self.assertFalse(any("page with offset" in note for note in compact["omitted"]))

    def test_a_64_step_dry_run_keeps_every_reason_and_the_verdict_within_4_kib(self):
        compact = summary.compact("vegas_batch", dry_run_reply())
        result = compact["result"]
        self.assertLessEqual(size(compact), 4096)
        self.assertEqual((result["verdict"], result["preview_id"], result["steps_partial"]), ("partial", "c" * 32, 2))
        self.assertEqual(result["blocked_step"], None)
        self.assertEqual({step["index"] for step in result["steps"]}, {10, 40}, "every not-ready step is kept")
        self.assertTrue(all(step["reason"] and step["unverified"] for step in result["steps"]))
        self.assertEqual(len(result["ready_step_indices"]), 62)
        self.assertEqual(result["issues"]["introduced_total"], 53)
        self.assertEqual(sum(1 for item in result["issues"]["introduced"] if item["severity"] == "problem"), 3, "every problem is kept")
        self.assertEqual(result["events"]["listed_total"], 200)
        self.assertEqual(result["ready_step_warnings_total"], 62 * 3)
        self.assertTrue(result["ready_step_warnings"][0]["warnings"][0].startswith("w"), "a ready step's warning is shown")
        self.assertTrue(any("warnings of 62 ready steps" in note for note in compact["omitted"]))

    def test_a_dry_run_says_what_it_does_not_understand(self):
        reply = dry_run_reply(3, partial=(1,))
        reply["result"]["steps"][0]["warnings"] = []
        reply["result"]["steps"] += [None, 5]
        compact = summary.compact("vegas_batch", reply)
        self.assertEqual(compact["result"]["steps"][0]["makes"], ["$0.1"])
        self.assertEqual([step["index"] for step in compact["result"]["ready_step_warnings"]], [2])
        self.assertTrue(any("2 entries of an unknown shape" in note for note in compact["omitted"]))

    def test_a_quality_check_with_200_findings_keeps_blockers_and_the_gaps_within_4_kib(self):
        compact = summary.compact("cutbridge_job_status", quality_reply())
        result = compact["result"]
        self.assertLessEqual(size(compact), 4096)
        self.assertEqual(result["verdict"], "fail")
        self.assertEqual(result["counts"]["blocker"], 3)
        blockers = [item for item in result["findings"] if item["severity"] == "blocker"]
        self.assertEqual(len(blockers), 3, "every blocker is kept")
        self.assertEqual(result["findings_total"], 200)
        self.assertEqual(result["next_offset"], 20)
        self.assertEqual((result["target"]["sha256"], result["target"]["path"]), ("5" * 64, LONG), "the file is named in full")
        self.assertEqual((len(result["measured"]), len(result["coverage"])), (14, 8), "every check that was not measured stays visible")
        self.assertIn("260 faults", result["coverage"][-1]["detail"])
        self.assertTrue(any("cutbridge_quality_check" in note for note in compact["omitted"]))

    def test_the_first_page_of_an_audit_is_counted_against_the_audit(self):
        reply = quality_reply(49)
        page = reply["result"]
        page.update(findings=page["findings"][:20], total=49, next_offset=20, blockers_after_page=0)
        compact = summary.compact("cutbridge_job_status", reply)["result"]
        self.assertEqual(compact["findings_total"], 49)
        self.assertTrue(any(f"{49 - len(compact['findings'])} of 49 not shown" in note for note in summary.compact("cutbridge_job_status", reply)["omitted"]))

    def test_a_shortened_edit_receipt_points_to_the_existing_job(self):
        reply = {"job_id": JOB, "state": "completed", "result": {"steps": [{"index": i} for i in range(10)]}}
        hint = " ".join(summary.compact("vegas_batch", reply)["omitted"])
        self.assertIn("cutbridge_job_status", hint)
        self.assertIn(JOB, hint)
        self.assertNotIn("run the same call", hint)

    def test_a_failed_job_keeps_its_state_and_error_whole(self):
        error = "The render stopped: " + "detail " * 60
        reply = {"job_id": JOB, "state": "failed", "kind": "render_check", "error": error}
        compact = summary.compact("cutbridge_job_status", reply)
        self.assertEqual((compact["state"], compact["error"]), ("failed", error))

    def test_an_unknown_job_shape_is_returned_whole(self):
        reply = {"id": JOB, "state": "completed", "result": {"mystery": list(range(100))}}
        compact = summary.compact("cutbridge_job_status", reply)
        self.assertEqual(compact["result"]["mystery"], list(range(100)))
        self.assertIn("returned whole", compact["summary_note"])

    def test_refused_tools_stop_before_running(self):
        for name in ("cutbridge_direction", "cutbridge_list_media", "cutbridge_fx_bake", "vegas_snapshot"):
            with self.subTest(tool=name), self.assertRaisesRegex(ToolError, "not available"):
                summary.refusal(name)
        summary.refusal("vegas_split_event")

    def test_a_project_read_asks_for_the_track_summary_unless_a_page_or_events_were_asked(self):
        self.assertEqual(summary.prepare("vegas_get_project", {}), {"summary": True})
        self.assertEqual(summary.prepare("vegas_get_project", {"offset": 10}), {"offset": 10})
        self.assertEqual(summary.prepare("vegas_get_project", {"offset": 0}), {"offset": 0}, "offset 0 is still a page")
        self.assertEqual(summary.prepare("vegas_get_project", {"detail": True}), {"detail": True})
        # A window or a track filter asks for events: a track summary would drop the filter (it has no events to filter).
        self.assertEqual(summary.prepare("vegas_get_project", {"start": 0.0, "end": 10.0}), {"start": 0.0, "end": 10.0})
        self.assertEqual(summary.prepare("vegas_get_project", {"track_indices": [0]}), {"track_indices": [0]})
        self.assertEqual(summary.prepare("vegas_split_event", {"event_id": "5"}), {"event_id": "5"})


if __name__ == "__main__":
    unittest.main()
