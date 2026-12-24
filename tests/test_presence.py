import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from cutbridge.bridge import Bridge, read_json
from cutbridge.presence import SessionPresence
from cutbridge.server import MCPServer


class PresenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.bridge = Bridge(self.home)
        self.server = MCPServer(self.bridge)
        self.addCleanup(self.server.close)

    def initialize(self, server=None, name="claude-code"):
        server = server or self.server
        return server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": name, "version": "1"}}})

    def call(self, name, arguments):
        return self.server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                   "params": {"name": name, "arguments": arguments}})

    def test_day_old_session_files_are_pruned_and_recent_ones_kept(self):
        import os
        sessions = self.home / "sessions"
        sessions.mkdir(exist_ok=True)
        old, recent = sessions / ("a" * 32 + ".json"), sessions / ("b" * 32 + ".json")
        old.write_text("{}")
        recent.write_text("{}")
        os.utime(old, (0, 0))
        self.initialize()
        self.assertFalse(old.exists())
        self.assertTrue(recent.exists())

    def test_client_is_recorded_but_model_is_never_inferred(self):
        self.initialize(name="claude-code Opus newest")
        presence = read_json(self.server.presence.path)
        self.assertEqual(presence["state"], "initializing")
        self.assertEqual(presence["client_name"], "claude-code Opus newest")
        self.assertEqual(presence["model"], "")
        self.assertEqual(presence["model_source"], "not_reported")
        self.server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.assertEqual(read_json(self.server.presence.path)["state"], "connected")

    def test_model_switch_and_unknown_model_clear(self):
        self.initialize()
        self.call("cutbridge_report_session", {"model": "Opus test", "client_label": "Claude Code"})
        first = read_json(self.server.presence.path)
        self.assertEqual(first["model"], "Opus test")
        self.assertEqual(first["model_source"], "agent_reported")
        self.call("cutbridge_report_session", {"model": "Sonnet test"})
        self.assertEqual(read_json(self.server.presence.path)["model"], "Sonnet test")
        self.call("cutbridge_report_session", {"model": ""})
        self.assertEqual(read_json(self.server.presence.path)["model_source"], "not_reported")
        self.assertEqual(list((self.home / "requests").iterdir()), [])

    def test_invalid_declaration_does_not_replace_known_model(self):
        self.initialize()
        self.call("cutbridge_report_session", {"model": "known"})
        invalid = self.call("cutbridge_report_session", {"model": "x" * 161})
        self.assertTrue(invalid["result"]["isError"])
        self.assertEqual(read_json(self.server.presence.path)["model"], "known")

    def test_multiple_sessions_do_not_overwrite_each_other(self):
        self.initialize()
        other = MCPServer(self.bridge, model="configured model")
        self.addCleanup(other.close)
        self.initialize(other, name="antigravity")
        self.assertNotEqual(self.server.presence.path, other.presence.path)
        self.assertEqual(read_json(other.presence.path)["model_source"], "configured")
        other_path = other.presence.path
        other.close()
        self.assertEqual(read_json(other_path)["state"], "disconnected")
        self.assertEqual(read_json(self.server.presence.path)["state"], "initializing")

    def test_eof_closes_presence_and_thread(self):
        request = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "codex"}}}
        output = io.BytesIO()
        self.server.serve(io.BytesIO(json.dumps(request).encode() + b"\n"), output)
        self.assertIsNone(self.server.presence)
        files = list((self.home / "sessions").glob("*.json"))
        self.assertEqual(len(files), 1)
        self.assertEqual(read_json(files[0])["state"], "disconnected")

    def test_heartbeat_preserves_activity_time(self):
        self.initialize()
        presence = self.server.presence
        presence.touch("vegas_get_project", ready=True)
        before = read_json(presence.path)
        presence.publish()
        after = read_json(presence.path)
        self.assertEqual(before["last_activity_utc"], after["last_activity_utc"])
        self.assertEqual(after["last_tool"], "vegas_get_project")

    def test_the_heartbeat_keeps_the_review_state_of_the_window_fresh(self):
        from cutbridge import panel
        self.initialize()
        workspace = self.home / "edit" / "direction"
        workspace.mkdir(parents=True)
        self.server.bridge.call("cutbridge_direction", {"action": "init", "workspace": str(workspace)})
        self.server.bridge.call("cutbridge_brief", {"action": "draft", "workspace": str(workspace), "request": {"text": "A 45-second trailer.", "title": "T"}})
        presence, calls = self.server.presence, []
        presence._stop = type("Once", (), {"wait": lambda self, seconds: bool(calls) or calls.append(1), "set": lambda self: None})()     # one beat, at once
        with patch.object(panel, "refresh_due") as due:
            presence._heartbeat()
        due.assert_called_once_with()
        state = self.home / "panel" / "state.json"
        panel.refresh_due()
        old = state.stat().st_mtime - 2 * panel.FRESH_SECONDS
        os.utime(state, (old, old))
        panel.refresh_due()
        self.assertGreater(state.stat().st_mtime, old + panel.FRESH_SECONDS)

    def test_labels_are_bounded_single_line(self):
        presence = SessionPresence(self.home, {"name": "name\nline", "version": "x" * 1000})
        self.addCleanup(presence.close)
        data = read_json(presence.path)
        self.assertEqual(data["client_name"], "name line")
        self.assertEqual(len(data["client_version"]), 160)

    def test_presence_file_conflict_does_not_fail_tool_call(self):
        self.initialize()
        with patch("cutbridge.presence.write_json", side_effect=PermissionError("File is being read")):
            response = self.call("cutbridge_status", {})
        self.assertFalse(response["result"]["isError"])
        self.server.presence.publish()
        self.assertEqual(read_json(self.server.presence.path)["last_tool"], "cutbridge_status")
