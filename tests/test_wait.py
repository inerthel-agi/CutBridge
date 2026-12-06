"""Inline wait: a VEGAS tool returns its job's terminal reply in the same call. Simulated connector, no VEGAS."""
import json
import os
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from datetime import timedelta
from unittest.mock import patch

from cutbridge.bridge import EXPECTED_CONNECTOR, Bridge, read_json, timestamp, utc_now, write_json
from cutbridge.schemas import TOOL_MAP, ToolError
from cutbridge.server import MCPServer


class WaitTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name) / "bridge"
        self.bridge = Bridge(self.home)
        self.requests = []
        self.online()

    def online(self, age=0):
        write_json(self.home / "heartbeat.json", {"connector": "VEGAS", "version": EXPECTED_CONNECTOR,
                   "updated_utc": timestamp(utc_now() - timedelta(seconds=age)), "busy": False, "process_id": 1})

    def connector(self, reply=None, then=None):
        """A thread that claims the next request like the extension, records it, and writes `reply` (or runs `then`)."""
        def run():
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                files = list((self.home / "requests").glob("*.json"))
                if not files:
                    time.sleep(0.01)
                    continue
                if then:
                    return then()
                claimed = self.home / "processing" / files[0].name
                try:
                    os.rename(files[0], claimed)
                except OSError:  # the poller holds the file open for a moment: claim on the next pass, as the extension does
                    continue
                self.requests.append(read_json(claimed))
                write_json(self.home / "responses" / files[0].name, {"id": files[0].stem, **reply})
                if reply["state"] != "running":
                    claimed.unlink()
                return
        thread = threading.Thread(target=run)
        thread.start()
        self.addCleanup(thread.join)

    def test_a_waited_call_returns_the_terminal_reply_and_its_job_id(self):
        self.connector({"state": "completed", "result": {"revision": "0" * 16}})
        reply = self.bridge.call("vegas_get_project", {}, 5)
        self.assertEqual((reply["state"], reply["result"]), ("completed", {"revision": "0" * 16}))
        self.assertRegex(reply["job_id"], r"^[0-9a-f]{32}$")
        self.assertEqual(self.requests[0]["params"], {}, "the wait is not a request parameter")

    def test_a_failed_job_is_returned_not_retried(self):
        self.connector({"state": "failed", "result": {}, "error": "boom"})
        reply = self.bridge.call("vegas_delete_event", {"event_id": "5"}, 5)
        self.assertEqual((reply["state"], reply["error"]), ("failed", "boom"))
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(list((self.home / "requests").glob("*.json")), [])

    def test_at_the_limit_the_job_is_still_queued_and_named(self):
        started = time.monotonic()
        reply = self.bridge.call("vegas_get_project", {}, 0.3)
        self.assertLess(time.monotonic() - started, 3)
        self.assertEqual(reply["state"], "pending")
        self.assertTrue((self.home / "requests" / f"{reply['job_id']}.json").exists())

    def test_without_wait_the_receipt_is_unchanged(self):
        receipt = self.bridge.call("vegas_get_project", {})
        self.assertEqual((receipt["state"], receipt["action"]), ("pending", "get_project"))
        self.assertIn("next", receipt)

    def test_a_render_held_for_approval_returns_at_once(self):
        self.connector({"state": "running", "result": {"action": "render", "awaiting_approval": True}})
        started = time.monotonic()
        output = Path(self.temp.name) / "out.mp4"
        reply = self.bridge.call("vegas_render", {"path": str(output), "renderer": "r", "template": "t"}, 20)
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(reply["state"], "running")
        self.assertTrue(reply["result"]["awaiting_approval"])
        # The explicit poll keeps waiting on a held render: it returns only at its own limit.
        started = time.monotonic()
        self.assertEqual(self.bridge.call("cutbridge_job_status", {"job_id": reply["job_id"], "wait_seconds": 0.4})["state"], "running")
        self.assertGreaterEqual(time.monotonic() - started, 0.4)

    def test_a_stopped_connector_ends_the_wait(self):
        self.connector(then=lambda: self.online(age=60))  # stale heartbeat and no connector.lock: interrupted
        started = time.monotonic()
        reply = self.bridge.call("vegas_get_project", {}, 20)
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual((reply["state"], reply["connector_state"]), ("pending", "interrupted"))

    def test_job_status_waits_for_a_running_job(self):
        receipt = self.bridge.call("vegas_get_project", {})
        self.connector({"state": "completed", "result": {}})
        self.assertEqual(self.bridge.call("cutbridge_job_status", {"job_id": receipt["job_id"], "wait_seconds": 5})["state"], "completed")

    def test_a_wait_that_cannot_read_the_reply_keeps_the_job_id(self):
        with patch.object(Bridge, "wait", side_effect=ToolError("Cannot read connector response (PermissionError)")):
            reply = self.bridge.call("vegas_get_project", {}, 5)
        self.assertEqual(reply["state"], "pending")
        self.assertIn("job_id", reply)
        self.assertIn("PermissionError", reply["wait_error"])

    def test_only_the_poll_takes_wait_seconds(self):
        self.assertEqual([name for name, entry in TOOL_MAP.items() if "wait_seconds" in entry["inputSchema"]["properties"]],
                         ["cutbridge_job_status"])
        for value in (51, -1, "5", True):
            with self.subTest(value=value), self.assertRaises(ToolError):
                self.bridge.call("cutbridge_job_status", {"job_id": "a" * 32, "wait_seconds": value})
        with self.assertRaises(ToolError):
            self.bridge.call("vegas_get_project", {"wait_seconds": 5})
        self.assertEqual(list((self.home / "requests").glob("*.json")), [])

    def busy_vegas(self):
        write_json(self.home / "heartbeat.json", {"connector": "VEGAS", "version": EXPECTED_CONNECTOR, "updated_utc": timestamp(utc_now()),
                   "busy": True, "action": "vegas_operation", "process_id": 1})

    def test_a_busy_vegas_is_waited_for_before_any_request_exists(self):
        self.busy_vegas()
        queued_while_busy = []

        def free_vegas():
            time.sleep(0.6)
            queued_while_busy.extend((self.home / "requests").glob("*.json"))
            self.online()
        thread = threading.Thread(target=free_vegas)
        thread.start()
        self.addCleanup(thread.join)
        self.connector({"state": "completed", "result": {}})
        reply = self.bridge.call("vegas_get_project", {}, 5)
        self.assertEqual((reply["state"], len(self.requests)), ("completed", 1))
        self.assertEqual(queued_while_busy, [])

    def test_a_vegas_busy_past_the_budget_is_refused_with_nothing_queued(self):
        self.busy_vegas()
        started = time.monotonic()
        with self.assertRaisesRegex(ToolError, "its own render or operation"):
            self.bridge.call("vegas_get_project", {}, 0.5)
        self.assertLess(time.monotonic() - started, 4)
        self.assertEqual(list((self.home / "requests").glob("*.json")), [])
        with self.assertRaisesRegex(ToolError, "its own render or operation"):
            self.bridge.call("vegas_get_project", {})  # no budget (scripts, CLI): refused as before

    def clock(self, at=None, status_cost=0.0, statuses=None):
        """A controlled clock for submit(): sleep advances it, at maps a time to a callback, and status reads cost
        status_cost seconds (statuses replaces them in order). Asserts that nothing sleeps under the submit lock."""
        bridge, events, real_status = self.bridge, dict(at or {}), self.bridge.status
        clock = SimpleNamespace(now=0.0, sleeps=[])

        def sleep(seconds):
            self.assertFalse(bridge._submit_lock.locked(), "no wait under the submit lock")
            clock.sleeps.append(seconds)
            clock.now += seconds
            for when in [when for when in events if when <= clock.now]:
                events.pop(when)()

        def status():
            clock.now += status_cost
            return statuses.pop(0) if statuses else real_status()

        # start/addCleanup rather than enterContext, which needs Python 3.11 (CI also runs 3.10).
        for patcher in (patch("cutbridge.bridge.time", SimpleNamespace(monotonic=lambda: clock.now, sleep=sleep)),
                        patch.object(bridge, "status", side_effect=status)):
            patcher.start()
            self.addCleanup(patcher.stop)
        return clock

    @staticmethod
    def status_of(busy):
        return {"online": True, "busy": busy, "state": "busy" if busy else "ready",
                "connector": {"version": EXPECTED_CONNECTOR, "action": "vegas_operation" if busy else None}}

    def test_a_vegas_freed_after_the_budget_is_not_submitted(self):
        self.busy_vegas()
        clock = self.clock(at={1.0: self.online})
        with self.assertRaisesRegex(ToolError, "its own render or operation.*Nothing was queued"):
            self.bridge.submit("get_project", {}, 0.5)
        self.assertLessEqual(clock.now, 0.5)
        self.assertEqual(list((self.home / "requests").glob("*.json")), [])

    def test_a_vegas_freed_as_the_budget_ends_is_refused(self):
        # Busy at the first read; the read under the locks finds it free, but after the deadline.
        clock = self.clock(status_cost=0.3, statuses=[self.status_of(True), self.status_of(False)])
        with self.assertRaisesRegex(ToolError, "Nothing was queued"):
            self.bridge.submit("get_project", {}, 0.5)
        self.assertGreaterEqual(clock.now, 0.5)
        self.assertEqual(list((self.home / "requests").glob("*.json")), [])

    def test_slow_status_reads_count_against_the_budget(self):
        # Never busy: the reads and the locks alone pass the deadline, so no request is written late.
        self.clock(status_cost=0.6)
        with self.assertRaisesRegex(ToolError, "Nothing was queued"):
            self.bridge.submit("get_project", {}, 0.5)
        self.assertEqual(list((self.home / "requests").glob("*.json")), [])

    def test_without_a_budget_a_ready_vegas_is_submitted_and_a_busy_one_refused_at_once(self):
        clock = self.clock(status_cost=5.0)
        receipt = self.bridge.submit("get_project", {}, 0)
        self.assertEqual(receipt["state"], "pending")
        self.assertTrue((self.home / "requests" / f"{receipt['job_id']}.json").exists())
        (self.home / "requests" / f"{receipt['job_id']}.json").unlink()
        self.busy_vegas()
        with self.assertRaisesRegex(ToolError, "Nothing was queued"):
            self.bridge.submit("get_project", {}, 0)
        self.assertEqual(clock.sleeps, [], "no budget: nothing is waited for")

    def test_a_vegas_freed_within_the_budget_is_submitted_once(self):
        self.busy_vegas()
        clock = self.clock(at={0.4: self.online})
        receipt = self.bridge.submit("get_project", {}, 2)
        self.assertEqual(receipt["state"], "pending")
        self.assertLess(clock.now, 2)
        self.assertEqual(len(list((self.home / "requests").glob("*.json"))), 1)

    def test_offline_stale_busy_heartbeat_fails_immediately_without_waiting(self):
        write_json(self.home / "heartbeat.json", {"connector": "VEGAS", "version": EXPECTED_CONNECTOR,
                   "updated_utc": timestamp(utc_now() - timedelta(minutes=10)), "busy": True,
                   "action": "vegas_operation", "process_id": 1})
        clock = self.clock()
        with patch.object(Bridge, "_connector_holds_lock", return_value=False), \
                self.assertRaisesRegex(ToolError, "disconnected.*Nothing was queued"):
            self.bridge.submit("get_project", {}, 20)
        self.assertEqual(clock.sleeps, [])
        self.assertEqual(list((self.home / "requests").glob("*.json")), [])
        # Even if status() reports online=False alongside busy=True, submit() must not busy-wait.
        stale_busy = {"online": False, "busy": True, "state": "disconnected", "detail": "offline"}
        clock2 = self.clock(statuses=[stale_busy, stale_busy])
        with self.assertRaisesRegex(ToolError, "disconnected.*Nothing was queued"):
            self.bridge.submit("get_project", {}, 20)
        self.assertEqual(clock2.sleeps, [])

    def test_the_server_waits_by_its_setting(self):
        def call(wait_default):
            server = MCPServer(self.bridge, wait_default=wait_default)
            self.addCleanup(server.close)
            server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                "protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}})
            reply = server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                   "params": {"name": "vegas_get_project", "arguments": {}}})
            return json.loads(reply["result"]["content"][0]["text"])

        self.connector({"state": "completed", "result": {}})
        self.assertEqual(call(5)["state"], "completed")
        self.assertEqual(call(0)["state"], "pending")


if __name__ == "__main__":
    unittest.main()
