"""Offline discovery (--list-tools, --describe): the table cannot drift from the validator. No VEGAS, no mailbox."""

import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from cutbridge import discovery
from cutbridge.discovery import DETAILS, FOLDER, JOB, PT, REV, SRC, describe, describe_one, list_tools
from cutbridge.schemas import BATCH_ACTIONS, OUTPUT_FIELDS, TOOL_MAP, ToolError, full_schema, validate_tool

ROOT = Path(__file__).resolve().parents[1]
DIRECTORY_KEYS = ("workspace", "directory", "output_dir")


def materialize(name, value, root):
    """A copy of value with the example folder moved under root. Every input path it names is created as a file,
    every output path gets its folder, and every folder argument exists: what a real call would find."""
    named = []

    def swap(item, key=""):
        if isinstance(item, dict):
            return {child: swap(part, child) for child, part in item.items()}
        if isinstance(item, list):
            return [swap(part, key) for part in item]
        if isinstance(item, str) and item.startswith(FOLDER):
            path = str(root / "Media") + item[len(FOLDER):].replace("\\", os.sep)
            named.append((key, Path(path)))
            return path
        return item

    result = swap(copy.deepcopy(value))
    for key, path in named:
        if key in DIRECTORY_KEYS:
            path.mkdir(parents=True, exist_ok=True)
        elif key in (OUTPUT_FIELDS.get(name), "output"):
            path.parent.mkdir(parents=True, exist_ok=True)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch(exist_ok=True)
    return result


