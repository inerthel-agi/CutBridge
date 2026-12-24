"""The editorial envelope: one table, one validator, one dispatcher, analysis jobs. Simulated: temporary folders, no VEGAS, no media."""

import errno
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from cutbridge import editorial, records, schemas
from cutbridge.bridge import Bridge
from cutbridge.direction import FIELDS, VERSIONS, schema
from cutbridge.discovery import describe
from cutbridge.schemas import EDITORIAL, ToolError, obj, validate_tool

ROOT = Path(__file__).resolve().parents[1]
FOLDER = "D:\\Media"


def closed(item, label):
    """Every object of a schema refuses unknown fields, except those declared opaque on purpose."""
    if item.get("type") == "object" and "properties" in item:
        assert item.get("additionalProperties") is False, label
        for key, part in item["properties"].items():
            closed(part, f"{label}.{key}")
    elif item.get("type") == "array":
        assert "items" in item and "maxItems" in item, f"{label}: a list needs items and maxItems"
        closed(item["items"], label + "[]")


class EditorialTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        for name in ("CUTBRIDGE_CACHE_DIR", "CUTBRIDGE_OUTPUT_ROOT", "CUTBRIDGE_MEMORY"):
            os.environ.pop(name, None)
        self.bridge = Bridge(self.root / "bridge")
        self.media = self.root / "Media"
        self.media.mkdir()

    def test_an_unexpected_error_names_the_tool_and_action_and_keeps_the_traceback(self):
        from unittest.mock import Mock
        entry, table = Mock(access="read"), Mock()
        table.ACTIONS = {"probe": entry}
        entry.run.side_effect = KeyError("boom")
        err = io.StringIO()
        with patch.object(editorial, "module", return_value=table), patch("sys.stderr", err):
            with self.assertRaises(ToolError) as caught:
                editorial.call(self.bridge, "cutbridge_probe", {"action": "probe", "request": {}}, None)
        self.assertIn("cutbridge_probe probe failed unexpectedly (KeyError)", str(caught.exception))
        self.assertIn("cutbridge --diagnose", str(caught.exception))
        self.assertIsInstance(caught.exception.__cause__, KeyError)
        self.assertIn("Traceback", err.getvalue())
        entry.run.side_effect = OSError(errno.ENOSPC, "No space left on device")   # the machine's state, not a bug to report
        with patch.object(editorial, "module", return_value=table), self.assertRaisesRegex(ToolError, "The disk is full: cutbridge_probe probe stopped"):
            editorial.call(self.bridge, "cutbridge_probe", {"action": "probe", "request": {}}, None)
        entry.run.side_effect = ToolError("refused: nothing to do")
        with patch.object(editorial, "module", return_value=table):
            with self.assertRaisesRegex(ToolError, "^refused: nothing to do$"):
                editorial.call(self.bridge, "cutbridge_probe", {"action": "probe", "request": {}}, None)

    def real(self, value, schema_, key=""):
        """An example with the documentation's folder replaced by a real one, and the inputs it names created."""
        kind = schema_.get("x-path")
        if isinstance(value, str) and value.startswith(FOLDER):
            path = Path(str(self.media) + value[len(FOLDER):].replace("\\", os.sep))
            (path if kind in ("folder", "output_folder") else path.parent).mkdir(parents=True, exist_ok=True)
            if kind == "file":
                path.touch()
            return str(path)
        if isinstance(value, dict):
            return {name: self.real(item, schema_.get("properties", {}).get(name, {}), name) for name, item in value.items()}
        if isinstance(value, list):
            return [self.real(item, schema_.get("items", {}), key) for item in value]
        return value

    def test_every_tool_has_its_module_with_exactly_the_actions_of_the_table(self):
        for name, (_module, _description, actions) in EDITORIAL.items():
            with self.subTest(tool=name):
                self.assertEqual(tuple(editorial.module(name).ACTIONS), actions)

    def test_every_action_is_described_and_its_example_passes_the_validator(self):
        for name in EDITORIAL:
            for action, item in editorial.module(name).ACTIONS.items():
                with self.subTest(tool=name, action=action):
                    self.assertIn(item.access, editorial.ACCESS)
                    self.assertTrue(item.does.strip())
                    closed(item.request, f"{name}.{action}")
                    arguments = {"action": action, **({"workspace": str(self.media)} if item.workspace else {}),
                                 "request": self.real(item.example, item.request)}
                    validate_tool(name, arguments)
                    self.assertLess(len(json.dumps(editorial.helped(name, action))), 24000)

    def test_the_same_help_on_both_adapters(self):
        for name in EDITORIAL:
            with self.subTest(tool=name):
                told = self.bridge.call(name, {"action": "help"})
                self.assertEqual(set(told["actions"]), set(EDITORIAL[name][2]))
                shell = describe([name])["tools"][0]
                self.assertEqual(shell["actions"], told["actions"])
                action = EDITORIAL[name][2][0]
                self.assertEqual(describe([f"{name}.{action}"])["tools"][0], self.bridge.call(name, {"action": "help", "request": {"action": action}}))
        with self.assertRaisesRegex(ToolError, "has no action"):
            describe(["cutbridge_index.nothing"])

    def test_refusals_come_before_anything_runs(self):
        for arguments, pattern in (({"action": "nothing"}, "must be one of"), ({"action": "status"}, "needs workspace"),
                                   ({"action": "status", "workspace": "relative"}, "absolute"),
                                   ({"action": "status", "workspace": "\\\\server\\share"}, "UNC"),
                                   ({"action": "status", "workspace": str(self.media), "request": {"surprise": 1}}, "unexpected fields"),
                                   ({"action": "status", "workspace": str(self.media), "other": 1}, "unexpected fields")):
            with self.subTest(arguments=arguments), self.assertRaisesRegex(ToolError, pattern):
                self.bridge.call("cutbridge_index", arguments)
        self.assertEqual([path for path in self.media.rglob("*")], [])

    def test_paths_are_checked_by_their_role(self):
        fields = obj({"file": editorial.IN_FILE, "list": {"type": "array", "maxItems": 3, "items": editorial.IN_FOLDER}, "any": editorial.ANY_PATH, "out": editorial.OUT_FILE})
        present = self.media / "a.mp4"
        present.touch()
        editorial._paths({"file": str(present), "list": [str(self.media)], "any": str(self.media / "gone.mp4"), "out": str(self.media / "new.mp4")}, fields, "r")
        for wrong, pattern in (({"file": str(self.media / "gone.mp4")}, "does not exist"), ({"list": [str(present)]}, "does not exist"),
                               ({"any": "\\\\?\\C:\\x"}, "device"), ({"any": "\\\\host\\share\\x"}, "UNC"), ({"out": str(present)}, "file exists.*never replaces a file"),
                               ({"out": str(ROOT / "x.mp4")}, "CutBridge folder")):
            with self.subTest(wrong=wrong), self.assertRaisesRegex(ToolError, pattern):
                editorial._paths(wrong, fields, "r")

    def test_pages_hold_every_row_once_and_refuse_another_state(self):
        def page(cursor=None, generation="g1", limit=7):
            call = editorial.Call(self.bridge, "cutbridge_search", {"action": "query", **({"cursor": cursor} if cursor else {}), "limit": limit}, {"agent": "t"}, 0)
            return call.page("hits", list(range(501)), generation)
        seen, cursor = [], None
        while True:
            reply = page(cursor)
            self.assertEqual(reply["total"], 501)
            seen += reply["hits"]
            cursor = reply["next_cursor"]
            if cursor is None:
                break
        self.assertEqual(seen, list(range(501)))
        cursor = page()["next_cursor"]
        with self.assertRaisesRegex(ToolError, "older state"):
            page(cursor, generation="g2")
        with self.assertRaisesRegex(ToolError, "older state"):
            page("junk")

    def test_new_documents_have_closed_schemas_and_never_replace_an_old_version(self):
        for name in records.DOCUMENTS:
            self.assertEqual(VERSIONS[name], (1,))
            self.assertIs(FIELDS[name], records.DOCUMENTS[name])
        for (name, version) in records.LATER:
            self.assertGreater(version, 1)
            self.assertNotIn(name, records.DOCUMENTS)
        for name in FIELDS:
            for version in VERSIONS[name]:
                with self.subTest(document=name, version=version):
                    self.assertFalse(schema(name, version)["additionalProperties"])

    def test_the_catalogue_stays_under_its_ceiling(self):
        size = len(json.dumps(schemas.TOOLS, ensure_ascii=False, separators=(",", ":")).encode())
        self.assertLess(size, 81920)
        for name in EDITORIAL:
            self.assertLess(len(json.dumps(schemas.TOOL_MAP[name])), 900, name)

    # Analysis jobs

    def test_an_analysis_reports_progress_to_any_process_and_ends_once(self):
        release, started = threading.Event(), threading.Event()

        def work(progress, cancelled):
            progress("decode", 3, None, file="a.mp4")
            started.set()
            release.wait(10)
            return {"units": 3}
        receipt = self.bridge.analysis_job("test analysis", work, 60, key="k")
        self.assertTrue(started.wait(5))
        with self.assertRaisesRegex(ToolError, "already running as job"):
            self.bridge.analysis_job("test analysis", work, 60, key="k")
        other = Bridge(self.bridge.home)   # another client of the same mailbox
        seen = other.job_status(receipt["job_id"])
        self.assertEqual((seen["state"], seen["progress"]), ("running", {"stage": "decode", "done": 3, "total": None, "file": "a.mp4"}))
        release.set()
        final = other.wait(receipt["job_id"], 10, 0.05)
        self.assertEqual((final["state"], final["result"]), ("completed", {"units": 3}))

    def test_a_cancelled_analysis_is_never_reported_completed(self):
        def work(progress, cancelled):
            done = 0
            while not cancelled():
                done += 1
                time.sleep(0.01)
            return {"units": done}
        job = self.bridge.analysis_job("endless", work, 60)["job_id"]
        self.assertEqual(Bridge(self.bridge.home).cancel_analysis(job)["state"], "cancel_requested")
        final = self.bridge.wait(job, 10, 0.05)
        self.assertEqual((final["state"], final["cancelled"]), ("failed", True))
        self.assertGreater(final["result"]["units"], 0)
        with self.assertRaisesRegex(ToolError, "Only a running analysis"):
            self.bridge.cancel_analysis(job)

    def test_at_most_two_analyses_at_once_and_a_failure_keeps_its_words(self):
        release = threading.Event()
        jobs = [self.bridge.analysis_job(f"a{n}", lambda progress, cancelled: release.wait(10) and {}, 60, key=str(n))["job_id"] for n in range(2)]
        with self.assertRaisesRegex(ToolError, "already running"):
            self.bridge.analysis_job("third", lambda progress, cancelled: {}, 60)
        release.set()
        for job in jobs:
            self.bridge.wait(job, 10, 0.05)

        def broken(progress, cancelled):
            raise ToolError("The source vanished.")
        failed = self.bridge.wait(self.bridge.analysis_job("broken", broken, 60)["job_id"], 10, 0.05)
        self.assertEqual((failed["state"], failed["error"]), ("failed", "The source vanished."))

    def test_describing_a_tool_makes_no_mailbox(self):
        result = subprocess.run([sys.executable, "-m", "cutbridge", "--home", str(self.root / "nowhere"), "--describe", "cutbridge_index", "cutbridge_index.scan"],
                                capture_output=True, text=True, cwd=ROOT, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(json.loads(result.stdout)["tools"]), 2)
        self.assertFalse((self.root / "nowhere").exists())


if __name__ == "__main__":
    unittest.main()
