import contextlib
import io
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import tempfile
import unittest
from datetime import timedelta
from unittest.mock import patch

from cutbridge import __version__
from cutbridge.bridge import EXPECTED_CONNECTOR, timestamp, utc_now, write_json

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
        text = self.run_cli("--diagnose").stdout.decode()
        self.assertIn("CutBridge diagnostics", text)
        self.assertIn(job, text)
        self.assertIn("<mailbox>", text)
        for forbidden in (str(self.home), self.temp.name, os.path.expanduser("~")):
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


if __name__ == "__main__":
    unittest.main()
