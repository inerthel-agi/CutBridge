import contextlib
import io
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import timedelta
from unittest.mock import patch

from cutbridge import __version__
from cutbridge.bridge import EXPECTED_CONNECTOR, read_json, timestamp, utc_now, write_json
from cutbridge.discovery import REV

ROOT = Path(__file__).resolve().parents[1]


class CliTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name) / "bridge"
        for name in ("requests", "processing", "responses"):
            (self.home / name).mkdir(parents=True)

    def run_cli(self, *arguments, home=True):
        command = [sys.executable, "-m", "cutbridge", *(["--home", str(self.home)] if home else []), *arguments]
        env = {**os.environ, "PYTHONPATH": str(ROOT)}
        env.pop("CUTBRIDGE_HOME", None)
        return subprocess.run(command, capture_output=True, timeout=60, cwd=self.temp.name, env=env)

    def heartbeat(self, state="ready", age=0, stamp=None):
        write_json(self.home / "heartbeat.json", {"connector": "VEGAS", "version": EXPECTED_CONNECTOR, "busy": state == "busy",
                   "state": state, "updated_utc": stamp or timestamp(utc_now() - timedelta(seconds=age))})

    def test_status_exit_codes_follow_the_state(self):
        self.assertEqual(self.run_cli("--status").returncode, 2)  # no heartbeat: disconnected
        now = utc_now()
        self.heartbeat(stamp=f"{now:%Y-%m-%dT%H:%M:%S}.{now.microsecond:06d}0Z")  # .NET style, 7 digits
        result = self.run_cli("--status")
        self.assertEqual((result.returncode, json.loads(result.stdout)["state"]), (0, "ready"))
        self.heartbeat(state="rendering")
        self.assertEqual(self.run_cli("--status").returncode, 0)
        (self.home / "heartbeat.json").write_text("{broken", "utf-8")
        self.assertEqual(self.run_cli("--status").returncode, 2)  # uncertain

    def test_status_with_a_mistyped_home_creates_nothing(self):
        missing = Path(self.temp.name) / "typo"
        result = subprocess.run([sys.executable, "-m", "cutbridge", "--home", str(missing), "--status"],
                                capture_output=True, timeout=60, cwd=self.temp.name, env={**os.environ, "PYTHONPATH": str(ROOT)})
        self.assertEqual(result.returncode, 2)
        self.assertFalse(missing.exists())

    def test_badly_quoted_arguments_get_an_actionable_message(self):
        result = self.run_cli("--call", "cutbridge_job_status", "--arguments", "{job_id:0123}")
        self.assertEqual(result.returncode, 1)
        message = result.stderr.decode()
        self.assertIn("not valid JSON", message)
        self.assertIn("position", message)
        self.assertIn("--arguments-file", message)
        self.assertNotIn("Local operation failed", message)

    def test_arguments_nested_too_deeply_are_refused_in_one_line(self):
        deep = Path(self.temp.name) / "deep.json"
        deep.write_text("[" * 100000, "utf-8")
        result = cli("--call", "cutbridge_status", "--arguments-file", str(deep), home=self.home, cwd=self.temp.name)
        self.assertEqual((result.returncode, result.stderr.count(b"Traceback")), (1, 0), result.stderr[-300:])

    def test_arguments_file_and_ascii_output(self):
        folder = Path(self.temp.name) / "média"
        folder.mkdir()
        (folder / "café.mp4").write_bytes(b"x")
        arguments = Path(self.temp.name) / "arguments.json"
        arguments.write_text(json.dumps({"directory": str(folder)}), "utf-8-sig")  # PowerShell 5.1 writes a BOM
        result = self.run_cli("--call", "cutbridge_list_media", "--arguments-file", str(arguments))
        self.assertEqual(result.returncode, 0, result.stderr)
        result.stdout.decode("ascii")  # intact whatever the console code page
        self.assertEqual(json.loads(result.stdout)["media"][0]["path"], str(folder / "café.mp4"))

    def test_queued_job_hint_and_wait_exit_codes(self):
        self.heartbeat()
        result = self.run_cli("--call", "vegas_get_project", "--arguments", "{}")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)["state"], "pending")
        self.assertIn("cutbridge_job_status", result.stderr.decode())
        self.assertNotIn("rerun", result.stderr.decode())
        for request in (self.home / "requests").glob("*.json"):
            request.unlink()
        started = self.run_cli("--call", "vegas_get_project", "--arguments", "{}", "--wait", "--timeout", "1")
        self.assertEqual(started.returncode, 2)  # still pending: unresolved
        self.assertEqual(json.loads(started.stdout)["state"], "pending")

    def test_diagnose_report_is_redacted(self):
        self.heartbeat()
        job = "f" * 32
        write_json(self.home / "responses" / f"{job}.json", {"id": job, "state": "failed", "result": {"action": "render"},
                   "error": f"Cannot write {self.home / 'x.mp4'} for {os.path.expanduser('~')}\\me"})
        write_json(self.home / "responses" / f"{'e' * 32}.json", {"id": "e" * 32, "state": "failed", "result": {"action": "render"},
                   "error": "file exists: D:\\Media\\Client Tapes\\interview.mov; token=abcd1234 \x1b[31mred"})
        text = self.run_cli("--diagnose").stdout.decode()
        self.assertIn("CutBridge diagnostics", text)
        self.assertIn(job, text)
        self.assertIn("<mailbox>", text)
        for forbidden in (str(self.home), self.temp.name, os.path.expanduser("~"), "Client Tapes", "abcd1234", "\x1b"):
            self.assertNotIn(forbidden, text)

    def test_python_below_3_10_gets_a_clear_message_and_exit_code(self):
        stderr = io.StringIO()
        with patch.object(sys, "version_info", (3, 9, 1, "final", 0)), contextlib.redirect_stderr(stderr), \
                self.assertRaises(SystemExit) as caught:
            runpy.run_module("cutbridge.__main__", run_name="__main__")
        self.assertEqual(caught.exception.code, 3)
        self.assertIn("Python 3.10", stderr.getvalue())

    def test_versions_agree_across_the_package_the_metadata_and_the_connector(self):
        # Lockstep today; decouple deliberately (and drop the equality below) if server and connector ever diverge.
        connector = re.search(r'Version = "([0-9.]+)"', (ROOT / "vegas" / "Protocol.cs").read_text("utf-8")).group(1)
        project = (ROOT / "pyproject.toml").read_text("utf-8")
        self.assertIn('dynamic = ["version"]', project)  # pyproject reads cutbridge.__version__; no second copy
        self.assertIn('attr = "cutbridge.__version__"', project)
        self.assertEqual((__version__, EXPECTED_CONNECTOR), (connector, connector))
        self.assertIn(f'__version__ = "{connector}"', (ROOT / "cutbridge" / "__init__.py").read_text("utf-8"))
        documented = re.findall(r'"version":\s*"([0-9.]+)"', (ROOT / "docs" / "protocol.md").read_text("utf-8"))
        self.assertTrue(all(value == connector for value in documented), documented)

    def test_pyproject_keeps_the_declared_python_floor(self):
        self.assertIn('requires-python = ">=3.10"', (ROOT / "pyproject.toml").read_text("utf-8"))