def names_in(schema, found):
    if isinstance(schema, dict):
        for key, value in schema.get("properties", {}).items():
            found.add(key)
            names_in(value, found)
        names_in(schema.get("items"), found)
    return found


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "Media").mkdir()

    def test_every_tool_has_an_entry_and_no_other(self):
        self.assertEqual(set(DETAILS), set(TOOL_MAP))
        self.assertEqual(len(TOOL_MAP), 63)  # 62 in the brief; cutbridge_quality_check makes 63

    def test_every_example_passes_the_validator(self):
        for name in TOOL_MAP:
            with self.subTest(tool=name):
                validate_tool(name, materialize(name, DETAILS[name]["example"], self.root / name))

    def test_every_batch_step_passes_as_a_step_of_vegas_batch(self):
        for action in BATCH_ACTIONS:
            name = f"vegas_{action}"
            with self.subTest(action=action):
                entry = describe_one(name)
                step = materialize(name, entry["batch_step"], self.root / name)
                self.assertEqual(step["action"], action)
                self.assertNotIn("project_token", step)
                self.assertNotIn("event_index", step)
                validate_tool("vegas_batch", {"steps": [step], "project_token": PT, "expected_revision": REV})

    def test_units_name_fields_the_tool_has(self):
        for name in TOOL_MAP:
            with self.subTest(tool=name):
                known = names_in(full_schema(name), set())
                self.assertLessEqual(set(DETAILS[name]["units"]), known)

    def test_refusals_the_conditions_describe_are_really_refused(self):
        cases = [
            ("vegas_split_event", {"position": 2.0}),
            ("vegas_ripple", {"start": 1, "delta": 1, "close_gap": True, "expected_revision": REV}),
            ("vegas_batch", {"steps": [{"action": "delete_event", "event_id": "5"}], "dry_run": True, "expected_revision": REV}),
            ("vegas_batch", {"steps": [{"action": "delete_event", "event_index": 0, "track_index": 0}], "project_token": PT, "expected_revision": REV}),
            ("vegas_batch", {"steps": [{"action": "delete_event", "event_id": "$0.0"}], "project_token": PT, "expected_revision": REV}),
            ("vegas_batch", {"steps": [{"action": "nope"}], "project_token": PT, "expected_revision": REV}),
            ("vegas_set_audio", {"track_index": 1, "volume_db": -6}),
            ("vegas_set_audio", {"track_index": 1, "volume_db": -6, "envelope": [{"time": 0, "volume_db": -6}],
                                 "duck": {"speech": [{"start": 0, "end": 1}]}, "expected_revision": REV}),
            ("vegas_get_project", {"summary": True, "offset": 5}),
            ("vegas_set_effect", {"event_id": "5", "plugin": "x", "preset": "p"}),
            ("vegas_add_generated", {"kind": "solid", "start": 0, "duration": 1, "text": "x"}),
            ("vegas_list_effects", {"event_id": "5", "track_index": 0}),
            ("vegas_set_event_motion", {"event_id": "5", "keyframes": [{"time": 1, "x": 0, "y": 0, "width": 1, "height": 1}]}),
            ("vegas_set_markers", {}),
            ("vegas_set_event_velocity", {"event_id": "5", "points": [{"time": 1, "speed": 1}]}),
            ("vegas_set_track_motion", {"track_index": 0, "expected_revision": REV}),
            ("vegas_add_subtitles", {"cues": [{"start": 0, "end": 1, "text": "a"}], "srt_path": SRC}),
            ("vegas_preflight", {"renderer": "x"}),
            ("vegas_edit_event", {"event_id": "5", "fade_in": 2, "duration": 1}),
            ("vegas_add_clips", {"clips": [{"path": SRC, "start": 0, "duration": 1, "fade_in": 2}]}),
            ("cutbridge_report_session", {}),
            ("cutbridge_detect", {"path": SRC, "kind": "transients", "min_duration": 1}),
            ("cutbridge_fx_preview", {"source": SRC, "start": 0, "chain": [{"effect": "x"}], "output": "clip", "columns": 3}),
            ("cutbridge_beat_grid", {"path": SRC, "bpm_min": 150, "bpm_max": 100}),
            ("cutbridge_evidence", {"kind": "diff", "path": SRC, "at": [1, 2], "beside": {"path": SRC, "start_frame": 0}}),
            ("cutbridge_quality_check", {"path": SRC, "preflight_job_id": JOB}),
            ("cutbridge_profile", {"path": SRC, "region_start": 1.0}),
            ("cutbridge_download_asset", {"url": "https://example.com/x.exe", "destination": FOLDER + "\\x.exe", "source": "s",
                                          "author": "a", "license": "l", "credits": "c"}),
            ("cutbridge_interpolate", {"path": SRC, "output": SRC, "factor": 2}),
            ("cutbridge_contact_sheet", {"path": SRC, "fps": 2, "count": 4}),
            ("cutbridge_master_audio", {"path": SRC, "output": SRC}),
            ("cutbridge_check_render", {"path": SRC, "expect": {"allowed_black": [{"start": 2, "end": 1}]}}),
        ]
        for name, arguments in cases:
            with self.subTest(tool=name, arguments=sorted(arguments)):
                prepared = materialize(name, arguments, self.root / name)
                with self.assertRaises(ToolError):
                    validate_tool(name, prepared)

    def test_a_valid_split_is_not_refused(self):
        validate_tool("vegas_split_event", {"event_id": "5", "position": 2})

    def test_list_tools_returns_names_only(self):
        listed = list_tools()
        self.assertEqual(set(listed), {"tools", "count"})
        self.assertEqual(listed["count"], len(TOOL_MAP))
        self.assertIn("vegas_split_event", list_tools("SPLIT")["tools"])
        self.assertIn("cutbridge_status", list_tools("connector")["tools"], "the text is also matched in descriptions")
        self.assertEqual(list_tools("no-such-words-here"), {"tools": [], "count": 0})

    def test_unicode_filter_is_safe(self):
        self.assertEqual(list_tools("médias")["count"], 0)

    def test_describe_entries_have_the_fields_an_agent_needs(self):
        entry = describe(["vegas_get_project"])["tools"][0]
        for key in ("name", "description", "runs", "read_only", "destructive", "input_schema", "conditions", "effects", "recovery", "example"):
            self.assertIn(key, entry)
        self.assertEqual(entry["runs"], "vegas_job")
        self.assertEqual(describe(["cutbridge_status"])["tools"][0]["runs"], "local")
        self.assertEqual(describe(["cutbridge_download_asset"])["tools"][0]["runs"], "local_job")
        self.assertEqual(describe(["cutbridge_report_session"])["tools"][0]["runs"], "session")
        self.assertEqual(describe(["vegas_cancel_render"])["tools"][0]["runs"], "local")

    def test_every_entry_carries_an_example_even_for_a_tool_without_arguments(self):
        for name in TOOL_MAP:
            with self.subTest(tool=name):
                self.assertIn("example", describe_one(name))
        self.assertEqual(describe_one("cutbridge_status")["example"], {})

    def test_batch_documents_references_limits_and_the_preview_sequence(self):
        batch = describe(["vegas_batch"])["tools"][0]["batch"]
        self.assertEqual(batch["actions"], list(BATCH_ACTIONS))
        for word in ("$S.N", "add_clips", "split_event", "dry_run", "preview_id", "64", "262144", "rollback"):
            self.assertIn(word, json.dumps(batch))

    def test_unknown_name_is_refused_with_close_names(self):
        with self.assertRaises(ToolError) as caught:
            describe(["vegas_spilt_event"])
        self.assertIn("vegas_split_event", str(caught.exception))

    def test_entries_stay_small(self):
        sizes = {name: len(json.dumps(describe_one(name), ensure_ascii=True, separators=(",", ":"))) for name in TOOL_MAP}
        self.assertLess(max(sizes.values()), 12000, sizes)

    def test_documents_named_by_the_table_exist(self):
        for name, detail in DETAILS.items():
            if detail.get("docs"):
                with self.subTest(tool=name):
                    self.assertTrue((ROOT / detail["docs"]).is_file(), detail["docs"])

    def test_importing_discovery_does_not_load_the_bridge(self):
        code = "import sys, cutbridge.discovery; print('cutbridge.bridge' in sys.modules, 'cutbridge.server' in sys.modules)"
        result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=self.root,
                                env={**os.environ, "PYTHONPATH": str(ROOT)}, timeout=60)
        self.assertEqual(result.stdout.split(), ["False", "False"], result.stderr)


if __name__ == "__main__":
    unittest.main()
