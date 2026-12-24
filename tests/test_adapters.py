"""The two adapters answer the same editorial requests the same way (1.5.0, Q2 adapter part): one workspace, one MCP server process
started once and reused for every MCP call, one CLI process per `--call`. Facts are compared, not times or stamps; refusals must read the
same on both sides. No VEGAS, no network: the media is a few WAV files written with the wave module."""

import importlib
import json
import math
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path

from cutbridge import schemas
from cutbridge.bridge import Bridge
from cutbridge.direction import Workspace

ROOT = Path(__file__).resolve().parents[1]
STAMP_KEYS = ("utc", "created", "updated", "started", "ended", "modified")
# One read action per editorial tool with content the workspace holds (or the documented example for a tool that needs none).
CALLS = {
    "cutbridge_project_context": ("summary", {}),
    "cutbridge_brief": ("draft", {"text": "Bande-annonce de 45 secondes en 16:9, pas de spoilers."}),
    "cutbridge_index": ("sources", {"status": "current"}),
    "cutbridge_search": ("parse", {"text": "conduite de nuit avec peu de paroles"}),
    "cutbridge_story": ("outline", {"seconds": 90, "rate": "30"}),
    "cutbridge_music_map": ("ramp", {"duration": 2.0, "curve": "anticipation", "anchor": 1.2, "rate": "30/1", "audio": "muted"}),
    "cutbridge_variants": ("directions", {"directions": ["cinematic", "dynamic"], "count": 2}),
    "cutbridge_reference": ("list", {"status": "current"}),
    "cutbridge_revision_compare": ("list", {"type": "snapshot"}),
    "cutbridge_assets": ("list", {"of": "assets"}),
    "cutbridge_protect": ("status", {}),                                  # answers offline: state none, connector disconnected
}
# Read actions that need a document, checked for an identical refusal before any document exists. test_07 gives those tools content.
NEEDS_DOCUMENT = {
    "cutbridge_highlights": ("shortlist", {"count": 10}, "a ranked selection (highlights rank first)"),
    "cutbridge_edit_plan": ("status", {"id": "plan0001"}, "a stored plan"),
    "cutbridge_reframe": ("inspect", {"proposal": "0123456789abcdef", "shot": "s001"}, "a reframe proposal"),
    "cutbridge_repair": ("classify", {"audit": "audit0001"}, "a quality audit document"),
}


def tone(path, seconds, frequency, rate=8000):
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(b"".join(struct.pack("<h", int(12000 * math.sin(2 * math.pi * frequency * n / rate))) for n in range(int(seconds * rate))))
    return path


def facts(value):
    """The reply without times and stamps: the part both adapters must agree on."""
    if isinstance(value, dict):
        return {key: facts(item) for key, item in value.items() if not (key.endswith("_utc") or key.endswith("_ns") or key in STAMP_KEYS)}
    if isinstance(value, list):
        return [facts(item) for item in value]
    return value