def cli(*arguments, home=None, cwd=None, timeout=120):
    command = [sys.executable, "-m", "cutbridge", *(["--home", str(home)] if home else []), *arguments]
    env = {key: value for key, value in os.environ.items() if key != "CUTBRIDGE_HOME"}
    return subprocess.run(command, capture_output=True, timeout=timeout, cwd=cwd, env={**env, "PYTHONPATH": str(ROOT)})


def normalized(value):
    """Without ids, clock values: what must be equal between two adapters."""
    if isinstance(value, dict):
        return {key: normalized(item) for key, item in value.items() if key not in ("id", "job_id", "created_utc", "expires_utc")}
    if isinstance(value, list):
        return [normalized(item) for item in value]
    return value


class AgentCliTests(unittest.TestCase):
    """The command line as an agent uses it: offline discovery, waits that keep their receipt, owned jobs, and parity with MCP."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)
        self.home = self.temp / "bridge"
        for name in ("requests", "processing", "responses"):
            (self.home / name).mkdir(parents=True)
        self.heartbeat(self.home)

    @staticmethod
    def heartbeat(home, state="ready"):
        write_json(home / "heartbeat.json", {"connector": "VEGAS", "version": EXPECTED_CONNECTOR, "busy": False, "state": state,
                                             "updated_utc": timestamp(utc_now())})

    def serve(self, replies, delay=0.0, home=None, stale=False):
        """A simulated connector: claims the next request as the extension does, then publishes each reply in turn.
        stale: after the claim its heartbeat stops (a lost connector, with no connector.lock)."""
        home = home or self.home
        requests = []

        def run():
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                files = list((home / "requests").glob("*.json"))
                if not files:
                    time.sleep(0.02)
                    continue
                claimed = home / "processing" / files[0].name
                try:
                    os.rename(files[0], claimed)
                except OSError:
                    continue
                requests.append(read_json(claimed))
                if stale:
                    write_json(home / "heartbeat.json", {"connector": "VEGAS", "version": EXPECTED_CONNECTOR, "busy": False,
                                                         "state": "ready", "updated_utc": timestamp(utc_now() - timedelta(seconds=60))})
                for index, reply in enumerate(replies):
                    if index:
                        time.sleep(delay)
                    write_json(home / "responses" / files[0].name, {"id": files[0].stem, **reply})
                if replies[-1]["state"] != "running":
                    claimed.unlink()
                return

        thread = threading.Thread(target=run)
        thread.start()
        self.addCleanup(thread.join)
        return requests

    def test_discovery_runs_offline_from_any_folder_without_a_mailbox(self):
        missing = self.temp / "never-created"
        listed = cli("--list-tools", "split", home=missing, cwd=self.temp)
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertEqual(set(json.loads(listed.stdout)), {"tools", "count"})
        described = cli("--describe", "vegas_split_event", "cutbridge_job_status", home=missing, cwd=self.temp)
        self.assertEqual(described.returncode, 0, described.stderr)
        self.assertEqual([tool["name"] for tool in json.loads(described.stdout)["tools"]], ["vegas_split_event", "cutbridge_job_status"])
        self.assertFalse(missing.exists(), "discovery creates no mailbox")

    def test_an_unknown_or_unicode_name_exits_1_with_nothing_on_stdout(self):
        for name in ("vegas_spilt_event", "vegas_\u00e9v\u00e9nement"):
            with self.subTest(name=name):
                result = cli("--describe", name, home=self.temp / "x", cwd=self.temp)
                self.assertEqual((result.returncode, result.stdout), (1, b""))
                self.assertIn("Closest names", result.stderr.decode("utf-8", "replace"))

    def test_summary_needs_a_call_and_is_refused_for_other_tools_before_anything_runs(self):
        self.assertEqual(cli("--status", "--summary", home=self.home, cwd=self.temp).returncode, 2)
        result = cli("--call", "cutbridge_direction", "--arguments", '{"action": "init", "workspace": "D:\\\\x"}', "--summary",
                     home=self.home, cwd=self.temp)
        self.assertEqual(result.returncode, 1)
        self.assertIn(b"not available", result.stderr)
        self.assertEqual(list((self.home / "requests").glob("*.json")), [])
        missing = self.temp / "never-created"
        refused = cli("--call", "cutbridge_direction", "--arguments", '{"action": "init", "workspace": "D:\\\\x"}', "--summary",
                      home=missing, cwd=self.temp)
        self.assertEqual(refused.returncode, 1)
        self.assertFalse(missing.exists(), "a refused --summary creates no mailbox")

    def test_summary_of_a_status_is_compact_json_with_the_same_state(self):
        full = cli("--call", "cutbridge_status", home=self.home, cwd=self.temp)
        compact = cli("--call", "cutbridge_status", "--summary", home=self.home, cwd=self.temp)
        self.assertEqual(compact.returncode, 0)
        # Two live reads differ in clock fields, so compare the keys and the state, not the byte counts.
        self.assertEqual(json.loads(compact.stdout)["state"], json.loads(full.stdout)["state"])
        self.assertEqual(set(json.loads(compact.stdout)), set(json.loads(full.stdout)))
        self.assertEqual((compact.stdout.count(b"\n"), full.stdout.count(b"\n") > 1), (1, True), "a summary is one line; the full reply keeps its layout")

    def test_wait_keeps_the_job_id_and_the_receipt_fields(self):
        requests = self.serve([{"state": "completed", "result": {"revision": REV}}])
        cues = json.dumps({"cues": [{"start": 0, "end": 2, "text": "Hello"}]})
        result = cli("--call", "vegas_add_subtitles", "--arguments", cues, "--wait", "--timeout", "20", home=self.home, cwd=self.temp)
        self.assertEqual(result.returncode, 0, result.stderr)
        reply = json.loads(result.stdout)
        self.assertRegex(reply["job_id"], r"^[0-9a-f]{32}$")
        self.assertEqual((reply["state"], reply["cues"]), ("completed", 1))
        self.assertEqual(len(requests), 1, "one request is submitted, and the wait only polls it")

    def test_a_render_held_for_approval_returns_at_once_with_return_on_approval(self):
        requests = self.serve([{"state": "running", "result": {"action": "render", "awaiting_approval": True}}])
        output = self.temp / "out.mp4"
        arguments = json.dumps({"path": str(output), "renderer": "NVENC", "template": "HD 1080p"})
        started = time.monotonic()
        result = cli("--call", "vegas_render", "--arguments", arguments, "--wait", "--return-on-approval", "--timeout", "60",
                     home=self.home, cwd=self.temp)
        self.assertLess(time.monotonic() - started, 30)
        self.assertEqual(result.returncode, 2, result.stderr)
        reply = json.loads(result.stdout)
        self.assertTrue(reply["result"]["awaiting_approval"])
        self.assertRegex(reply["job_id"], r"^[0-9a-f]{32}$")
        self.assertEqual(result.stderr.decode().count("waits for the user's approval"), 1, "said once")
        self.assertEqual(len(requests), 1)

    def test_a_held_render_is_waited_for_and_said_once_without_the_flag(self):
        held = {"state": "running", "result": {"action": "render", "awaiting_approval": True}}
        requests = self.serve([held, held, {"state": "completed", "result": {"action": "render", "path": "x"}}], delay=0.5)
        arguments = json.dumps({"path": str(self.temp / "held.mp4"), "renderer": "NVENC", "template": "HD 1080p"})
        result = cli("--call", "vegas_render", "--arguments", arguments, "--wait", "--timeout", "60", home=self.home, cwd=self.temp)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["state"], "completed")
        self.assertEqual(result.stderr.decode().count("waits for the user's approval"), 1)
        self.assertEqual(len(requests), 1)

    def test_a_lost_connector_ends_the_wait_as_interrupted_never_completed(self):
        requests = self.serve([{"state": "running", "result": {}}], stale=True)
        started = time.monotonic()
        result = cli("--call", "vegas_get_project", "--arguments", "{}", "--wait", "--timeout", "30", home=self.home, cwd=self.temp)
        self.assertLess(time.monotonic() - started, 20)
        reply = json.loads(result.stdout)
        self.assertEqual((result.returncode, reply["connector_state"]), (2, "interrupted"))
        self.assertNotEqual(reply["state"], "completed")
        self.assertEqual(len(requests), 1)

    def test_an_unreadable_reply_while_waiting_keeps_the_job_id_and_is_not_a_failure(self):
        # The request was sent; a reply the CLI cannot read must neither lose the job_id nor exit 1 (failed).
        requests = self.serve([{"state": "queued", "result": {}}])
        result = cli("--call", "vegas_get_project", "--arguments", "{}", "--wait", "--timeout", "20", home=self.home, cwd=self.temp)
        self.assertEqual(result.returncode, 2, result.stderr)
        reply = json.loads(result.stdout)
        self.assertRegex(reply["job_id"], r"^[0-9a-f]{32}$")
        self.assertIn("Invalid connector response", reply["wait_error"])
        self.assertEqual(len(requests), 1)

    def test_an_owned_job_that_ends_unresolved_does_not_exit_0(self):
        # Its thread ended but the job has no terminal reply on record: the exit code says it is unresolved, not done.
        from cutbridge import __main__ as entry

        class Owner:
            def __init__(self):
                self.checks = 0

            def call(self, name, arguments):
                return {"job_id": "a" * 32, "state": "running"}

            def owns(self, job_id):
                self.checks += 1
                return self.checks < 3

            def job_status(self, job_id):
                return {"id": job_id, "state": "running", "settlement": "The job passed its deadline but its failure could not be recorded."}

        options = type("Options", (), {"call": "cutbridge_profile", "summary": False, "wait": False, "timeout": 1.0,
                                       "return_on_approval": False})()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            value, code = entry.call_tool(options, Owner(), {"path": "x", "background": True})
        self.assertIsNone(value)
        self.assertEqual(code, 2)

    def test_a_refused_render_exits_1_with_its_reason(self):
        requests = self.serve([{"state": "failed", "result": {"action": "render"}, "error": "Refused in the CutBridge panel."}])
        arguments = json.dumps({"path": str(self.temp / "refused.mp4"), "renderer": "NVENC", "template": "HD 1080p"})
        result = cli("--call", "vegas_render", "--arguments", arguments, "--wait", home=self.home, cwd=self.temp)
        self.assertEqual(result.returncode, 1)
        reply = json.loads(result.stdout)
        self.assertEqual((reply["state"], reply["error"]), ("failed", "Refused in the CutBridge panel."))
        self.assertEqual(len(requests), 1, "a refused render is not submitted again")

    def test_a_cancelled_render_exits_1_and_is_not_sent_again(self):
        requests = self.serve([{"state": "running", "result": {"action": "render", "cancel_requested": True}}, {"state": "failed", "result": {"action": "render"}, "error": "The render was cancelled."}])
        arguments = json.dumps({"path": str(self.temp / "cancelled.mp4"), "renderer": "NVENC", "template": "HD 1080p"})
        result = cli("--call", "vegas_render", "--arguments", arguments, "--wait", home=self.home, cwd=self.temp)
        reply = json.loads(result.stdout)
        self.assertEqual((result.returncode, reply["state"], reply["error"], len(requests)), (1, "failed", "The render was cancelled.", 1))

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs FFmpeg and ffprobe")
    def test_a_background_job_prints_one_receipt_and_keeps_its_process_until_it_ends(self):
        media = self.temp / "media.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=duration=2:size=320x240:rate=10",
                        "-f", "lavfi", "-i", "sine=duration=2", "-shortest", "-y", str(media)], check=True, timeout=120)
        arguments = json.dumps({"path": str(media), "background": True})
        started = cli("--call", "cutbridge_profile", "--arguments", arguments, home=self.home, cwd=self.temp, timeout=300)
        self.assertEqual(started.returncode, 0, started.stderr)
        receipt = json.loads(started.stdout)  # exactly one JSON value on stdout
        self.assertEqual(receipt["state"], "running")
        self.assertIn("Keep it running", started.stderr.decode())
        ended = cli("--call", "cutbridge_job_status", "--arguments", json.dumps({"job_id": receipt["job_id"]}), home=self.home, cwd=self.temp)
        self.assertEqual(json.loads(ended.stdout)["state"], "completed")
        waited = cli("--call", "cutbridge_profile", "--arguments", arguments, "--wait", home=self.home, cwd=self.temp, timeout=300)
        self.assertEqual(waited.returncode, 0, waited.stderr)
        reply = json.loads(waited.stdout)
        self.assertEqual((reply["state"], reply["job_id"] != receipt["job_id"]), ("completed", True))
        self.assertIn("result", reply)

    def test_a_job_of_a_killed_process_is_never_reported_completed(self):
        helper = ("import sys, threading\n"
                  "from cutbridge.bridge import Bridge\n"
                  "bridge = Bridge(sys.argv[1])\n"
                  "receipt = bridge.profile_job(lambda: threading.Event().wait(), lambda measured: {}, 600)\n"
                  "print(receipt['job_id'], flush=True)\n"
                  "threading.Event().wait()\n")
        owner = subprocess.Popen([sys.executable, "-c", helper, str(self.home)], stdout=subprocess.PIPE,
                                 env={**os.environ, "PYTHONPATH": str(ROOT)})
        self.addCleanup(owner.stdout.close)
        self.addCleanup(lambda: owner.poll() is None and owner.kill())
        job = owner.stdout.readline().decode().strip()
        self.assertRegex(job, r"^[0-9a-f]{32}$")
        owner.kill()
        owner.wait(timeout=30)
        response = self.home / "responses" / f"{job}.json"
        stored = read_json(response)
        self.assertEqual(stored["state"], "running")
        stored["expires_utc"] = timestamp(utc_now() - timedelta(minutes=5))  # its expiry, as if time had passed
        write_json(response, stored)
        result = cli("--call", "cutbridge_job_status", "--arguments", json.dumps({"job_id": job}), home=self.home, cwd=self.temp)
        reply = json.loads(result.stdout)
        self.assertEqual((result.returncode, reply["state"]), (1, "failed"))
        self.assertIn("deadline", reply["error"])

    def test_the_offline_commands_in_the_guide_run_as_written(self):
        lines = [line.strip() for line in (ROOT / "docs" / "command-line.md").read_text("utf-8").splitlines()
                 if line.strip().startswith(("python -m cutbridge --list-tools", "python -m cutbridge --describe"))]
        self.assertGreaterEqual(len(lines), 2)
        for line in lines:
            with self.subTest(command=line):
                words = line.split()[3:]  # "python -m cutbridge" is the command; the rest are its arguments, as written
                result = cli(*words, cwd=ROOT)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(json.loads(result.stdout))

    def test_the_cli_and_a_fresh_mcp_process_send_the_same_requests_and_errors(self):
        folder = self.temp / "media"
        folder.mkdir()
        (folder / "clip.mp4").write_bytes(b"x")
        cases = [
            ("vegas_split_event", {"event_id": "5", "position": 2.5}),
            ("vegas_split_event", {"position": 2}),
            ("vegas_batch", {"steps": [{"action": "nope"}], "expected_revision": REV}),
            ("vegas_set_audio", {"track_index": 1, "volume_db": -6}),
            ("vegas_get_project", {"offset": 0, "limit": 10}),
            ("cutbridge_list_media", {"directory": str(folder)}),
        ]
        for number, (name, arguments) in enumerate(cases):
            with self.subTest(tool=name, case=number):
                cli_home, mcp_home = self.temp / f"cli{number}", self.temp / f"mcp{number}"
                for home in (cli_home, mcp_home):
                    for part in ("requests", "processing", "responses"):
                        (home / part).mkdir(parents=True)
                    self.heartbeat(home)
                direct = cli("--call", name, "--arguments", json.dumps(arguments), home=cli_home, cwd=self.temp)
                fresh = subprocess.run(
                    [sys.executable, "-m", "cutbridge", "--home", str(mcp_home), "--wait-default", "0"],
                    input=b"".join(json.dumps(line).encode() + b"\n" for line in (
                        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                            "protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "parity", "version": "1"}}},
                        {"jsonrpc": "2.0", "method": "notifications/initialized"},
                        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": name, "arguments": arguments}})),
                    capture_output=True, timeout=120, cwd=self.temp, env={**os.environ, "PYTHONPATH": str(ROOT)})
                reply = next(json.loads(line) for line in fresh.stdout.splitlines() if json.loads(line).get("id") == 2)["result"]
                text = reply["content"][0]["text"]
                if reply["isError"]:
                    self.assertEqual(direct.returncode, 1)
                    self.assertEqual(direct.stderr.decode().strip(), text)
                else:
                    self.assertEqual(direct.returncode, 0, direct.stderr)
                    self.assertEqual(normalized(json.loads(direct.stdout)), normalized(json.loads(text)))
                cli_requests = sorted((cli_home / "requests").glob("*.json"))
                mcp_requests = sorted((mcp_home / "requests").glob("*.json"))
                self.assertEqual(len(cli_requests), len(mcp_requests))
                for left, right in zip(cli_requests, mcp_requests):
                    self.assertEqual(normalized(read_json(left)), normalized(read_json(right)))
                self.assertFalse((cli_home / "sessions").exists(), "the CLI declares no session")
                self.assertTrue((mcp_home / "sessions").exists())


if __name__ == "__main__":
    unittest.main()
