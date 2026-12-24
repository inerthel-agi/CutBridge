import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from cutbridge.bridge import EXPECTED_CONNECTOR, READ_ACTIONS, Bridge, timestamp, utc_now, write_json
from cutbridge.schemas import BATCH_ACTIONS, ToolError

GUARDS = {"project_token": "a" * 32, "expected_revision": "b" * 16}
MUTE = {"action": "edit_event", "event_id": "5", "mute": True}
ACTIONS = sorted({*BATCH_ACTIONS, "batch", "preview_batch", "get_project"})


class DryRunTests(unittest.TestCase):
    """What the server sends for a forecast. The forecast itself: vegas/PreviewTests.cs, and scripts/verify-preview.py inside VEGAS."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.bridge = Bridge(self.folder / "bridge")
        self.online()

    def online(self, version=EXPECTED_CONNECTOR, actions=ACTIONS):
        write_json(self.bridge.home / "heartbeat.json", {"connector": "VEGAS", "version": version, "updated_utc": timestamp(utc_now()), "busy": False,
                                                         "process_id": 1, **({"actions": actions} if actions else {})})

    def sent(self):
        """The requests queued since the last look, removed as the connector would take them."""
        found = []
        for path in sorted((self.bridge.home / "requests").glob("*.json")):
            found.append(json.loads(path.read_text("utf-8")))
            path.unlink()
        return found

    def batch(self, *steps, **more):
        return self.bridge.call("vegas_batch", {"steps": list(steps or (MUTE,)), **GUARDS, **more})

    def media(self, name="clip.mp4", data=b"x"):
        path = self.folder / name
        path.write_bytes(data)
        return str(path)

    def test_a_dry_run_is_sent_as_a_read_and_never_as_the_edit(self):
        self.batch(dry_run=True)
        request, = self.sent()
        self.assertEqual(request["action"], "preview_batch")
        self.assertIn("preview_batch", READ_ACTIONS)
        self.assertEqual({key: request["params"][key] for key in GUARDS}, GUARDS)
        self.assertRegex(request["params"]["preview_id"], "^[0-9a-f]{32}$")
        self.batch(dry_run=False)
        self.assertEqual(self.sent()[0]["action"], "batch")

    def test_forecast_and_edit_carry_the_same_steps(self):
        steps = [MUTE, {"action": "add_subtitles", "cues": [{"start": 0, "end": 1, "text": "x"}]},
                 {"action": "set_audio", "track_index": 1, "duck": {"speech": [{"start": 1, "end": 2}]}}]
        self.batch(*steps, dry_run=True)
        told = self.sent()[0]["params"]
        self.batch(*steps, preview_id=told["preview_id"])
        done = self.sent()[0]["params"]
        self.assertEqual(told["steps"], done["steps"])
        self.assertNotIn("preview_id", done)

    def test_an_edit_after_any_change_is_refused_under_the_old_preview_id(self):
        path = self.media()
        clip = {"action": "add_clips", "clips": [{"path": path, "start": 0, "duration": 1}]}
        with patch("cutbridge.bridge.Bridge.format_problems", return_value=([], [])):
            self.batch(MUTE, clip, dry_run=True)
            preview = self.sent()[0]["params"]["preview_id"]
            changes = {"another step": ((MUTE, {**clip, "clips": [{**clip["clips"][0], "start": 1}]}), {}), "another order": ((clip, MUTE), {}),
                       "another revision": ((MUTE, clip), {"expected_revision": "c" * 16}), "another project": ((MUTE, clip), {"project_token": "d" * 32})}
            for name, (steps, more) in changes.items():
                with self.subTest(name), self.assertRaisesRegex(ToolError, "preview_id does not match.*Nothing was queued"):
                    self.batch(*steps, preview_id=preview, **more)
            self.batch(MUTE, clip, preview_id=preview)
            applied, = self.sent()
            self.assertEqual(applied["params"]["file_guards"], [{"path": path, "bytes": "1", "modified_ns": str(Path(path).stat().st_mtime_ns)}])
            Path(path).write_bytes(b"another file at the same path")
            with self.assertRaisesRegex(ToolError, "preview_id does not match"):
                self.batch(MUTE, clip, preview_id=preview)
        self.assertEqual(self.sent(), [])

    def test_an_exception_given_after_the_forecast_goes_with_the_same_preview_id(self):
        # The forecast shows which protected range the steps reach; only then can the person allow them, once.
        with patch("cutbridge.protection.guard", side_effect=lambda bridge, action, params, status: dict(params)):
            self.batch(MUTE, dry_run=True)
            preview = self.sent()[0]["params"]["preview_id"]
            self.batch(MUTE, preview_id=preview, protection_exception="ex_0123456789ab")
            self.assertEqual(self.sent()[0]["params"]["protection_exception"], "ex_0123456789ab")

    def test_file_replaced_during_the_busy_wait_is_not_queued(self):
        path = Path(self.media())
        clip = {"action": "add_clips", "clips": [{"path": str(path), "start": 0, "duration": 1}]}
        with patch.object(self.bridge, "format_problems", return_value=([], [])), patch.object(self.bridge, "_media_facts", return_value=[]):
            self.batch(clip, dry_run=True)
            preview = self.sent()[0]["params"]["preview_id"]
            status = self.bridge.status()
            def changed(_):
                path.write_bytes(b"new media")
            with patch.object(self.bridge, "status", side_effect=[{**status, "busy": True}, status, status]), patch("cutbridge.bridge.time.sleep", changed):
                with self.assertRaisesRegex(ToolError, "changed while waiting"):
                    self.bridge.call("vegas_batch", {**GUARDS, "steps": [clip], "preview_id": preview}, default_wait=1)
        self.assertEqual(self.sent(), [])

    def test_a_connector_without_forecasts_refuses_and_is_never_sent_the_edit(self):
        for version, actions in (("1.3.1", [action for action in ACTIONS if action != "preview_batch"]), ("1.4.0", None)):
            self.online(version, actions)
            with self.subTest(version=version), self.assertRaisesRegex(ToolError, "Nothing was queued"):
                self.batch(dry_run=True)
            self.assertEqual(self.sent(), [])

    def test_what_is_needed_for_a_forecast_is_asked_before_vegas(self):
        for arguments in ({"dry_run": True, "steps": [MUTE]}, {"dry_run": True, "preview_id": "a" * 32, "steps": [MUTE], **GUARDS}, {"preview_id": "a" * 32, "steps": [MUTE]},
                          {"dry_run": "yes", "steps": [MUTE], **GUARDS}, {"dry_run": True, "steps": [], **GUARDS}):
            with self.subTest(arguments=arguments), self.assertRaises(ToolError):
                self.bridge.call("vegas_batch", arguments)
        self.assertEqual(self.sent(), [])

    def test_a_step_refused_for_the_edit_is_refused_for_the_forecast(self):
        for step in ({"action": "add_clips", "clips": [{"path": str(self.folder / "missing.mp4"), "start": 0, "duration": 1}]}, {"action": "split_event", "event_id": "5"},
                     {"action": "render", "path": "C:/x.mp4"}):
            for more in ({"dry_run": True}, {}):
                with self.subTest(step=step["action"], **more), self.assertRaises(ToolError):
                    self.batch(step, **more)
        self.assertEqual(self.sent(), [])

    def test_notes_of_a_step_name_the_step(self):
        self.assertEqual(self.batch(MUTE, {"action": "add_subtitles", "cues": [{"start": 0, "end": 1, "text": "x"}]}, dry_run=True)["step_notes"], [{"step": 1, "cues": 1}])

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg is required")
    def test_lengths_of_new_files_come_from_ffprobe_and_unreadable_ones_are_left_out(self):
        import subprocess
        good, bad = self.folder / "good.mp4", self.media("bad.mp4", b"no video")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=64x48:r=25:d=2", "-c:v", "mpeg4", str(good)], check=True)
        facts = self.bridge._media_facts([str(good), bad])
        self.assertEqual(facts, [{"path": str(good), "video": {"seconds": 2.0, "width": 64, "height": 48}}])
        stream = {"type": "video", "codec": "h264", "duration": None, "width": 64, "height": 48}
        with patch("cutbridge.media.info", return_value={"duration": None, "streams": [stream]}):
            self.assertEqual(self.bridge._media_facts([str(good)]), [])   # an unknown length is not a length of 0
        with patch("cutbridge.media.info", return_value={"duration": None, "streams": [{**stream, "codec": "png"}]}):
            self.assertEqual(self.bridge._media_facts([str(good)])[0]["video"]["width"], 64)

    def test_a_filtered_read_is_refused_or_widened_on_an_older_connector(self):
        self.online("1.3.1", [action for action in ACTIONS if action != "preview_batch"])
        with self.assertRaisesRegex(ToolError, "event_ids needs VEGAS connector 1.4.0.*Nothing was queued"):
            self.bridge.call("vegas_get_project", {"event_ids": ["5"]})
        self.bridge.call("vegas_get_project", {"summary": True})
        self.assertEqual(self.sent()[0]["params"], {})   # the full reply: more than was asked for, never less
        self.online()
        self.bridge.call("vegas_get_project", {"summary": True})
        self.assertEqual(self.sent()[0]["params"], {"summary": True})


if __name__ == "__main__":
    unittest.main()