def compact(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


class McpServer:
    """One `python -m cutbridge` process speaking JSON-RPC on stdin and stdout, started once and reused."""

    def __init__(self, home, environment):
        self.process = subprocess.Popen([sys.executable, "-m", "cutbridge", "--home", str(home)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, cwd=str(ROOT), env=environment, text=True, encoding="utf-8")
        self.identifier = 0
        self.send({"jsonrpc": "2.0", "id": self.next_id(), "method": "initialize", "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                                                                                              "clientInfo": {"name": "adapter-test", "version": "0"}}})
        self.write({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def next_id(self):
        self.identifier += 1
        return self.identifier

    def write(self, message):
        self.process.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
        self.process.stdin.flush()

    def send(self, message):
        self.write(message)
        line = self.process.stdout.readline()
        if not line:
            raise AssertionError("the MCP server stopped answering")
        return json.loads(line)

    def tool(self, name, arguments):
        """(is_error, text) of one tools/call, the text being the JSON payload or the refusal."""
        reply = self.send({"jsonrpc": "2.0", "id": self.next_id(), "method": "tools/call", "params": {"name": name, "arguments": arguments}})
        result = reply["result"]
        return result["isError"], result["content"][0]["text"]

    def close(self):
        self.process.stdin.close()
        self.process.wait(timeout=30)


class AdapterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.mkdtemp(prefix="cb-adapters-")
        root = Path(cls.temp)
        cls.home = root / "bridge"
        cls.ws = root / "edit" / "direction"
        cls.media = root / "Media"
        cls.ws.mkdir(parents=True)
        cls.media.mkdir()
        cls.environment = {**os.environ, "CUTBRIDGE_MEMORY": str(root / "memory")}
        for name in ("CUTBRIDGE_OUTPUT_ROOT", "CUTBRIDGE_CACHE_DIR"):
            cls.environment.pop(name, None)
        Bridge(cls.home).call("cutbridge_direction", {"action": "init", "workspace": str(cls.ws)})
        tone(cls.media / "a_take.wav", 1.0, 440)
        tone(cls.media / "b_take.wav", 2.0, 220)
        cls.mcp = McpServer(cls.home, cls.environment)
        cls.isolated = root / "elsewhere"
        cls.isolated.mkdir()

    @classmethod
    def tearDownClass(cls):
        cls.mcp.close()
        shutil.rmtree(cls.temp, ignore_errors=True)

    def cli(self, tool, arguments):
        """(returncode, stdout, stderr) of one `python -m cutbridge --call` process."""
        path = Path(self.temp) / f"args-{self.mcp.next_id()}.json"
        path.write_text(json.dumps(arguments, ensure_ascii=False), encoding="utf-8")
        process = subprocess.run([sys.executable, "-m", "cutbridge", "--home", str(self.home), "--call", tool, "--arguments-file", str(path)],
                                 capture_output=True, text=True, encoding="utf-8", cwd=str(ROOT), env=self.environment, timeout=60)
        return process.returncode, process.stdout, process.stderr

    def cli_ok(self, tool, arguments):
        """The payload of one CLI call that must succeed."""
        code, out, err = self.cli(tool, arguments)
        self.assertEqual(code, 0, err)
        return json.loads(out)

    def envelope(self, tool, action, request=None, **extra):
        """A tool call with the workspace named, except for a tool that takes none."""
        module = importlib.import_module("cutbridge." + schemas.EDITORIAL[tool][0])
        needs_ws = action not in module.ACTIONS or module.ACTIONS[action].workspace   # help and workspace-free actions name no workspace
        return {"action": action, **({"workspace": str(self.ws)} if needs_ws else {}), "request": request or {}, **extra}

    def both(self, tool, arguments):
        """(cli payload, mcp payload) for a call that must succeed on both adapters."""
        code, out, err = self.cli(tool, arguments)
        self.assertEqual(code, 0, err)
        is_error, text = self.mcp.tool(tool, arguments)
        self.assertFalse(is_error, text)
        return json.loads(out), json.loads(text)

    def refused_both(self, tool, arguments):
        """(cli message, mcp message) for a call that both adapters must refuse."""
        code, out, err = self.cli(tool, arguments)
        self.assertEqual(code, 1, out)
        is_error, text = self.mcp.tool(tool, arguments)
        self.assertTrue(is_error, text)
        return err.strip(), text.strip()

    # The shared workspace: two media files, indexed once through the CLI.

    def test_01_index_the_shared_workspace_through_the_cli(self):
        code, out, err = self.cli("cutbridge_index", self.envelope("cutbridge_index", "scan", {"roots": [str(self.media)]}))
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["listed"], 2)

    def test_02_every_editorial_tool_answers_a_read_action_with_content_the_same_way(self):
        for tool, (action, request) in CALLS.items():
            with self.subTest(tool=tool, action=action):
                cli_payload, mcp_payload = self.both(tool, self.envelope(tool, action, request))
                self.assertTrue(set(facts(cli_payload)) - {"next"}, f"{tool} {action} replied without content")
                self.assertEqual(facts(cli_payload), facts(mcp_payload))
                self.assertEqual(len(compact(facts(cli_payload))), len(compact(facts(mcp_payload))))

    def test_02b_read_actions_that_need_a_prior_document_refuse_identically_and_name_it(self):
        for tool, (action, request, needed) in NEEDS_DOCUMENT.items():
            with self.subTest(tool=tool, action=action):
                cli_text, mcp_text = self.refused_both(tool, self.envelope(tool, action, request))
                self.assertEqual(cli_text, mcp_text)
                self.assertNotIn("Traceback", cli_text)
                self.assertTrue(cli_text, f"{tool} {action} must say that {needed} is missing")

    def test_02c_every_context_view_answers_the_same_way_and_a_cursor_of_another_snapshot_is_refused_the_same(self):
        ws = Path(self.temp) / "edit" / "context"
        ws.mkdir(parents=True)
        self.cli_ok("cutbridge_direction", {"action": "init", "workspace": str(ws)})
        self.cli_ok("cutbridge_direction", {"action": "put", "workspace": str(ws), "document": {"cutbridge_doc": {"type": "brief", "version": 1},
                    "mode": "guided", "request": "Bande-annonce « douce » — 夜のドライブ 😀."}})
        self.cli_ok("cutbridge_direction", {"action": "put", "workspace": str(ws), "document": {"cutbridge_doc": {"type": "intention", "version": 1},
                    "stance": "Tension, émotion."}})
        for view in ("summary", "editorial", "technical", "pending", "full", "handoff"):
            with self.subTest(view=view):
                cli_payload, mcp_payload = self.both("cutbridge_project_context", {"action": view, "workspace": str(ws)})
                self.assertEqual(facts(cli_payload), facts(mcp_payload))
                self.assertTrue(cli_payload)
        cli_rows, mcp_rows, cursor = [], [], None
        for _ in range(20):   # every page, one row at a time, the CLI and the MCP server in turn
            arguments = {"action": "full", "workspace": str(ws), "limit": 1, **({"cursor": cursor} if cursor else {})}
            page = self.cli_ok("cutbridge_project_context", arguments)
            is_error, text = self.mcp.tool("cutbridge_project_context", arguments)
            self.assertFalse(is_error, text)
            cli_rows += page["rows"]
            mcp_rows += json.loads(text)["rows"]
            cursor = page["next_cursor"]
            if not cursor:
                break
        self.assertEqual(cli_rows, mcp_rows)
        self.assertEqual(len(cli_rows), 5, cli_rows)   # two documents and three journal entries
        self.assertIn("夜のドライブ", json.dumps(cli_rows, ensure_ascii=False))
        first = self.cli_ok("cutbridge_project_context", {"action": "full", "workspace": str(ws), "limit": 1})
        self.cli_ok("cutbridge_direction", {"action": "put", "workspace": str(ws), "document": {"cutbridge_doc": {"type": "proposal", "version": 1},
                    "scope": "edit", "kind": "repair", "starting_point": "Secousse à 0:42"}})
        refused = self.refused_both("cutbridge_project_context", {"action": "full", "workspace": str(ws), "limit": 1, "cursor": first["next_cursor"]})
        self.assertEqual(refused[0], refused[1])
        self.assertIn("older state", refused[0])

    def test_03_every_editorial_tool_answers_help_the_same_way(self):
        for tool in schemas.EDITORIAL:
            with self.subTest(tool=tool):
                cli_payload, mcp_payload = self.both(tool, self.envelope(tool, "help"))
                self.assertTrue(cli_payload)
                self.assertEqual(facts(cli_payload), facts(mcp_payload))

    def test_04_paging_by_cursor_crosses_the_two_processes(self):
        arguments = self.envelope("cutbridge_index", "sources", {"status": "current"}, limit=1)
        whole = self.mcp.tool("cutbridge_index", self.envelope("cutbridge_index", "sources", {"status": "current"}))
        full = json.loads(whole[1])["sources"]
        self.assertEqual(len(full), 2)
        code, out, err = self.cli("cutbridge_index", arguments)
        self.assertEqual(code, 0, err)
        first = json.loads(out)
        self.assertIsNotNone(first["next_cursor"])
        is_error, text = self.mcp.tool("cutbridge_index", {**arguments, "cursor": first["next_cursor"]})
        self.assertFalse(is_error, text)
        second = json.loads(text)
        self.assertIsNone(second["next_cursor"])
        self.assertEqual([row["id"] for row in first["sources"] + second["sources"]], [row["id"] for row in full])

    def test_05_a_stale_cursor_is_refused_the_same_way_after_a_change(self):
        arguments = self.envelope("cutbridge_index", "sources", {"status": "current"}, limit=1)
        code, out, err = self.cli("cutbridge_index", arguments)
        self.assertEqual(code, 0, err)
        cursor = json.loads(out)["next_cursor"]
        tone(self.media / "c_take.wav", 0.5, 330)
        self.assertEqual(self.cli("cutbridge_index", self.envelope("cutbridge_index", "scan", {"roots": [str(self.media)]}))[0], 0)
        refused = self.refused_both("cutbridge_index", {**arguments, "cursor": cursor})
        self.assertEqual(refused[0], refused[1])
        self.assertIn("older state", refused[0])
        (self.media / "c_take.wav").unlink()

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg and ffprobe are needed for a real picture and sound")
    def test_07_highlights_edit_plan_reframe_and_repair_answer_with_content_the_same_way(self):
        # Real media in its own folder: a 2 s picture with a tone; each owner's document is made by the CLI, then read through both adapters.
        clips = Path(self.temp) / "Clips"
        clips.mkdir()
        clip = clips / "clip.mkv"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=25:duration=2", "-f", "lavfi", "-i",
                        "sine=frequency=440:duration=2", "-shortest", "-c:v", "mpeg4", "-q:v", "6", "-c:a", "pcm_s16le", str(clip)], check=True, timeout=120)
        stat = clip.stat()
        self.assertEqual(self.cli_ok("cutbridge_index", self.envelope("cutbridge_index", "scan", {"roots": [str(clips)]}))["listed"], 1)
        source = next(row["id"] for row in self.cli_ok("cutbridge_index", self.envelope("cutbridge_index", "sources", {}))["sources"] if row["path"].endswith("clip.mkv"))
        self.cli_ok("cutbridge_index", self.envelope("cutbridge_index", "analyze", {"sources": [source], "levels": ["signal"], "kinds": ["picture", "sound"]}))
        # Highlights: a moment the user placed is an anchor of its own; rank stores a selection, the shortlist reads it.
        self.cli_ok("cutbridge_index", self.envelope("cutbridge_index", "observe", {"source": source, "observations": [
            {"start": 0.2, "end": 0.8, "labels": ["reveal"], "observer": "user", "user_words": "Le moment de révélation."}]}))
        self.cli_ok("cutbridge_highlights", self.envelope("cutbridge_highlights", "rank", {"recipe": "gaming@1", "sources": [source]}))
        cli_payload, mcp_payload = self.both("cutbridge_highlights", self.envelope("cutbridge_highlights", "shortlist", {"count": 1}))
        self.assertEqual(facts(cli_payload), facts(mcp_payload))
        self.assertEqual(len(cli_payload["picks"]), 1, cli_payload)                         # the user's moment is the one pick
        # Edit plan: one picture clip of the file, stored from its real bytes and then read as status.
        plan = {"title": "Clip cut", "purpose": "build", "timeline": {"rate": "25/1", "length": 50, "width": 320, "height": 180, "origin": 0},
                "sources": [{"key": "clip", "path": str(clip), "bytes": stat.st_size, "modified_ns": str(stat.st_mtime_ns), "duration": "2",
                             "has_video": True, "has_audio": True, "width": 320, "height": 180, "rate": "25/1"}],
                "tracks": [{"key": "picture", "type": "video", "order": 0, "role": "picture"}],
                "items": [{"id": "v1", "kind": "clip", "track": "picture", "source": "clip", "in": "0", "start": 0, "frames": 50}], "inputs": {}}
        plan_id = self.cli_ok("cutbridge_edit_plan", self.envelope("cutbridge_edit_plan", "store", {"plan": plan}))["id"]
        cli_payload, mcp_payload = self.both("cutbridge_edit_plan", self.envelope("cutbridge_edit_plan", "status", {"id": plan_id}))
        self.assertEqual(facts(cli_payload), facts(mcp_payload))
        self.assertTrue(cli_payload.get("units"), cli_payload)                              # the stored plan lists its unit
        # Reframe: a 9:16 proposal of the file, read back per shot through both adapters.
        proposal = self.cli_ok("cutbridge_reframe", self.envelope("cutbridge_reframe", "propose", {"path": str(clip), "format": {"name": "9:16"}}))
        cli_payload, mcp_payload = self.both("cutbridge_reframe", self.envelope("cutbridge_reframe", "inspect", {"proposal": proposal["proposal"]}))
        self.assertEqual(facts(cli_payload), facts(mcp_payload))
        self.assertTrue(cli_payload["rows"], cli_payload)                                   # one row per shot of the 9:16 proposal
        # Repair: a kept quality audit of the file, classified through both adapters.
        audit = self.cli_ok("cutbridge_quality_check", {"path": str(clip), "workspace": str(self.ws)})["audit"]
        cli_payload, mcp_payload = self.both("cutbridge_repair", self.envelope("cutbridge_repair", "classify", {"audit": audit}))
        self.assertEqual(facts(cli_payload), facts(mcp_payload))
        self.assertEqual(cli_payload["audit"], audit)
        self.assertIn("counts", cli_payload, cli_payload)

    def test_08_a_source_without_audio_gets_the_same_sound_reply_on_both_adapters(self):
        mute_dir = Path(self.temp) / "Mute"
        mute_dir.mkdir()
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=25:duration=1", "-c:v", "mpeg4",
                        "-q:v", "6", str(mute_dir / "mute.mkv")], check=True, timeout=120)
        self.cli_ok("cutbridge_index", self.envelope("cutbridge_index", "scan", {"roots": [str(mute_dir)]}))
        source = next(row["id"] for row in self.cli_ok("cutbridge_index", self.envelope("cutbridge_index", "sources", {}))["sources"]
                      if row["path"].endswith("mute.mkv"))
        cli_payload, mcp_payload = self.both("cutbridge_index", self.envelope("cutbridge_index", "analyze",
                                                                              {"sources": [source], "levels": ["signal"], "kinds": ["sound"]}))
        self.assertEqual(cli_payload, mcp_payload)
        self.assertEqual((cli_payload["no_stream"], cli_payload["complete"]), ([{"source": source, "kinds": ["sound"]}], True))   # named, not read as silence

    def test_06_a_wrong_workspace_an_unknown_action_and_an_unknown_field_are_refused_the_same_way(self):
        cases = {
            "wrong workspace": self.envelope("cutbridge_index", "sources", {}) | {"workspace": str(self.isolated)},
            "unknown action": self.envelope("cutbridge_index", "vanish", {}),
            "unknown field": self.envelope("cutbridge_index", "sources", {"surprise": 1}),
            "foreign network path": self.envelope("cutbridge_index", "scan", {"roots": ["\\\\server\\share\\media"]}),
        }
        for label, arguments in cases.items():
            with self.subTest(case=label):
                cli_text, mcp_text = self.refused_both("cutbridge_index", arguments)
                self.assertEqual(cli_text, mcp_text)
                self.assertTrue(cli_text, "a refusal must say what was refused")
        # An unknown source id is a reply, not an error: both adapters name it under refused and measure nothing.
        cli_payload, mcp_payload = self.both("cutbridge_index", self.envelope("cutbridge_index", "analyze",
                                                                              {"sources": ["src_000000000000"], "levels": ["signal"], "kinds": ["sound"]}))
        self.assertEqual(cli_payload, mcp_payload)
        self.assertEqual((cli_payload["refused"][0]["source"], cli_payload["complete"], cli_payload["units_completed"]),
                         ("src_000000000000", False, 0))
