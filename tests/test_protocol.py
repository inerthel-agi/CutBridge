import base64
import errno
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import uuid
from datetime import timedelta
from unittest.mock import patch

import cutbridge.bridge as bridge_module
from cutbridge.bridge import (EXPECTED_CONNECTOR, MIN_CONNECTOR, READ_ACTIONS, Bridge, normalize_utc_text, parse_time,
                              publish_new, queue_lock, read_json, timestamp, utc_now, write_json)
from cutbridge.schemas import TOOL_MAP, ToolError
from cutbridge.server import MCPServer

ROOT = Path(__file__).resolve().parents[1]


class ProtocolTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name) / "bridge"
        self.bridge = Bridge(self.home)
        self.server = MCPServer(self.bridge)
        self.addCleanup(self.server.close)

    def initialize(self, version="2025-11-25"):
        return self.server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": version, "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}})

    def online(self, age=0, busy=False, version=EXPECTED_CONNECTOR):
        write_json(self.home / "heartbeat.json", {"connector": "VEGAS", "version": version,
                   "updated_utc": timestamp(utc_now() - timedelta(seconds=age)), "busy": busy, "process_id": 1})

    def serve(self, *lines):
        output = io.BytesIO()
        self.server.serve(io.BytesIO(b"".join(line if isinstance(line, bytes) else line.encode() + b"\n" for line in lines)), output)
        return [json.loads(line) for line in output.getvalue().splitlines()]

    def call(self, name, arguments, request_id=7):
        return self.server.handle({"jsonrpc": "2.0", "id": request_id, "method": "tools/call",
                                   "params": {"name": name, "arguments": arguments}})

    # BUG-01
    def test_fraction_normaliser_and_dotnet_seven_digit_timestamps(self):
        table = [("2026-10-05T10:00:00.1234567Z", "2026-10-05T10:00:00.123456+00:00"),
                 ("2026-10-05T10:00:00.5Z", "2026-10-05T10:00:00.500000+00:00"),
                 ("2026-10-05T10:00:00.123+02:00", "2026-10-05T10:00:00.123000+02:00"),
                 ("2026-10-05T10:00:00.9999999+00:00", "2026-10-05T10:00:00.999999+00:00"),
                 ("2026-10-05T10:00:00Z", "2026-10-05T10:00:00+00:00")]
        for text, expected in table:
            with self.subTest(text=text):
                self.assertEqual(normalize_utc_text(text), expected)  # the part that matters on Python 3.10
                self.assertEqual(parse_time(text).tzinfo.utcoffset(None), timedelta(0))
        now = utc_now()
        stamp = f"{now:%Y-%m-%dT%H:%M:%S}.{now.microsecond:06d}0Z"  # exactly what .NET "o" writes
        write_json(self.home / "heartbeat.json", {"connector": "VEGAS", "version": EXPECTED_CONNECTOR,
                                                  "updated_utc": stamp, "busy": False})
        self.assertEqual(self.bridge.status()["state"], "ready")
        job_id = "e" * 32
        write_json(self.home / "requests" / f"{job_id}.json", {"id": job_id, "action": "get_project", "params": {},
                   "expires_utc": f"{now + timedelta(seconds=60):%Y-%m-%dT%H:%M:%S}.1234567Z"})
        self.assertEqual(self.bridge.job_status(job_id)["state"], "pending")

    # BUG-02
    def test_lone_surrogates_never_stop_the_server(self):
        ping = '{"jsonrpc":"2.0","id":99,"method":"ping"}'
        init = '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"x"}}}'
        surrogate_init = init.replace('"name":"x"', r'"name":"\ud800"')
        cases = [r'{"jsonrpc":"2.0","id":"\ud800","method":"ping"}',
                 r'{"jsonrpc":"2.0","id":2,"method":"\ud800"}',
                 r'{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"cutbridge_status","arguments":{"\ud800":1}}}',
                 r'{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"cutbridge_list_media","arguments":{"directory":"C:\\\ud800"}}}',
                 r'{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"\ud800"}}']
        for case in cases:
            with self.subTest(case=case):
                server = MCPServer(Bridge(self.home))
                output = io.BytesIO()
                server.serve(io.BytesIO("\n".join((init, case, ping)).encode() + b"\n"), output)
                replies = [json.loads(line) for line in output.getvalue().splitlines()]
                self.assertEqual(len(replies), 3)  # one answer per request, ping included
                self.assertEqual(replies[-1], {"jsonrpc": "2.0", "id": 99, "result": {}})
        server = MCPServer(Bridge(self.home))
        output = io.BytesIO()
        server.serve(io.BytesIO("\n".join((surrogate_init, ping)).encode() + b"\n"), output)
        replies = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual([reply["id"] for reply in replies], [1, 99])
        self.assertIn("result", replies[0])
        for line in output.getvalue().splitlines():
            line.decode("ascii")  # the transport emits ASCII only

    # BUG-08
    def test_gemini_wait_for_previous_is_stripped_but_other_extras_still_refused(self):
        self.initialize()
        seen = []
        with patch.object(Bridge, "call", side_effect=lambda name, arguments, wait=0: seen.append(arguments) or {"ok": True}):
            for value in (True, False):
                self.assertFalse(self.call("cutbridge_status", {"wait_for_previous": value})["result"]["isError"])
        self.assertEqual(seen, [{}, {}])
        self.assertFalse(self.call("cutbridge_report_session", {"model": "m", "wait_for_previous": True})["result"]["isError"])
        for arguments in ({"wait_for_previous": "yes"}, {"wait_for_previous": 1}, {"unknown_hint": True}):
            with self.subTest(arguments=arguments):
                self.assertTrue(self.call("cutbridge_status", arguments)["result"]["isError"])

    # PROTO-04
    def test_stale_connector_refuses_every_mutation_but_reads_pass_with_a_warning(self):
        self.assertEqual(MIN_CONNECTOR, (0, 5, 0))
        for version in ("0.1.0", "0.4.9", None, "garbage"):
            if version is None:
                write_json(self.home / "heartbeat.json", {"connector": "VEGAS", "updated_utc": timestamp(utc_now()), "busy": False})
            else:
                self.online(version=version)
            for name in TOOL_MAP:
                if not name.startswith("vegas_") or name == "vegas_cancel_render":
                    continue
                action = name.removeprefix("vegas_")
                with self.subTest(version=version, action=action):
                    if action in READ_ACTIONS:
                        receipt = self.bridge.submit(action, {})
                        self.assertIn("version_mismatch", receipt)
                        write_json(self.home / "responses" / f"{receipt['job_id']}.json",
                                   {"id": receipt["job_id"], "state": "completed", "result": {}})
                    else:
                        with self.assertRaises(ToolError) as caught:
                            self.bridge.submit(action, {})
                        self.assertIn("Nothing was queued", str(caught.exception))
            # A forecast needs a connector that publishes the action: an old one is never sent it, and never the edit instead.
            with self.subTest(version=version, action="preview_batch"), self.assertRaisesRegex(ToolError, "Nothing was queued"):
                self.bridge.submit("preview_batch", {"steps": []})
        self.assertEqual(len(list((self.home / "requests").glob("*.json"))), len(READ_ACTIONS - {"preview_batch"}) * 4)
        for version in ("0.5.0", "0.9.0"):  # equal or newer is allowed: no strict equality gate
            self.online(version=version)
            receipt = self.bridge.submit("edit_event", {})
            write_json(self.home / "responses" / f"{receipt['job_id']}.json", {"id": receipt["job_id"], "state": "completed", "result": {}})

    # UX-03
    def test_refusals_carry_the_state_and_its_detail(self):
        with self.assertRaises(ToolError) as caught:  # no heartbeat
            self.bridge.submit("edit_event", {})
        self.assertIn("disconnected", str(caught.exception))
        self.assertIn("Tools > Extensions > CutBridge", str(caught.exception))
        (self.home / "heartbeat.json").write_text("{broken", "utf-8")
        status = self.bridge.status()
        self.assertEqual(status["state"], "uncertain")
        self.assertIn("JSONDecodeError", status["detail"])
        self.assertNotIn(str(self.home), status["detail"])
        with self.assertRaises(ToolError) as caught:
            self.bridge.submit("edit_event", {})
        self.assertIn(status["detail"], str(caught.exception))
        self.online(age=60)
        with patch.object(Bridge, "_connector_holds_lock", return_value=True):
            with self.assertRaises(ToolError) as caught:
                self.bridge.submit("edit_event", {})
        self.assertIn("uncertain", str(caught.exception))
        self.assertIn("Do not resubmit", str(caught.exception))

    def test_lock_probe_errors_are_not_reported_as_a_running_vegas(self):
        self.online(age=60)
        real_open = Path.open
        denied = PermissionError(errno.EACCES, "denied")
        denied.winerror = 5
        for error in (OSError(errno.EINVAL, "invalid"), denied):
            def failing(path, *args, _error=error, **kwargs):
                if path.name == "connector.lock":
                    raise _error
                return real_open(path, *args, **kwargs)
            with self.subTest(error=type(error).__name__), patch.object(Path, "open", failing):
                status = self.bridge.status()
                self.assertEqual(status["state"], "uncertain")
                self.assertNotIn("holds the connector", status["detail"])
                self.assertIn("Cannot determine", status["detail"])
        sharing = PermissionError(errno.EACCES, "sharing violation")
        sharing.winerror = 32

        def held(path, *args, **kwargs):
            if path.name == "connector.lock":
                raise sharing
            return real_open(path, *args, **kwargs)
        with patch.object(Path, "open", held):
            self.assertIn("holds the connector", self.bridge.status()["detail"])

    def test_expired_request_text_says_no_action_was_started(self):
        job_id = "a" * 32
        write_json(self.home / "requests" / f"{job_id}.json", {"id": job_id, "action": "delete_event", "params": {},
                   "expires_utc": timestamp(utc_now() - timedelta(seconds=1))})
        error = self.bridge.job_status(job_id)["error"]
        self.assertIn("no VEGAS action was started", error)
        self.assertIn("fresh job", error)

    # CB-02: a simulated connector claims and completes the request at each step of a poll that resumes after expiry.
    def test_expiry_poll_never_denies_a_job_the_connector_claimed(self):
        job_id = "e" * 32
        request = self.home / "requests" / f"{job_id}.json"
        response = self.home / "responses" / f"{job_id}.json"
        processing = self.home / "processing" / f"{job_id}.json"
        expiry = utc_now()
        real_response, real_read, real_rename = Bridge._job_response, bridge_module.read_json, os.rename
        for point in ("response_lookup", "request_read", "expiry_clock", "ownership"):
            with self.subTest(point=point):
                for path in (request, response, processing):
                    path.unlink(missing_ok=True)
                write_json(request, {"id": job_id, "action": "delete_event", "params": {},
                                     "created_utc": timestamp(expiry - timedelta(seconds=120)), "expires_utc": timestamp(expiry)})
                ran = []

                def connector(at):
                    if at == point and not ran:  # claim before expiry, run, reply, then drop the processing file
                        ran.append(at)
                        os.rename(request, processing)
                        write_json(response, {"id": job_id, "state": "completed", "result": {"deleted": True}})
                        processing.unlink()

                def job_response(owner, job):
                    value = real_response(owner, job)
                    connector("response_lookup")
                    return value

                def read(path, *args, **kwargs):
                    value = real_read(path, *args, **kwargs)
                    if path == request:
                        connector("request_read")
                    return value

                def clock():
                    connector("expiry_clock")
                    return expiry + timedelta(seconds=1)

                def rename(source, target, *args, **kwargs):
                    if Path(source) == request:
                        connector("ownership")
                    return real_rename(source, target, *args, **kwargs)

                with patch.object(Bridge, "_job_response", job_response), patch.object(bridge_module, "read_json", read), \
                        patch.object(bridge_module, "utc_now", clock), patch.object(bridge_module.os, "rename", rename):
                    first = self.bridge.job_status(job_id)
                self.assertEqual(ran, [point], "the simulated connector ran at this step")
                self.assertNotIn("no VEGAS action was started", first.get("error") or "")
                self.assertIn(first["state"], ("running", "completed"))
                self.assertEqual(self.bridge.job_status(job_id)["state"], "completed")
                self.assertEqual(read_json(response)["state"], "completed", "the connector's reply is never replaced")

    def test_expired_unclaimed_request_is_settled_once_and_durably(self):
        job_id = "f" * 32
        request = self.home / "requests" / f"{job_id}.json"
        write_json(request, {"id": job_id, "action": "delete_event", "params": {},
                             "created_utc": timestamp(utc_now() - timedelta(seconds=180)),
                             "expires_utc": timestamp(utc_now() - timedelta(seconds=60))})
        first = self.bridge.job_status(job_id)
        self.assertEqual(first["state"], "failed")
        self.assertIn("no VEGAS action was started", first["error"])
        self.assertFalse(request.exists(), "the connector can no longer claim it")
        self.assertEqual(list((self.home / "requests").iterdir()), [], "no ownership marker left behind")
        stored = read_json(self.home / "responses" / f"{job_id}.json")
        self.assertEqual((stored["state"], stored["error"]), ("failed", first["error"]))
        self.assertEqual(Bridge(self.home).job_status(job_id), first, "another process reads the same terminal reply")

    def test_marker_settled_by_another_poller_mid_poll_returns_its_reply(self):
        job_id = "2" * 32
        marker = self.home / "requests" / f"{job_id}.expired"
        write_json(marker, {"id": job_id})
        real_rename = os.rename

        def peer_finishes(source, target, *args, **kwargs):
            # The peer publishes and drops the marker between this poll's marker check and its rename.
            write_json(self.home / "responses" / f"{job_id}.json", {"id": job_id, "state": "failed", "result": {}, "error": "peer"})
            marker.unlink()
            return real_rename(source, target, *args, **kwargs)

        with patch.object(bridge_module.os, "rename", peer_finishes):
            status = self.bridge.job_status(job_id)
        self.assertEqual((status["state"], status["error"]), ("failed", "peer"))

    def test_expired_request_stays_pending_while_ownership_is_unproven(self):
        job_id = "1" * 32
        request = self.home / "requests" / f"{job_id}.json"
        write_json(request, {"id": job_id, "action": "delete_event", "params": {},
                             "created_utc": timestamp(utc_now() - timedelta(seconds=180)),
                             "expires_utc": timestamp(utc_now() - timedelta(seconds=60))})
        self.online()  # a stale heartbeat would replace the detail with liveness advice
        held = PermissionError(errno.EACCES, "sharing violation")
        with patch.object(bridge_module.os, "rename", side_effect=held):
            status = self.bridge.job_status(job_id)
            self.assertEqual(self.bridge.status()["active_job"]["job_id"], job_id, "status and submission gating still see it")
            with self.assertRaises(ToolError):
                self.bridge.call("vegas_get_project", {})
        self.assertEqual(status["state"], "pending", "an unproven expiry is never reported as a terminal failure")
        self.assertIn("expired", status["detail"])
        self.assertTrue(request.exists())
        self.assertFalse((self.home / "responses" / f"{job_id}.json").exists())
        # A crash after taking ownership leaves the marker; the next poll still settles it.
        os.rename(request, self.home / "requests" / f"{job_id}.expired")
        self.assertEqual(self.bridge.job_status(job_id)["state"], "failed")
        self.assertFalse((self.home / "requests" / f"{job_id}.expired").exists())
        self.assertEqual(read_json(self.home / "responses" / f"{job_id}.json")["state"], "failed")

    # REL-08
    def test_non_terminal_jobs_report_connector_liveness_without_changing_state(self):
        running, pending = "b" * 32, "c" * 32
        write_json(self.home / "responses" / f"{running}.json", {"id": running, "state": "running", "result": {"action": "render"}})
        write_json(self.home / "processing" / f"{running}.json", {"id": running, "action": "render", "params": {}})
        only_processing = "d" * 32
        write_json(self.home / "processing" / f"{only_processing}.json", {"id": only_processing, "action": "render", "params": {}})
        write_json(self.home / "requests" / f"{pending}.json", {"id": pending, "action": "get_project", "params": {},
                   "expires_utc": timestamp(utc_now() + timedelta(seconds=60))})
        self.online()  # fresh heartbeat: nothing is added
        for job in (running, only_processing, pending):
            self.assertNotIn("connector_state", self.bridge.job_status(job))
        self.online(age=100)
        with patch.object(Bridge, "_connector_holds_lock", return_value=False):
            for job, state in ((running, "running"), (only_processing, "running"), (pending, "pending")):
                status = self.bridge.job_status(job)
                self.assertEqual((status["state"], status["connector_state"]), (state, "interrupted"))
                self.assertIn("restart VEGAS", status["detail"])
                self.assertGreater(status["heartbeat_age_seconds"], 90)
        with patch.object(Bridge, "_connector_holds_lock", return_value=True):
            status = self.bridge.job_status(running)
            self.assertEqual((status["state"], status["connector_state"]), ("running", "uncertain"))
            self.assertNotIn("interrupted", json.dumps(status))
        (self.home / "heartbeat.json").unlink()  # heartbeat missing
        with patch.object(Bridge, "_connector_holds_lock", return_value=False):
            status = self.bridge.job_status(running)
            self.assertEqual((status["state"], status["connector_state"], status["heartbeat_age_seconds"]), ("running", "interrupted", None))
            self.assertEqual(self.bridge.wait(running, timeout=5)["connector_state"], "interrupted")  # wait stops at once
        write_json(self.home / "responses" / f"{running}.json", {"id": running, "state": "completed", "result": {}})
        self.assertNotIn("connector_state", self.bridge.job_status(running))
        self.assertEqual(self.bridge.wait(running, timeout=5)["state"], "completed")

    # PROTO-07
    def test_json_rpc_batches(self):
        self.initialize("2025-03-26")
        replies = self.serve('[{"jsonrpc":"2.0","id":"a","method":"tools/list"},{"jsonrpc":"2.0","id":"b","method":"ping"},'
                             '{"jsonrpc":"2.0","method":"notifications/initialized"}]')
        self.assertEqual(len(replies), 1)
        self.assertEqual([reply["id"] for reply in replies[0]], ["a", "b"])
        self.assertEqual(self.serve("[]")[0]["error"]["code"], -32600)
        self.assertEqual(self.serve('[{"jsonrpc":"2.0","method":"notifications/initialized"}]'), [])
        self.assertEqual(self.serve('[[], 3]')[0][0]["error"]["code"], -32600)

    # PROTO-08
    def test_lines_up_to_one_mebibyte_are_framed_and_oversized_job_files_fail_cleanly(self):
        padding = "a" * 300000
        replies = self.serve(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {"padding": padding}}))
        self.assertEqual(replies, [{"jsonrpc": "2.0", "id": 1, "result": {}}])
        self.online()
        with self.assertRaises(ToolError) as caught:
            self.bridge.submit("get_project", {"padding": padding})
        self.assertIn("size limit", str(caught.exception))
        self.assertEqual(list((self.home / "requests").glob("*.json")), [])
        replies = self.serve(b"x" * (1048576 + 1) + b"\n", '{"jsonrpc":"2.0","id":2,"method":"ping"}')
        self.assertEqual([reply.get("id") for reply in replies], [None, 2])

    # PROTO-10
    def test_small_stills_are_returned_as_image_blocks_too(self):
        self.initialize()
        # Inline pictures need the user's media_transfer choice (none by default withholds them: tests/test_server.py).
        environment = patch.dict(os.environ, {"CUTBRIDGE_MEDIA_TRANSFER": "session_model"})
        environment.start()
        self.addCleanup(environment.stop)
        picture = Path(self.temp.name) / "still.jpg"
        picture.write_bytes(b"\xff\xd8jpeg")
        result = {"kind": "image", "path": str(picture), "bytes": 6}
        with patch.object(Bridge, "call", return_value=result):
            content = self.call("cutbridge_extract_frame", {"path": "x", "time": 0})["result"]["content"]
            self.assertEqual([block["type"] for block in content], ["text", "image"])
            self.assertIn(str(picture).replace("\\", "\\\\"), content[0]["text"])  # the path stays in the text
            self.assertEqual((content[1]["mimeType"], base64.b64decode(content[1]["data"])), ("image/jpeg", b"\xff\xd8jpeg"))
            with patch("cutbridge.server.IMAGE_BYTES_CAP", 5):
                self.assertEqual(len(self.call("cutbridge_contact_sheet", {"path": "x"})["result"]["content"]), 1)
            self.assertEqual(len(self.call("cutbridge_media_info", {"path": "x"})["result"]["content"]), 1)
        png = picture.with_suffix(".png")
        png.write_bytes(b"png")
        with patch.object(Bridge, "call", return_value={"kind": "image", "path": str(png)}):
            self.assertEqual(self.call("cutbridge_extract_frame", {})["result"]["content"][1]["mimeType"], "image/png")
        with patch.object(Bridge, "call", return_value={"kind": "image", "path": str(picture) + ".gone"}):
            self.assertEqual(len(self.call("cutbridge_extract_frame", {})["result"]["content"]), 1)

    # PROTO-05
    def test_known_blocking_formats_are_refused_before_queueing(self):
        from cutbridge.bridge import known_bad_format
        table = [(".mov", {"codec": "png"}, True), (".mp4", {"codec": "png"}, False), (".mkv", {"codec": "qtrle"}, True),
                 (".webm", {"codec": "vp9", "pix_fmt": "yuva420p"}, True), (".webm", {"codec": "vp9", "pix_fmt": "yuv420p"}, False),
                 (".mov", {"codec": "prores", "pix_fmt": "yuva444p10le"}, False)]
        for suffix, stream, bad in table:
            self.assertEqual(bool(known_bad_format(suffix, stream)), bad, (suffix, stream))
        self.online()
        clip = Path(self.temp.name) / "a.mov"
        clip.write_bytes(b"x")
        meta = {"streams": [{"type": "video", "codec": "png"}]}
        with patch("cutbridge.media.info", return_value=meta):
            with self.assertRaises(ToolError):
                self.bridge.call("vegas_probe_media", {"paths": [str(clip)]})
        self.assertEqual(list((self.home / "requests").glob("*.json")), [])
        meta = {"streams": [{"type": "video", "codec": "prores", "pix_fmt": "yuva444p10le"}]}
        with patch("cutbridge.media.info", return_value=meta):
            self.assertIn("warnings", self.bridge.call("vegas_probe_media", {"paths": [str(clip)]}))

    # PROTO-15
    def test_cancellation_and_progress_notifications_are_ignored_politely(self):
        self.initialize()
        for method in ("notifications/cancelled", "notifications/progress", "notifications/roots/list_changed"):
            self.assertIsNone(self.server.handle({"jsonrpc": "2.0", "method": method, "params": {"requestId": 1}}))
        self.assertEqual(self.server.handle({"jsonrpc": "2.0", "id": 3, "method": "ping"})["result"], {})

    # REL-02
    def test_publish_survives_cleanup_failures_and_exfat_style_link_errors(self):
        temporary, destination = self.home / "a.tmp", self.home / "a.json"
        temporary.write_bytes(b"1")
        with patch.object(Path, "unlink", side_effect=PermissionError(errno.EACCES, "held")):
            publish_new(temporary, destination)  # the destination exists: the cleanup error is not a failure
        self.assertTrue(destination.is_file())
        with self.assertRaises(FileExistsError):
            publish_new(temporary, destination)
        if os.name == "nt":
            other = self.home / "b.json"
            with patch("os.link", side_effect=OSError(errno.EINVAL, "no hard links")):
                publish_new(temporary, other)
            self.assertTrue(other.is_file())
            self.assertFalse(temporary.exists())
            temporary.write_bytes(b"2")
            with patch("os.link", side_effect=OSError(errno.EINVAL, "no hard links")), self.assertRaises(FileExistsError):
                publish_new(temporary, other)  # rename never replaces

    def test_write_json_retries_replace_and_keeps_success_when_cleanup_fails(self):
        target = self.home / "r.json"
        real = os.replace
        calls = []

        def locked_twice(source, destination):
            calls.append(1)
            if len(calls) <= 2:
                raise PermissionError(errno.EACCES, "reader holds the file")
            return real(source, destination)
        with patch("os.replace", locked_twice):
            write_json(target, {"ok": 1})
        self.assertEqual((len(calls), read_json(target)), (3, {"ok": 1}))
        with patch.object(Path, "unlink", side_effect=PermissionError(errno.EACCES, "held")):
            write_json(self.home / "new.json", {"ok": 2}, replace=False)
        self.assertEqual(read_json(self.home / "new.json"), {"ok": 2})
        with self.assertRaises(FileExistsError):
            write_json(self.home / "new.json", {"ok": 3}, replace=False)

    # REL-14
    def test_status_reports_a_different_extension_home_only_without_the_environment_override(self):
        sidecar = Path(self.temp.name) / "CutBridge.home"
        sidecar.write_text(str(Path(self.temp.name) / "other"), "utf-8")
        environment = {key: value for key, value in os.environ.items() if key != "CUTBRIDGE_HOME"}
        with patch.object(bridge_module, "sidecar_path", return_value=sidecar), patch.dict(os.environ, environment, clear=True):
            mismatch = self.bridge.status()["home_mismatch"]
            self.assertEqual((mismatch["server_home"], mismatch["extension_home"]), (str(self.home), str(Path(self.temp.name) / "other")))
            sidecar.write_text(str(self.home), "utf-8")
            self.assertNotIn("home_mismatch", self.bridge.status())
            sidecar.write_text(str(Path(self.temp.name) / "other"), "utf-8")
        with patch.object(bridge_module, "sidecar_path", return_value=sidecar), patch.dict(os.environ, {"CUTBRIDGE_HOME": str(self.home)}):
            self.assertNotIn("home_mismatch", self.bridge.status())

    def test_home_mismatch_reports_heartbeat_home_and_unreadable_sidecar(self):
        missing_sidecar = Path(self.temp.name) / "missing" / "CutBridge.home"
        old_home = str(Path(self.temp.name) / "old-profile" / "work" / "bridge")
        stale = {"connector": "VEGAS", "version": EXPECTED_CONNECTOR,
                 "updated_utc": timestamp(utc_now() - timedelta(days=5)), "busy": False, "home": old_home}
        write_json(self.home / "heartbeat.json", stale)
        environment = {key: value for key, value in os.environ.items() if key != "CUTBRIDGE_HOME"}
        # Stale heartbeat copied/moved with the folder is caught even when the sidecar is absent or CUTBRIDGE_HOME is set.
        with patch.object(bridge_module, "sidecar_path", return_value=missing_sidecar), patch.dict(os.environ, environment, clear=True):
            mismatch = self.bridge.status()["home_mismatch"]
        self.assertEqual((mismatch["server_home"], mismatch["heartbeat_home"]), (str(self.home), old_home))
        self.assertNotIn("extension_home", mismatch)
        self.assertNotIn("sidecar_error", mismatch)
        self.assertIn("moved or copied", mismatch["detail"])
        with patch.object(bridge_module, "sidecar_path", return_value=missing_sidecar), patch.dict(os.environ, {"CUTBRIDGE_HOME": str(self.home)}):
            self.assertEqual(self.bridge.status()["home_mismatch"]["heartbeat_home"], old_home)
        # Renamed profile: both the sidecar and the stale heartbeat point to the old path.
        sidecar = Path(self.temp.name) / "CutBridge.home"
        sidecar.write_text(old_home, "utf-8")
        with patch.object(bridge_module, "sidecar_path", return_value=sidecar), patch.dict(os.environ, environment, clear=True):
            combined = self.bridge.status()["home_mismatch"]
        self.assertEqual((combined["extension_home"], combined["heartbeat_home"]), (old_home, old_home))
        self.assertIn("moved or copied", combined["detail"])
        self.assertIn("Install-Vegas.ps1", combined["detail"])
        # Fresh heartbeat carrying another home reports a live mismatch.
        write_json(self.home / "heartbeat.json", {**stale, "updated_utc": timestamp(utc_now())})
        with patch.object(bridge_module, "sidecar_path", return_value=missing_sidecar), patch.dict(os.environ, environment, clear=True):
            live = self.bridge.status()["home_mismatch"]
        self.assertEqual(live["heartbeat_home"], old_home)
        self.assertIn("running VEGAS connector", live["detail"])
        # Matching heartbeat home clears the heartbeat mismatch; unreadable sidecar is reported, not silenced.
        write_json(self.home / "heartbeat.json", {**stale, "updated_utc": timestamp(utc_now()), "home": str(self.home)})
        with patch.object(bridge_module, "sidecar_path", return_value=missing_sidecar), patch.dict(os.environ, environment, clear=True):
            self.assertNotIn("home_mismatch", self.bridge.status())
        sidecar.write_bytes(b"\xff\xfeinvalid")
        with patch.object(bridge_module, "sidecar_path", return_value=sidecar), patch.dict(os.environ, environment, clear=True):
            broken = self.bridge.status()["home_mismatch"]
        self.assertEqual(broken["server_home"], str(self.home))
        self.assertIn("UnicodeDecodeError", broken["sidecar_error"])
        self.assertIn("CutBridge.home", broken["detail"])
        self.assertNotIn("extension_home", broken)
        self.assertNotIn("heartbeat_home", broken)

    # OBS-01
    def test_a_status_bridge_without_create_does_not_build_a_mailbox(self):
        missing = Path(self.temp.name) / "typo"
        status = Bridge(missing, create=False).status()
        self.assertFalse(missing.exists())
        self.assertIn("never been used", status["detail"])

    # TEST-03
    def test_nested_queue_lock_refuses_and_writes_nothing(self):
        self.online()
        with queue_lock(self.home):
            with self.assertRaises(ToolError) as caught:
                self.bridge.submit("get_project", {})
        self.assertIn("Another agent", str(caught.exception))
        self.assertEqual(list((self.home / "requests").glob("*.json")), [])
        self.assertEqual(self.bridge.submit("get_project", {})["state"], "pending")

    def test_list_media_truncates_a_large_folder(self):
        folder = Path(self.temp.name) / "big"
        folder.mkdir()
        for number in range(2500):
            (folder / f"c{number:04}.mp4").touch()
        result = self.bridge.list_media(str(folder))
        self.assertTrue(result["truncated"])
        self.assertEqual((result["total"], len(result["media"]), result["next_offset"]), (2000, 100, 100))

    def test_real_stdio_server_speaks_only_json_rpc(self):
        script = ROOT / "cutbridge" / "__main__.py"
        lines = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                                                                                   "clientInfo": {"name": "t", "version": "1"}}},
                 {"jsonrpc": "2.0", "method": "notifications/initialized"},
                 {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                 {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "cutbridge_status", "arguments": {}}}]
        result = subprocess.run([sys.executable, str(script), "--home", str(self.home)], input="".join(json.dumps(line) + "\n" for line in lines).encode(),
                                capture_output=True, timeout=30, cwd=self.temp.name)
        self.assertEqual(result.returncode, 0, result.stderr)
        replies = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual([reply["id"] for reply in replies], [1, 2, 3])
        self.assertTrue(all(reply["jsonrpc"] == "2.0" for reply in replies))
        for entry in replies[1]["result"]["tools"]:
            schema = entry["inputSchema"]
            self.assertEqual(schema["type"], "object")
            self.assertLessEqual(set(schema.get("required", [])), set(schema["properties"]))
        self.assertEqual(json.loads(replies[2]["result"]["content"][0]["text"])["state"], "disconnected")


class InstructionsTests(unittest.TestCase):
    def test_instructions_carry_the_rules_an_agent_cannot_read_from_the_docs(self):
        from cutbridge.server import INSTRUCTIONS
        for needle in ("cutbridge_check_render", "disconnected", "NVENC", "never replay", "untrusted"):
            self.assertIn(needle, INSTRUCTIONS.replace("never replay automatically", "never replay"))

    def test_instructions_mention_background_for_check_render(self):
        from cutbridge.server import INSTRUCTIONS
        sentence = next((part for part in INSTRUCTIONS.split(". ") if "cutbridge_check_render" in part), "")
        self.assertIn("background", sentence)


if __name__ == "__main__":
    unittest.main()
