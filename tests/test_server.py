import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from datetime import timedelta
from unittest.mock import patch

from cutbridge import media
from cutbridge.bridge import EXPECTED_CONNECTOR, SERVER_ROOT, Bridge, default_home, read_json, strict_json, timestamp, utc_now, write_json
from cutbridge.schemas import TOOL_MAP, ToolError, validate_tool
from cutbridge.server import MCPServer, image_block

os.environ.pop("CUTBRIDGE_CACHE_DIR", None)   # a developer's own cache must not receive test files


REV = "0123456789abcdef"


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name) / "bridge"
        self.bridge = Bridge(self.home)
        self.server = MCPServer(self.bridge)
        self.addCleanup(self.server.close)

    def initialize(self):
        return self.server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                   "params": {"protocolVersion": "2025-11-25",
                                              "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}})

    def online(self, age=0, busy=False, version=EXPECTED_CONNECTOR):
        write_json(self.home / "heartbeat.json", {"connector": "VEGAS", "version": version,
                   "updated_utc": timestamp(utc_now() - timedelta(seconds=age)), "busy": busy,
                   "process_id": 123})

    def test_default_home_is_project_local_without_localappdata(self):
        import cutbridge.bridge as module
        expected = Path(module.__file__).resolve().parent.parent / "work" / "bridge"
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(default_home(), expected)
        with patch.dict(os.environ, {"LOCALAPPDATA": str(Path(self.temp.name) / "virtualized")}, clear=True):
            self.assertEqual(default_home(), expected)

    def test_home_precedence_and_absolute_environment_override(self):
        override = Path(self.temp.name) / "caf\u00e9 override"
        explicit = Path(self.temp.name) / "explicit"
        with patch.dict(os.environ, {"CUTBRIDGE_HOME": str(override)}, clear=True):
            self.assertEqual(default_home(), override)
            self.assertEqual(Bridge().home, override)
            self.assertEqual(Bridge(explicit).home, explicit)
        self.assertTrue((override / "requests").is_dir())
        self.assertTrue((explicit / "requests").is_dir())
        with patch.dict(os.environ, {"CUTBRIDGE_HOME": "relative"}, clear=True):
            with self.assertRaises(ToolError):
                default_home()

    def test_the_media_cache_leaves_the_cutbridge_folder_and_follows_the_settings_in_order(self):
        base = Path(self.temp.name)
        chosen, root = base / "chosen", base / "output"
        root.mkdir()
        with patch.dict(os.environ):
            for key in ("CUTBRIDGE_CACHE_DIR", "CUTBRIDGE_OUTPUT_ROOT"):
                os.environ.pop(key, None)
            default = Bridge(SERVER_ROOT / "work" / "bridge", create=False)   # the default mailbox, whatever CUTBRIDGE_HOME says
            self.assertEqual(default.media_cache(), Path.home() / "CutBridge" / "cache")
            self.assertNotIn("appdata", str(default.media_cache()).lower())   # packaged clients redirect it, VEGAS does not
            self.assertEqual(self.bridge.media_cache(), self.home.parent / "media-cache")   # a mailbox kept elsewhere: as before
            os.environ["CUTBRIDGE_OUTPUT_ROOT"] = str(root)
            self.assertEqual(default.media_cache(), root / "cutbridge-media-cache")
            os.environ["CUTBRIDGE_CACHE_DIR"] = str(chosen)   # outside the output root: the user's explicit choice
            self.assertEqual(default.media_cache(), chosen)
            self.assertEqual(self.bridge.status()["cache_dir"], str(chosen))
            self.assertFalse(chosen.exists(), "asking where the cache is creates nothing")
            build = lambda staged: {"kind": "info"}
            self.assertFalse(media._cached(default.media_cache(), "a" * 24, build)["cached"])
            self.assertTrue(media._cached(default.media_cache(), "a" * 24, build)["cached"])
            for wrong, message in ((str(SERVER_ROOT / "work" / "cache"), "inside the CutBridge folder"), (str(base / "no" / "cache"), "does not exist"),
                                   ("relative", "absolute")):
                os.environ["CUTBRIDGE_CACHE_DIR"] = wrong
                with self.subTest(wrong=wrong), self.assertRaisesRegex(ToolError, message):
                    self.bridge.media_cache()
                status = self.bridge.status()   # a wrong setting never hides the connector's state
                self.assertRegex(status["cache_error"], message)
                self.assertEqual(status["state"], "disconnected")

    def test_cache_files_are_refused_as_timeline_media(self):
        cache = self.bridge.media_cache()
        cache.mkdir()
        snapshot = cache / "snapshot-0123456789ab-00.png"
        snapshot.write_bytes(b"png")
        self.online()
        with patch.dict(os.environ):
            for key in ("CUTBRIDGE_CACHE_DIR", "CUTBRIDGE_OUTPUT_ROOT"):
                os.environ.pop(key, None)
            for name, arguments in (("vegas_add_clips", {"clips": [{"path": str(snapshot), "start": 0, "duration": 1}]}),
                                    ("vegas_replace_media", {"items": [{"event_id": "1", "path": str(snapshot)}]})):
                with self.subTest(name=name), self.assertRaisesRegex(ToolError, "Copy it next to the project"):
                    self.bridge.call(name, arguments)
            self.assertEqual(list((self.home / "requests").iterdir()), [])
            copy = Path(self.temp.name) / "freeze.png"
            copy.write_bytes(b"png")
            self.assertEqual(self.bridge.call("vegas_add_clips", {"clips": [{"path": str(copy), "start": 0, "duration": 1}]})["state"], "pending")

    def test_failed_calls_do_not_create_missing_project_folders(self):
        project = Path(self.temp.name) / "edit"
        project.mkdir()
        clip = project / "clip.mp4"
        clip.write_bytes(b"mp4")
        cache = self.bridge.media_cache()
        cache.mkdir(parents=True, exist_ok=True)
        with patch.dict(os.environ):
            os.environ.pop("CUTBRIDGE_OUTPUT_ROOT", None)
            with self.assertRaises(ToolError):   # VEGAS is disconnected
                self.bridge.call("vegas_render", {"path": str(project / "exports" / "out.mp4"), "renderer": "R", "template": "T"})
            self.assertFalse((project / "exports").exists())
            with self.assertRaisesRegex(ToolError, "media cache"):
                self.bridge.call("cutbridge_fx_bake", {"output_dir": str(cache / "fx"),
                                                       "bakes": [{"source": str(clip), "start": 0, "frames": 2, "chain": [{"effect": "impact_bloom"}]}]})
            self.assertFalse((cache / "fx").exists())
            with self.assertRaises(ToolError):   # invalid download URL
                self.bridge.call("cutbridge_download_asset", {"url": "ftp://example.com/a.mp4", "destination": str(project / "sources" / "a.mp4")})
            self.assertFalse((project / "sources").exists())
            self.online()
            receipt = self.bridge.call("vegas_save_project", {"path": str(project / "exports" / "edit.veg")})
            self.assertEqual(receipt["state"], "pending")
            self.assertTrue((project / "exports").is_dir())

    def test_initialize_and_tool_schemas(self):
        result = self.initialize()["result"]
        self.assertEqual(result["protocolVersion"], "2025-11-25")
        response = self.server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tools = response["result"]["tools"]
        self.assertEqual(len(tools), len(TOOL_MAP))
        for entry in tools:
            self.assertIs(entry["inputSchema"]["additionalProperties"], False)
        self.assertIn("vegas_probe_media", {tool["name"] for tool in tools})

    def test_direction_documents_record_the_declared_model_and_queue_nothing(self):
        self.initialize()
        folder = Path(self.temp.name) / "direction"
        folder.mkdir()

        def call(name, arguments):
            return self.server.handle({"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": name, "arguments": arguments}})["result"]

        with patch.dict(os.environ):
            os.environ.pop("CUTBRIDGE_OUTPUT_ROOT", None)
            call("cutbridge_direction", {"action": "init", "workspace": str(folder)})
            self.assertEqual(read_json(folder / "journal" / "000001.json")["author"], {"agent": "test"})   # no model declared: none recorded
            call("cutbridge_report_session", {"model": "test-model"})
            reply = call("cutbridge_direction", {"action": "put", "workspace": str(folder),
                                                 "document": {"cutbridge_doc": {"type": "brief", "version": 1}, "mode": "guided"}})
        self.assertFalse(reply["isError"])
        self.assertEqual([block["type"] for block in reply["content"]], ["text"])
        stored = json.loads(reply["content"][0]["text"])
        self.assertEqual(read_json(folder / "documents" / f"{stored['id']}.json")["author"],
                         {"agent": "test", "model": "test-model", "model_source": "agent_reported"})
        self.assertEqual(list((self.home / "requests").iterdir()), [])

    def tool(self, name, arguments, request_id=9):
        return self.server.handle({"jsonrpc": "2.0", "id": request_id, "method": "tools/call", "params": {"name": name, "arguments": arguments}})["result"]

    def test_media_transfer_decides_whether_the_image_tools_return_pictures_inline(self):
        self.initialize()
        still = Path(self.temp.name) / "still.jpg"
        still.write_bytes(b"\xff\xd8jpeg")
        expected = {None: False, "": False, "none": False, "session_model": True, "external_allowed": True, "everything": False}
        with patch.object(Bridge, "call", return_value={"kind": "image", "path": str(still)}):
            for setting, inline in expected.items():
                for name in ("cutbridge_extract_frame", "cutbridge_contact_sheet", "cutbridge_fx_preview"):
                    with self.subTest(setting=setting, tool=name), patch.dict(os.environ):
                        os.environ.pop("CUTBRIDGE_MEDIA_TRANSFER", None)
                        if setting is not None:
                            os.environ["CUTBRIDGE_MEDIA_TRANSFER"] = setting
                        content = self.tool(name, {})["content"]
                        self.assertEqual([block["type"] for block in content], ["text", "image"] if inline else ["text"])
                        value = json.loads(content[0]["text"])
                        self.assertEqual(value["path"], str(still))   # the file is always there
                        self.assertEqual("inline_image" in value, not inline)
        with patch.dict(os.environ, {"CUTBRIDGE_MEDIA_TRANSFER": "everything"}):
            status = self.bridge.status()
        self.assertEqual(status["media_transfer"], "none")
        self.assertIn("none applies", status["media_transfer_note"])
        with patch.dict(os.environ, {"CUTBRIDGE_MEDIA_TRANSFER": "session_model"}):
            self.assertEqual(self.bridge.status()["media_transfer"], "session_model")

    def test_media_transfer_flag_is_set_at_start_only(self):
        environment = {key: value for key, value in os.environ.items() if key != "CUTBRIDGE_MEDIA_TRANSFER"}
        root = Path(__file__).resolve().parent.parent
        for flag, expected in ((None, "none"), ("session_model", "session_model")):
            command = [sys.executable, "-m", "cutbridge", "--home", str(self.home), "--status", *(["--media-transfer", flag] if flag else [])]
            result = subprocess.run(command, cwd=root, env=environment, capture_output=True, text=True, timeout=60)
            self.assertEqual(json.loads(result.stdout)["media_transfer"], expected, result.stderr)
        refused = subprocess.run([sys.executable, "-m", "cutbridge", "--status", "--media-transfer", "all"], cwd=root, env=environment,
                                 capture_output=True, text=True, timeout=60)
        self.assertEqual(refused.returncode, 2)
        self.assertIn("invalid choice", refused.stderr)
        self.assertNotIn("media_transfer", json.dumps(TOOL_MAP["cutbridge_status"]["inputSchema"]))   # no tool argument sets it

    def test_a_documented_journey_through_mcp_queues_no_job_and_returns_no_picture(self):
        """The method's steps (docs/art-direction.md) with a model declared, VEGAS offline and the default setting."""
        folder = Path(self.temp.name) / "edit" / "direction"
        folder.mkdir(parents=True)
        clip = folder.parent / "clip.mp4"
        clip.write_bytes(b"synthetic")
        stat = clip.stat()
        source = {"path": str(clip), "bytes": stat.st_size, "modified_ns": str(stat.st_mtime_ns)}
        fake_info = {"kind": "info", "duration": 20.0, "streams": [{"type": "video", "fps": 30.0, "nominal_fps": 30.0, "variable_rate": False}]}
        self.initialize()
        self.server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})

        def direction(**arguments):
            reply = self.tool("cutbridge_direction", {"workspace": str(folder), **arguments})
            self.assertFalse(reply["isError"], reply["content"][0]["text"])
            self.assertEqual([block["type"] for block in reply["content"]], ["text"])
            return json.loads(reply["content"][0]["text"])

        def doc(doc_type, **fields):
            return {"cutbridge_doc": {"type": doc_type, "version": 1}, **fields}

        with patch.dict(os.environ), patch("cutbridge.media.info", return_value=fake_info):
            for key in ("CUTBRIDGE_OUTPUT_ROOT", "CUTBRIDGE_MEDIA_TRANSFER", "CUTBRIDGE_MEMORY"):
                os.environ.pop(key, None)
            os.environ["CUTBRIDGE_MEMORY"] = str(Path(self.temp.name) / "memory")
            self.tool("cutbridge_report_session", {"model": "test-model"})
            status = json.loads(self.tool("cutbridge_status", {})["content"][0]["text"])
            self.assertEqual((status["state"], status["media_transfer"]), ("disconnected", "none"))
            direction(action="init")
            brief = direction(action="put", document=doc("brief", mode="collaborative", request="A tense one-minute edit.",
                                                         budget={"directions": 3, "sketches": 2, "iterations": 2, "unsolicited": False}))
            material = direction(action="put", document=doc("material", items=[
                {"kind": "moment", "by": "model", "source": source, "frame": 120, "time": 4.0, "text": "The turn."},
                {"kind": "source_limit", "by": "user", "text": "Compressed recording."}]))
            intention = direction(action="put", document=doc("intention", stance="Quiet, then fast.", declared_choices=[{"text": "Off-beat cuts in the chase."}],
                                                             sequences=[{"range": {"start": 0, "end": 900}, "purpose": "Set up."},
                                                                        {"range": {"start": 900, "end": 1800}, "purpose": "Chase."}]))
            direction(action="seal", id=intention["id"], timeline={"rate": "30/1", "length": 1800})
            proposal = direction(action="put", document=doc("proposal", scope="sequence", kind="enrichment", starting_point="The music's break.",
                                                            targets=[intention["assigned"]["sequences"][1]], status="imagined"))
            direction(action="put", document=doc("evaluation", level="sequence", evaluator={"blind": True}, compared=[proposal["id"]],
                                                 findings=[{"register": "coherence", "status": "signal", "range": {"domain": "timeline", "start": 900, "end": 960},
                                                            "evidence": {"kind": "frame", "ref": "frame 930"}, "text": "Worth a look.",
                                                            "sequence": intention["assigned"]["sequences"][1]}],
                                                 appraisals=[{"text": "The chase starts late.", "by": "evaluator", "uncertainty": "One viewing."}]))
            direction(action="journal", entry={"kind": "decision", "text": "Keep the long take.", "refs": [proposal["id"]]})
            moments = direction(action="export", ids=material["assigned"]["items"][:1])["moments"]
            case = json.loads(self.tool("cutbridge_memory", {"action": "add", "case": doc("case", user_words="Plus court.", scope="sequence")})["content"][0]["text"])
            report = direction(action="verify")
        self.assertEqual((report["ok"], report["entries"]), (True, 8))   # init, five puts, the seal, the decision
        self.assertEqual(moments[0], {"v": 1, "id": material["assigned"]["items"][0], "source": source, "frame": 120})
        stored = read_json(folder / "documents" / f"{brief['id']}.json")
        self.assertEqual((stored["media_transfer"], stored["author"]),
                         ("none", {"agent": "test", "model": "test-model", "model_source": "agent_reported"}))
        self.assertEqual(read_json(Path(self.temp.name) / "memory" / f"{case['id']}.json")["author"]["model"], "test-model")
        self.assertEqual(list((self.home / "requests").iterdir()), [])

    def test_protocol_negotiation(self):
        request = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params":
                   {"protocolVersion": "unknown", "capabilities": {}, "clientInfo": {}}}
        self.assertEqual(self.server.handle(request)["result"]["protocolVersion"], "2025-11-25")

    def test_notifications_produce_no_response_and_no_actions(self):
        self.assertIsNone(self.server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}))
        self.assertIsNone(self.server.handle({"jsonrpc": "2.0", "method": "tools/call", "params": {"name": "vegas_delete_event"}}))
        self.assertEqual(list((self.home / "requests").iterdir()), [])

    def test_before_initialize_and_unknown_methods(self):
        self.assertEqual(self.server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["error"]["code"], -32002)
        self.initialize()
        self.assertEqual(self.server.handle({"jsonrpc": "2.0", "id": 1, "method": "unknown"})["error"]["code"], -32601)

    def test_invalid_tool_input_is_tool_error(self):
        self.initialize()
        reply = self.server.handle({"jsonrpc": "2.0", "id": "a", "method": "tools/call",
                                   "params": {"name": "cutbridge_status", "arguments": {"extra": 1}}})
        self.assertTrue(reply["result"]["isError"])

    def test_unknown_tool_is_protocol_error(self):
        self.initialize()
        reply = self.server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                   "params": {"name": "unknown", "arguments": {}}})
        self.assertEqual(reply["error"]["code"], -32602)

    def test_transport_malformed_json_unicode_and_recovery(self):
        lines = [b"{broken\n", json.dumps({"jsonrpc": "2.0", "id": "\u00e9", "method": "ping"}, ensure_ascii=False).encode() + b"\n",
                 b'{"jsonrpc":"2.0","id":3,"method":"ping","params":NaN}\n']
        output = io.BytesIO()
        self.server.serve(io.BytesIO(b"".join(lines)), output)
        responses = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual(responses[0]["error"]["code"], -32700)
        self.assertEqual(responses[1]["id"], "\u00e9")
        self.assertEqual(responses[2]["error"]["code"], -32700)

    def test_oversized_message_does_not_corrupt_next_frame(self):
        output = io.BytesIO()
        self.server.serve(io.BytesIO(b"x" * (1048576 + 1) + b'\n{"jsonrpc":"2.0","id":2,"method":"ping"}\n'), output)
        responses = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual(responses[0]["error"]["code"], -32700)
        self.assertEqual(responses[1]["result"], {})

    def test_malformed_requests(self):
        for request in ([], {}, {"jsonrpc": "2.0", "id": True, "method": "ping"},
                        {"jsonrpc": "2.0", "id": 1, "method": "ping", "extra": 3}):
            self.assertEqual(self.server.handle(request)["error"]["code"], -32600)

    def test_offline_stale_and_busy_do_not_queue(self):
        for heartbeat in (None, (11, False), (0, True)):
            if heartbeat:
                self.online(*heartbeat)
            with self.assertRaises(ToolError):
                self.bridge.call("vegas_get_project", {})
            self.assertEqual(list((self.home / "requests").glob("*.json")), [])

    def test_enqueue_and_poll_unicode(self):
        self.online()
        receipt = self.bridge.call("vegas_get_project", {})
        job_id = receipt["job_id"]
        self.assertRegex(job_id, r"^[0-9a-f]{32}$")
        request = read_json(self.home / "requests" / f"{job_id}.json")
        self.assertEqual(request["action"], "get_project")
        self.assertEqual(self.bridge.job_status(job_id)["state"], "pending")
        write_json(self.home / "responses" / f"{job_id}.json", {"id": job_id, "state": "completed", "result": {"name": "caf\u00e9"}})
        self.assertEqual(self.bridge.job_status(job_id)["result"]["name"], "caf\u00e9")
        self.assertEqual(list((self.home / "requests").glob("*.tmp")), [])

    def test_job_moving_during_lookup_is_never_unknown(self):
        # The connector claims (requests -> processing) and finishes (response, then delete) between our reads.
        import cutbridge.bridge as module
        self.online()
        job_id = self.bridge.call("vegas_get_project", {})["job_id"]
        request, processing = self.home / "requests" / f"{job_id}.json", self.home / "processing" / f"{job_id}.json"
        original = module.read_json

        def connector_acts_first(path, *args, **kwargs):
            if Path(path) == request and request.exists():
                os.replace(request, processing)
            elif Path(path) == processing and processing.exists():
                write_json(self.home / "responses" / f"{job_id}.json", {"id": job_id, "state": "completed", "result": {}})
                processing.unlink()
            return original(path, *args, **kwargs)

        with patch.object(module, "read_json", connector_acts_first):
            self.assertEqual(self.bridge.job_status(job_id)["state"], "completed")

    def test_response_briefly_locked_by_replace_is_read(self):
        job_id = "d" * 32
        path = self.home / "responses" / f"{job_id}.json"
        write_json(path, {"id": job_id, "state": "completed", "result": {}})
        real_open, calls = Path.open, []

        def denied_twice(self_path, *args, **kwargs):
            if self_path == path and len(calls) < 2:
                calls.append(1)
                raise PermissionError(13, "Permission denied")
            return real_open(self_path, *args, **kwargs)

        with patch.object(Path, "open", denied_twice):
            self.assertEqual(self.bridge.job_status(job_id)["state"], "completed")
        self.assertEqual(len(calls), 2)

    def test_effect_and_transition_validation(self):
        accepted = [("vegas_list_effects", {}), ("vegas_list_effects", {"kind": "transition", "name": "Flash"}),
                    ("vegas_add_effect", {"track_index": 4, "plugin": "Color Corrector", "expected_revision": REV}),
                    ("vegas_add_effect", {"event_id": "123", "plugin": "Gaussian Blur", "parameters": [
                        {"name": "HorizontalRange", "keyframes": [{"time": 0, "number": 0}, {"time": 0.2, "number": 0.05}]}]}),
                    ("vegas_set_transition", {"event_id": "1", "side": "in", "plugin": "Flash", "duration": 0.2}),
                    ("vegas_remove_effect", {"track_index": 4, "index": 0, "plugin": "Soft Contrast", "expected_revision": REV}),
                    ("vegas_remove_effect", {"event_id": "9", "index": 2, "plugin": "Vignette"})]
        refused = [("vegas_add_effect", {"plugin": "X"}),
                   ("vegas_add_effect", {"track_index": 4, "plugin": "X"}),
                   ("vegas_add_effect", {"event_id": "1", "plugin": "X", "parameters": [{"name": "a", "number": 1, "boolean": True}]}),
                   ("vegas_add_effect", {"event_id": "1", "plugin": "X", "parameters": [{"name": "a"}]}),
                   ("vegas_add_effect", {"event_id": "1", "plugin": "X", "parameters": [
                       {"name": "a", "keyframes": [{"time": 1, "number": 0}, {"time": 0.5, "number": 1}]}]}),
                   ("vegas_add_effect", {"track_index": 1, "event_index": 2, "event_id": "1", "plugin": "X", "preset": ""}),
                   ("vegas_set_transition", {"side": "in", "plugin": "F", "duration": 1}),
                   ("vegas_remove_effect", {"index": 0, "plugin": "Vignette"}),
                   ("vegas_remove_effect", {"event_id": "9", "index": 0}),
                   ("vegas_set_transition", {"event_id": "1", "side": "middle", "plugin": "F", "duration": 1})]
        for name, arguments in accepted:
            validate_tool(name, arguments)
        for name, arguments in refused:
            with self.assertRaises(ToolError, msg=f"{name} {arguments}"):
                validate_tool(name, arguments)

    def test_large_connector_response_exceeds_input_budget(self):
        job_id = "c" * 32
        content = "\u00e9" * 200000
        write_json(self.home / "responses" / f"{job_id}.json", {"id": job_id, "state": "completed", "result": {"timeline": content}})
        self.assertEqual(self.bridge.job_status(job_id)["result"]["timeline"], content)

    def test_windows_reparse_points_detected_without_path_is_junction(self):
        from cutbridge.bridge import is_reparse
        import stat
        metadata = type("Metadata", (), {"st_mode": stat.S_IFDIR, "st_file_attributes": 0x400})()
        self.assertTrue(is_reparse("unused", metadata))

    def test_single_active_job_across_bridge_instances(self):
        self.online()
        receipt = self.bridge.call("vegas_get_project", {})
        with self.assertRaises(ToolError):
            Bridge(self.home).call("vegas_list_renderers", {})
        job_id = receipt["job_id"]
        write_json(self.home / "responses" / f"{job_id}.json", {"id": job_id, "state": "completed", "result": {}})
        self.assertEqual(Bridge(self.home).call("vegas_list_renderers", {})["state"], "pending")

    def test_expired_pending_is_not_replayed(self):
        job_id = "a" * 32
        request = {"id": job_id, "action": "delete_event", "params": {},
                   "expires_utc": timestamp(utc_now() - timedelta(seconds=1))}
        path = self.home / "requests" / f"{job_id}.json"
        write_json(path, request)
        self.assertEqual(self.bridge.job_status(job_id)["state"], "failed")
        # CB-02: the expired request left the connector's queue, so it can never be claimed and run later.
        self.assertFalse(path.exists())
        self.assertEqual(read_json(self.home / "responses" / f"{job_id}.json")["state"], "failed")

    def test_running_response_remains_authoritative_with_stale_heartbeat(self):
        self.online(age=100)
        job_id = "b" * 32
        write_json(self.home / "responses" / f"{job_id}.json", {"id": job_id, "state": "running", "result": {}})
        self.assertFalse(self.bridge.status()["online"])
        self.assertEqual(self.bridge.job_status(job_id)["state"], "running")

    def test_validation_numbers_and_closed_arguments(self):
        cases = [("vegas_set_project", {"fps": float("nan")}), ("vegas_set_project", {"width": True}),
                 ("vegas_set_project", {}), ("vegas_set_project", {"fps": -1}),
                 ("vegas_delete_event", {"track_index": 0, "event_index": 0, "delete_all": True}),
                 ("vegas_edit_event", {"track_index": 0, "event_index": 0}),
                 ("vegas_edit_event", {"track_index": 0, "event_index": 0, "duration": 1, "fade_in": 2})]
        for name, arguments in cases:
            with self.subTest(name=name, arguments=arguments), self.assertRaises(ToolError):
                validate_tool(name, arguments)

    def test_event_targeting_by_id_or_legacy_indices(self):
        validate_tool("vegas_delete_event", {"event_id": "42"})
        validate_tool("vegas_delete_event", {"track_index": 0, "event_index": 3, "expected_revision": REV})
        validate_tool("vegas_edit_event", {"event_id": "42", "track_index": 1, "event_index": 0, "mute": True,
                                           "project_token": "a" * 32, "expected_revision": "0123456789abcdef"})
        validate_tool("vegas_split_event", {"event_id": "9007199254740993", "position": 2.5})
        for name, arguments in [("vegas_delete_event", {}), ("vegas_delete_event", {"track_index": 0}),
                                ("vegas_delete_event", {"event_id": 42}), ("vegas_delete_event", {"event_id": "-1"}),
                                ("vegas_edit_event", {"event_id": "42"}), ("vegas_split_event", {"event_id": "42"}),
                                ("vegas_edit_event", {"event_id": "42", "mute": True, "expected_revision": "xyz"}),
                                ("vegas_undo_last", {}), ("vegas_get_project", {"start": 5, "end": 5}),
                                ("vegas_get_project", {"limit": 501}), ("vegas_get_project", {"track_indices": []})]:
            with self.subTest(name=name, arguments=arguments), self.assertRaises(ToolError):
                validate_tool(name, arguments)
        validate_tool("vegas_get_project", {"offset": 500, "limit": 500, "track_indices": [0, 2], "start": 10, "end": 20})
        validate_tool("vegas_undo_last", {"job_id": "c" * 32})

    def test_set_audio_validation(self):
        validate_tool("vegas_set_audio", {"track_index": 2, "volume_db": -6, "expected_revision": REV})
        validate_tool("vegas_set_audio", {"track_index": 2, "envelope": [{"time": 0, "volume_db": -12}, {"time": 1.5, "volume_db": 0}],
                                          "replace_envelope": True, "project_token": "a" * 32, "expected_revision": REV})
        for arguments in [{"track_index": 2, "volume_db": -6}, {"track_index": 2}, {"volume_db": 0}, {"track_index": 2, "volume_db": 13}, {"track_index": 2, "volume_db": -61},
                          {"track_index": 2, "envelope": []}, {"track_index": 2, "envelope": [{"time": 1, "volume_db": 0}, {"time": 1, "volume_db": 0}]},
                          {"track_index": 2, "envelope": [{"time": 2, "volume_db": 0}, {"time": 1, "volume_db": 0}]},
                          {"track_index": 2, "envelope": [{"time": 1}]}, {"track_index": 2, "volume_db": 0, "gain": 3}]:
            with self.subTest(arguments=arguments), self.assertRaises(ToolError):
                validate_tool("vegas_set_audio", arguments)

    def test_set_event_speed_validation(self):
        validate_tool("vegas_set_event_speed", {"event_id": "42", "rate": 0.5})
        validate_tool("vegas_set_event_speed", {"track_index": 1, "event_index": 0, "rate": 4, "project_token": "a" * 32, "expected_revision": REV})
        for arguments in [{"event_id": "42"}, {"rate": 0.5}, {"event_id": "42", "rate": 0.09}, {"event_id": "42", "rate": 4.1},
                          {"event_id": "42", "rate": 0}, {"track_index": 0, "rate": 1}]:
            with self.subTest(arguments=arguments), self.assertRaises(ToolError):
                validate_tool("vegas_set_event_speed", arguments)

    def test_expected_connector_matches_the_connector_source(self):
        import re
        from cutbridge.bridge import EXPECTED_CONNECTOR
        source = (Path(__file__).resolve().parents[1] / "vegas" / "Protocol.cs").read_text("utf-8")
        self.assertEqual(re.search(r'Version = "([0-9.]+)"', source).group(1), EXPECTED_CONNECTOR)

    def test_status_flags_version_mismatch_and_stale_server_code(self):
        import cutbridge.bridge as module
        self.online(version="0.1.0")
        status = self.bridge.status()
        self.assertIn("version_mismatch", status)
        self.assertIs(status["server"]["restart_needed"], False)
        write_json(self.home / "heartbeat.json", {"connector": "VEGAS", "version": module.EXPECTED_CONNECTOR,
                   "updated_utc": timestamp(utc_now()), "busy": False})
        self.assertNotIn("version_mismatch", self.bridge.status())
        with patch.object(module, "STARTUP_DIGEST", "0" * 16):
            server = self.bridge.status()["server"]
        self.assertTrue(server["restart_needed"])
        self.assertIn("Restart", server["detail"])

    def test_status_reports_a_render_waiting_for_the_users_approval(self):
        import cutbridge.bridge as module
        card = {"file_name": "clip.mp4", "resolution": "4K UHD", "encoder": "gpu"}
        write_json(self.home / "heartbeat.json", {"connector": "VEGAS", "version": module.EXPECTED_CONNECTOR, "updated_utc": timestamp(utc_now()),
                   "busy": True, "state": "awaiting_approval", "action": "render", "export_mode": "approval",
                   "encoder_preference": "cpu", "approval": card})
        self.running("render")
        status = self.bridge.status()
        self.assertEqual(status["state"], "awaiting_approval")
        self.assertEqual(status["approval"], card)
        self.assertIn("Export or Refuse", status["detail"])
        self.assertEqual((status["export_mode"], status["encoder_preference"]), ("approval", "cpu"))
        write_json(self.home / "heartbeat.json", {"connector": "VEGAS", "version": module.EXPECTED_CONNECTOR, "updated_utc": timestamp(utc_now()),
                   "busy": True, "state": "rendering", "action": "render", "export_mode": "auto", "encoder_preference": "gpu"})
        status = self.bridge.status()
        self.assertEqual((status["state"], status["export_mode"]), ("rendering", "auto"))
        self.assertNotIn("approval", status)

    def test_snapshot_paths_are_new_files_in_the_media_cache(self):
        self.online()
        receipt = self.bridge.call("vegas_snapshot", {"times": [0.5, 2]})
        shots = read_json(self.home / "requests" / f"{receipt['job_id']}.json")["params"]["shots"]
        self.assertEqual([shot["time"] for shot in shots], [0.5, 2])
        cache = self.bridge.media_cache()
        for shot in shots:
            path = Path(shot["path"])
            self.assertEqual(path.parent, cache)
            self.assertEqual(path.suffix, ".png")
            self.assertFalse(path.exists())
        self.assertNotEqual(shots[0]["path"], shots[1]["path"])

    def test_the_cache_is_pruned_before_vegas_adds_pictures(self):
        self.online()
        cache = self.bridge.media_cache()
        cache.mkdir()
        old = cache / "snapshot-0123456789ab-00.png"
        for name, arguments in (("vegas_snapshot", {"times": [1]}), ("vegas_preview_effect", {"event_id": "7", "plugin": "Glow", "times": [1]})):
            old.write_bytes(b"x")
            os.utime(old, (1000, 1000))
            with self.subTest(name=name):
                self.assertEqual(self.bridge.call(name, arguments)["state"], "pending")
                self.assertFalse(old.exists())
            for request in (self.home / "requests").glob("*.json"):
                request.unlink()

    def test_an_action_the_connector_does_not_publish_is_refused_before_queueing(self):
        write_json(self.home / "heartbeat.json", {"connector": "VEGAS", "version": EXPECTED_CONNECTOR, "updated_utc": timestamp(utc_now()),
                                                  "busy": False, "process_id": 123, "actions": ["get_project", "snapshot"]})
        with self.assertRaisesRegex(ToolError, "does not have preflight"):
            self.bridge.call("vegas_preflight", {})
        self.assertEqual(list((self.home / "requests").glob("*.json")), [])
        self.assertEqual(self.bridge.call("vegas_snapshot", {"times": [1]})["state"], "pending")

    REVISION = "0123456789abcdef"
    PUBLISHED = ["get_project", "batch", "ripple", "add_clips", "edit_event", "split_event", "delete_event", "set_audio", "set_event_speed",
                 "set_event_motion", "set_event_velocity", "set_track_motion", "add_effect", "set_effect", "remove_effect", "set_transition",
                 "set_markers", "set_captions", "add_generated", "add_subtitles", "add_adjustment_track", "replace_media", "probe_media",
                 "snapshot", "preflight"]

    def published(self):
        """A connector 1.3.0 heartbeat that publishes its actions, as the gate of submit needs."""
        write_json(self.home / "heartbeat.json", {"connector": "VEGAS", "version": EXPECTED_CONNECTOR, "updated_utc": timestamp(utc_now()),
                                                  "busy": False, "process_id": 123, "actions": self.PUBLISHED})

    def test_batch_and_ripple_are_refused_before_queueing_for_a_connector_that_lacks_them(self):
        old = {"connector": "VEGAS", "version": "1.2.0", "updated_utc": timestamp(utc_now()), "busy": False, "process_id": 123,
               "actions": ["get_project", "split_event", "edit_event"]}
        write_json(self.home / "heartbeat.json", old)
        steps = [{"action": "split_event", "event_id": "7", "position": 3}]
        with self.assertRaisesRegex(ToolError, "does not have batch"):
            self.bridge.call("vegas_batch", {"steps": steps, "expected_revision": self.REVISION})
        with self.assertRaisesRegex(ToolError, "does not have ripple"):
            self.bridge.call("vegas_ripple", {"start": 5, "delta": 1, "expected_revision": self.REVISION})
        self.assertEqual(list((self.home / "requests").glob("*.json")), [])

    def test_a_batch_step_the_connector_does_not_publish_is_refused_before_queueing(self):
        write_json(self.home / "heartbeat.json", {"connector": "VEGAS", "version": EXPECTED_CONNECTOR, "updated_utc": timestamp(utc_now()),
                                                  "busy": False, "process_id": 123, "actions": ["batch", "split_event", "edit_event"]})
        steps = [{"action": "split_event", "event_id": "7", "position": 3}, {"action": "ripple", "start": 5, "delta": 1}]
        with self.assertRaisesRegex(ToolError, "cannot run ripple in a batch"):
            self.bridge.call("vegas_batch", {"steps": steps, "expected_revision": self.REVISION})
        self.assertEqual(list((self.home / "requests").glob("*.json")), [])

    def test_batch_wire_format_keeps_the_references_and_the_guard(self):
        self.published()
        steps = [{"action": "split_event", "event_id": "7", "position": 3}, {"action": "edit_event", "event_id": "$0.0", "fade_in": 0.5}]
        receipt = self.bridge.call("vegas_batch", {"steps": steps, "expected_revision": self.REVISION})
        request = read_json(self.home / "requests" / f"{receipt['job_id']}.json")
        self.assertEqual(request["action"], "batch")
        self.assertEqual(request["params"]["expected_revision"], self.REVISION)
        self.assertEqual([step["action"] for step in request["params"]["steps"]], ["split_event", "edit_event"])
        self.assertEqual(request["params"]["steps"][1]["params"]["event_id"], "$0.0")
        self.assertNotIn("action", request["params"]["steps"][0]["params"])

    def test_batch_refuses_what_its_steps_cannot_be(self):
        self.published()
        cases = [
            ([{"action": "set_project", "width": 1280}], "must be one of"),
            ([{"action": "edit_event", "event_id": "7", "event_index": 2, "mute": True}], "earlier steps move event indices"),
            ([{"action": "edit_event", "event_id": "$0.0", "mute": True}], r"must be \$step\.n"),
            ([{"action": "edit_event", "event_id": "7", "fade_in": 5, "duration": 2}], "must not exceed"),
        ]
        for steps, text in cases:
            with self.subTest(steps=steps):
                with self.assertRaisesRegex(ToolError, text):
                    self.bridge.call("vegas_batch", {"steps": steps, "expected_revision": self.REVISION})
        self.assertEqual(list((self.home / "requests").glob("*.json")), [])

    def test_a_batch_clip_in_the_media_cache_is_refused_as_a_single_add_clips_is(self):
        self.published()
        cache = self.bridge.media_cache()
        cache.mkdir(parents=True, exist_ok=True)
        clip = cache / "frame.mp4"
        clip.write_bytes(b"x")
        clips = [{"path": str(clip), "start": 0, "duration": 1}]
        with self.assertRaisesRegex(ToolError, "temporary file of the media cache"):
            self.bridge.call("vegas_add_clips", {"clips": clips})
        with self.assertRaisesRegex(ToolError, "temporary file of the media cache"):
            self.bridge.call("vegas_batch", {"steps": [{"action": "add_clips", "clips": clips}], "expected_revision": self.REVISION})
        self.assertEqual(list((self.home / "requests").glob("*.json")), [])

    def test_duck_is_expanded_to_an_envelope_before_the_connector_sees_it(self):
        self.online()
        duck = {"speech": [{"start": 1, "end": 2, "text": "hi"}], "depth_db": -12}
        receipt = self.bridge.call("vegas_set_audio", {"track_index": 1, "duck": duck, "expected_revision": self.REVISION})
        request = read_json(self.home / "requests" / f"{receipt['job_id']}.json")
        self.assertNotIn("duck", request["params"])
        self.assertEqual(request["params"]["envelope"][0], {"time": 0, "volume_db": 0})
        self.assertEqual(request["params"]["envelope"][-1]["time"], 3.0)
        self.assertNotIn("trim_to_project", request["params"])   # a connector before 1.3.0 refuses a field it does not know
        (self.home / "requests" / f"{receipt['job_id']}.json").unlink()
        self.published()
        receipt = self.bridge.call("vegas_set_audio", {"track_index": 1, "duck": duck, "expected_revision": self.REVISION})
        self.assertIs(read_json(self.home / "requests" / f"{receipt['job_id']}.json")["params"]["trim_to_project"], True)

    def test_duck_and_envelope_are_exclusive(self):
        with self.assertRaisesRegex(ToolError, "not both"):
            validate_tool("vegas_set_audio", {"track_index": 1, "duck": {"speech": [{"start": 1, "end": 2}]},
                                              "envelope": [{"time": 0, "volume_db": 0}], "expected_revision": self.REVISION})

    def test_ripple_takes_delta_or_close_gap_and_is_queued_as_a_ripple(self):
        self.published()
        with self.assertRaisesRegex(ToolError, "not both"):
            validate_tool("vegas_ripple", {"start": 5, "delta": 1, "close_gap": True, "expected_revision": self.REVISION})
        with self.assertRaisesRegex(ToolError, "not both"):
            validate_tool("vegas_ripple", {"start": 5, "expected_revision": self.REVISION})
        receipt = self.bridge.call("vegas_ripple", {"start": 5, "close_gap": True, "track_indices": [0, 1], "expected_revision": self.REVISION})
        request = read_json(self.home / "requests" / f"{receipt['job_id']}.json")
        self.assertEqual(request["action"], "ripple")
        self.assertEqual(request["params"]["track_indices"], [0, 1])

    def test_preview_effect_paths_cover_the_reference_and_each_preset(self):
        self.online()
        receipt = self.bridge.call("vegas_preview_effect", {"event_id": "7", "plugin": "Glow", "presets": ["A", "B"], "times": [1, 2]})
        params = read_json(self.home / "requests" / f"{receipt['job_id']}.json")["params"]
        self.assertEqual(len(params["paths"]), 6)  # two times for the reference, then for A and for B
        self.assertEqual(len(set(params["paths"])), 6)
        for path in map(Path, params["paths"]):
            self.assertEqual(path.parent, self.bridge.media_cache())
            self.assertRegex(path.name, r"^preview-[0-9a-f]{12}-\d{2}\.png$")

    def test_preview_effect_without_presets_previews_the_defaults_once(self):
        self.online()
        receipt = self.bridge.call("vegas_preview_effect", {"event_id": "7", "plugin": "Glow", "times": [1]})
        self.assertEqual(len(read_json(self.home / "requests" / f"{receipt['job_id']}.json")["params"]["paths"]), 2)

    def test_status_warns_when_vegas_closes_media_on_focus_loss(self):
        import cutbridge.bridge as module
        beat = {"connector": "VEGAS", "version": module.EXPECTED_CONNECTOR, "updated_utc": timestamp(utc_now()), "busy": False, "state": "ready"}
        write_json(self.home / "heartbeat.json", {**beat, "close_media_on_focus_loss": True})
        status = self.bridge.status()
        self.assertIs(status["close_media_on_focus_loss"], True)
        self.assertIn("Keep media open", status["media_warning"])
        write_json(self.home / "heartbeat.json", {**beat, "close_media_on_focus_loss": False})
        self.assertNotIn("media_warning", self.bridge.status())

    def test_stale_heartbeat_does_not_copy_live_connector_fields(self):
        stale = {"connector": "VEGAS", "version": "0.1.0",
                 "updated_utc": timestamp(utc_now() - timedelta(days=16)),
                 "busy": True, "state": "ready", "project_token": "a" * 32, "render_percent": 42,
                 "interrupted_jobs": ["b" * 32], "export_mode": "auto", "encoder_preference": "cpu",
                 "interpolation": 4, "close_media_on_focus_loss": True,
                 "approval": {"file_name": "clip.mp4"}}
        live_keys = ("project_token", "render_percent", "interrupted_jobs", "export_mode",
                     "encoder_preference", "interpolation", "close_media_on_focus_loss",
                     "media_warning", "version_mismatch", "approval")
        write_json(self.home / "heartbeat.json", stale)
        with patch.object(Bridge, "_connector_holds_lock", return_value=False):
            status = self.bridge.status()
        self.assertEqual((status["online"], status["busy"], status["state"]), (False, False, "disconnected"))
        self.assertIsNone(status["connector"])
        self.assertGreater(status["heartbeat_age_seconds"], 1_000_000)
        for key in live_keys:
            self.assertNotIn(key, status)
        with patch.object(Bridge, "_connector_holds_lock", return_value=True):
            uncertain = self.bridge.status()
        self.assertEqual((uncertain["online"], uncertain["busy"], uncertain["state"]), (False, False, "uncertain"))
        self.assertIsNone(uncertain["connector"])
        for key in live_keys:
            self.assertNotIn(key, uncertain)
        write_json(self.home / "heartbeat.json", {**stale, "state": "rendering"})
        with patch.object(Bridge, "_connector_holds_lock", return_value=True):
            rendering = self.bridge.status()
        self.assertEqual((rendering["online"], rendering["busy"], rendering["state"]), (False, False, "rendering"))
        self.assertIsNone(rendering["connector"])
        self.assertIn("not evidence of failure", rendering["detail"])
        for key in live_keys:
            self.assertNotIn(key, rendering)

    def test_interpolation_choice_ignores_stale_heartbeat(self):
        write_json(self.home / "heartbeat.json", {"connector": "VEGAS", "version": EXPECTED_CONNECTOR,
                   "updated_utc": timestamp(utc_now() - timedelta(minutes=10)), "busy": False, "interpolation": 4})
        self.assertIsNone(self.bridge.interpolation_choice())
        with patch.object(Bridge, "status", return_value={"online": False, "interpolation": 4}):
            self.assertIsNone(self.bridge.interpolation_choice())
        source = Path(self.temp.name) / "clip.mp4"
        source.write_bytes(b"x")
        output = Path(self.temp.name) / "out.mp4"
        with self.assertRaisesRegex(ToolError, "cannot be read"):
            self.bridge.call("cutbridge_interpolate", {"path": str(source), "output": str(output)})
        self.assertFalse(output.exists())

    def test_cancel_render_only_for_a_running_render(self):
        import cutbridge.bridge as module
        write_json(self.home / "heartbeat.json", {"connector": "VEGAS", "version": module.EXPECTED_CONNECTOR,
                   "updated_utc": timestamp(utc_now()), "busy": True})
        render, edit = self.running("render"), self.running("edit_event")
        reply = self.bridge.call("vegas_cancel_render", {"job_id": render})
        self.assertEqual(reply["state"], "cancel_requested")
        self.assertTrue((self.home / "cancel" / render).is_file())
        with self.assertRaises(ToolError):
            self.bridge.call("vegas_cancel_render", {"job_id": edit})
        write_json(self.home / "responses" / f"{render}.json", {"id": render, "state": "completed", "result": {}})
        with self.assertRaises(ToolError):
            self.bridge.call("vegas_cancel_render", {"job_id": render})
        old = self.running("render")
        self.online(version="0.1.0")  # an old connector cannot honour the signal
        with self.assertRaises(ToolError):
            self.bridge.call("vegas_cancel_render", {"job_id": old})
        self.assertFalse((self.home / "cancel" / old).exists())

    def test_unexpected_exception_answers_and_keeps_serving(self):
        self.initialize()
        with patch.object(Bridge, "call", side_effect=KeyError("kind")):
            reply = self.server.handle({"jsonrpc": "2.0", "id": 5, "method": "tools/call",
                                        "params": {"name": "cutbridge_status", "arguments": {}}})
        self.assertEqual(reply["error"]["code"], -32603)
        self.assertEqual(self.server.handle({"jsonrpc": "2.0", "id": 6, "method": "ping"})["result"], {})

    def test_blank_clip_name_is_refused_before_queueing(self):
        media = Path(self.temp.name) / "clip.wav"
        media.write_bytes(b"x")
        clip = {"path": str(media), "start": 0, "duration": 1}
        validate_tool("vegas_add_clips", {"clips": [{**clip, "name": "Kill 1"}]})
        for name in ("", "   "):
            with self.subTest(name=name), self.assertRaises(ToolError):
                validate_tool("vegas_add_clips", {"clips": [{**clip, "name": name}]})

    def test_get_project_without_paging_stays_compatible(self):
        self.online()
        receipt = self.bridge.call("vegas_get_project", {})
        self.assertEqual(read_json(self.home / "requests" / f"{receipt['job_id']}.json")["params"], {})

    def running(self, action):
        job_id = uuid.uuid4().hex
        write_json(self.home / "processing" / f"{job_id}.json", {"id": job_id, "action": action, "params": {}})
        write_json(self.home / "responses" / f"{job_id}.json", {"id": job_id, "state": "running", "result": {"action": action}})
        return job_id

    def test_execution_states(self):
        self.assertEqual(self.bridge.status()["state"], "disconnected")
        self.online()
        self.assertEqual(self.bridge.status()["state"], "ready")
        self.online(busy=True)
        self.assertEqual(self.bridge.status()["state"], "busy")
        write_json(self.home / "heartbeat.json", {"connector": "VEGAS", "version": EXPECTED_CONNECTOR, "updated_utc": timestamp(utc_now()),
                   "busy": True, "state": "rendering", "action": "vegas_ui", "job_id": None, "render_percent": 37, "process_id": 123})
        status = self.bridge.status()
        self.assertEqual((status["state"], status["render_percent"]), ("rendering", 37))
        self.assertIn("busy with its own render or operation; queued requests wait.", status["detail"])
        with self.assertRaises(ToolError) as refused:
            self.bridge.call("vegas_get_project", {})
        self.assertIn("its own render or operation", str(refused.exception))
        self.assertIn("Nothing was queued", str(refused.exception))
        job = self.running("render")
        self.online(age=60)
        with patch.object(Bridge, "_connector_holds_lock", return_value=True):
            status = self.bridge.status()
            self.assertEqual((status["state"], status["active_job"]["action"]), ("rendering", "render"))
            self.assertIn("not evidence of failure", status["detail"])
            self.assertEqual(self.bridge.job_status(job)["state"], "running")
        with patch.object(Bridge, "_connector_holds_lock", return_value=False):
            self.assertEqual(self.bridge.status()["state"], "interrupted")
        write_json(self.home / "responses" / f"{job}.json", {"id": job, "state": "completed", "result": {}})
        (self.home / "processing" / f"{job}.json").unlink()
        with patch.object(Bridge, "_connector_holds_lock", return_value=True):
            self.assertEqual(self.bridge.status()["state"], "uncertain")
        with patch.object(Bridge, "_connector_holds_lock", return_value=False):
            self.assertEqual(self.bridge.status()["state"], "disconnected")

    @unittest.skipUnless(os.name == "nt", "Windows share-mode lock")
    def test_connector_lock_probe_matches_exclusive_share_mode(self):
        import ctypes
        from ctypes import wintypes
        create = ctypes.windll.kernel32.CreateFileW
        create.restype = wintypes.HANDLE
        self.assertFalse(self.bridge._connector_holds_lock())
        handle = create(str(self.home / "connector.lock"), 0xC0000000, 0, None, 4, 0x80, None)
        self.assertNotEqual(handle, wintypes.HANDLE(-1).value)
        try:
            self.assertTrue(self.bridge._connector_holds_lock())
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
        self.assertFalse(self.bridge._connector_holds_lock())

    def test_path_validation(self):
        with self.assertRaises(ToolError):
            validate_tool("vegas_save_project", {"path": "relative.veg"})
        with self.assertRaises(ToolError):
            validate_tool("vegas_save_project", {"path": str(Path(self.temp.name) / "wrong.mp4")})
        existing = Path(self.temp.name) / "existing.veg"
        existing.write_bytes(b"keep")
        with self.assertRaises(ToolError):
            validate_tool("vegas_save_project", {"path": str(existing)})
        validate_tool("vegas_save_project", {"path": str(existing), "overwrite": True})

    def test_media_listing_is_bounded_and_ignores_symlinks(self):
        folder = Path(self.temp.name) / "media"
        folder.mkdir()
        (folder / "video.mp4").write_bytes(b"video")
        (folder / "ignore.txt").write_text("ignored")
        sub = folder / "sub"
        sub.mkdir()
        (sub / "audio.wav").write_bytes(b"audio")
        try:
            (sub / "cycle").symlink_to(folder, target_is_directory=True)
        except OSError:
            pass  # Windows may disable unprivileged symlink creation.
        self.assertEqual(len(self.bridge.list_media(str(folder))["media"]), 1)
        self.assertEqual(len(self.bridge.list_media(str(folder), True)["media"]), 2)

    def test_strict_json_rejects_duplicates_and_nonfinite_exponents(self):
        for value in ('{"a":1,"a":2}', '{"a":1e999}', '{"a":Infinity}'):
            with self.assertRaises(ValueError):
                strict_json(value)

    def test_a_preview_clip_is_returned_as_a_path_not_an_image_block(self):
        clip, still = Path(self.temp.name) / "preview.mp4", Path(self.temp.name) / "strip.jpg"
        clip.write_bytes(b"not an image")
        still.write_bytes(b"\xff\xd8 small jpeg")
        self.assertIsNone(image_block({"kind": "video", "path": str(clip)}))
        self.assertEqual(image_block({"kind": "image", "path": str(still)})["mimeType"], "image/jpeg")

    def test_absolute_script_invocation_from_other_cwd(self):
        script = Path(__file__).resolve().parents[1] / "cutbridge" / "__main__.py"
        result = subprocess.run([sys.executable, str(script), "--home", str(self.home), "--status"],
                                cwd=self.temp.name, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 2, result.stderr)  # no heartbeat: not ready
        self.assertEqual(json.loads(result.stdout)["home"], str(self.home))

    def test_status_surfaces_modal_dialogs_online_and_on_uncertain(self):
        write_json(self.home / "heartbeat.json", {
            "connector": "VEGAS", "version": EXPECTED_CONNECTOR, "updated_utc": timestamp(utc_now()),
            "busy": False, "state": "ready", "process_id": 123, "modal_dialogs": ["Missing Media"],
        })
        status = self.bridge.status()
        self.assertEqual(status.get("modal_dialogs"), ["Missing Media"])
        self.assertIn("Missing Media", status.get("detail", ""))

        # Stale heartbeat while VEGAS holds lock (uncertain): probe process windows for #32770 dialogs.
        write_json(self.home / "heartbeat.json", {
            "connector": "VEGAS", "version": EXPECTED_CONNECTOR, "updated_utc": timestamp(utc_now() - timedelta(seconds=60)),
            "busy": True, "state": "busy", "process_id": 456,
        })
        with patch.object(Bridge, "_connector_holds_lock", return_value=True), \
                patch.object(Bridge, "_process_modal_dialogs", return_value=["The system is low on memory"]):
            status = self.bridge.status()
            self.assertEqual(status["state"], "uncertain")
            self.assertEqual(status.get("modal_dialogs"), ["The system is low on memory"])
            self.assertIn("The system is low on memory", status["detail"])

        # Stale heartbeat during a render while VEGAS holds lock: still reports any open modal dialog.
        write_json(self.home / "heartbeat.json", {
            "connector": "VEGAS", "version": EXPECTED_CONNECTOR, "updated_utc": timestamp(utc_now() - timedelta(seconds=60)),
            "busy": True, "state": "rendering", "process_id": 456,
        })
        with patch.object(Bridge, "_connector_holds_lock", return_value=True), \
                patch.object(Bridge, "_process_modal_dialogs", return_value=["The system is low on memory"]):
            status = self.bridge.status()
            self.assertEqual(status["state"], "rendering")
            self.assertEqual(status.get("modal_dialogs"), ["The system is low on memory"])
            self.assertIn("The system is low on memory", status["detail"])

    def test_external_title_and_peak_building_surfaced_in_status_and_submit(self):
        write_json(self.home / "heartbeat.json", {
            "connector": "VEGAS", "version": EXPECTED_CONNECTOR, "updated_utc": timestamp(utc_now()),
            "busy": True, "state": "busy", "action": "vegas_operation",
            "external_title": "42% - Building peaks - VEGAS Pro 23.0", "process_id": 123,
        })
        status = self.bridge.status()
        self.assertEqual(status.get("external_title"), "42% - Building peaks - VEGAS Pro 23.0")
        self.assertIn("busy with its own render or operation; queued requests wait.", status["detail"])
        self.assertIn("42% - Building peaks", status["detail"])
        with self.assertRaises(ToolError) as refused:
            self.bridge.call("vegas_get_project", {})
        self.assertIn("its own render or operation", str(refused.exception))
        self.assertIn("42% - Building peaks", str(refused.exception))

        # Without external_title, refusal still mentions building peaks as an example.
        write_json(self.home / "heartbeat.json", {
            "connector": "VEGAS", "version": EXPECTED_CONNECTOR, "updated_utc": timestamp(utc_now()),
            "busy": True, "state": "busy", "action": "vegas_operation", "process_id": 123,
        })
        with self.assertRaises(ToolError) as refused_plain:
            self.bridge.call("vegas_get_project", {})
        self.assertIn("its own render or operation", str(refused_plain.exception))
        self.assertIn("peaks", str(refused_plain.exception).lower())

    def test_a_dialog_blocking_vegas_is_named_and_not_waited_for(self):
        # Live check 8 (2026-12-06): Missing Media kept the title at "100% - Untitled"; the connector reports an operation and the dialog.
        write_json(self.home / "heartbeat.json", {
            "connector": "VEGAS", "version": EXPECTED_CONNECTOR, "updated_utc": timestamp(utc_now()),
            "busy": True, "state": "busy", "action": "vegas_operation", "modal_dialogs": ["Missing Media"],
            "external_title": "100% - Untitled - VEGAS Pro 23.0", "process_id": 123,
        })
        status = self.bridge.status()
        self.assertEqual((status["state"], status["modal_dialogs"]), ("busy", ["Missing Media"]))
        started = time.monotonic()
        with self.assertRaises(ToolError) as refused:
            self.bridge.submit("get_project", {}, busy_wait=30.0)
        self.assertLess(time.monotonic() - started, 5)
        for fragment in ("open dialog: Missing Media", "Ask the user", "Nothing was queued"):
            self.assertIn(fragment, str(refused.exception))
        self.assertEqual(list((self.home / "requests").glob("*.json")), [])

    def test_modal_dialog_rule_matches_the_connector(self):
        wpf = "HwndWrapper[VEGAS Domain;;e777fd68"
        blocked, free = ("Vegas.Class.Frame", "100% - Untitled - VEGAS Pro 23.0", False), ("Vegas.Class.Frame", "Untitled - VEGAS Pro 23.0", True)
        cases = [([blocked, (wpf, "Missing Media", True), ("WindowsForms10.Window.8", "CutBridge", False)], ["Missing Media"]),
                 ([free, (wpf, "Missing Media", True)], []),                    # main window not blocked: a plain WPF window
                 ([blocked, (wpf, "Missing Media", False)], []),                # itself blocked by another dialog
                 ([blocked, (wpf, "Writing MP4 File: 36%", True), (wpf, "", True)], []),   # render progress, WPF popup
                 ([free, ("#32770", "Open", True), ("#32770", "", True)], ["Open", "(untitled dialog)"])]
        for windows, expected in cases:
            with self.subTest(windows=windows):
                self.assertEqual(Bridge._modal_dialog_titles(windows), expected)

    def test_failed_reply_preserves_partial_added_events_and_started_proxies(self):
        clips_job = uuid.uuid4().hex
        write_json(self.home / "responses" / f"{clips_job}.json", {
            "id": clips_job, "state": "failed",
            "result": {
                "action": "add_clips", "project_token": "a" * 32,
                "revision_before": "0" * 16, "revision_after": "1" * 16, "timeline_changed": True,
                "added_events": [{"track_index": 0, "event_index": 0, "event_id": "77", "type": "video"}],
            },
            "error": "boom. 1 event was already added before this failure (see added_events).",
        })
        clips_status = self.bridge.job_status(clips_job)
        self.assertEqual(clips_status["state"], "failed")
        self.assertEqual(clips_status["result"]["added_events"],
                         [{"track_index": 0, "event_index": 0, "event_id": "77", "type": "video"}])

        proxy_job = uuid.uuid4().hex
        write_json(self.home / "responses" / f"{proxy_job}.json", {
            "id": proxy_job, "state": "failed",
            "result": {
                "action": "generate_proxies", "project_token": "a" * 32, "revision_before": None,
                "started": [{"path": "C:\\media\\a.mp4", "proxy": "C:\\media\\a.mp4.sfvp0", "exists": False}],
            },
            "error": "boom. 1 proxy was already started before this failure (see started).",
        })
        proxy_status = self.bridge.job_status(proxy_job)
        self.assertEqual(proxy_status["state"], "failed")
        self.assertEqual(proxy_status["result"]["started"],
                         [{"path": "C:\\media\\a.mp4", "proxy": "C:\\media\\a.mp4.sfvp0", "exists": False}])


if __name__ == "__main__":
    unittest.main()
