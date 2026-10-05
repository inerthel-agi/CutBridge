import json
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

from cutbridge import schemas
from cutbridge.schemas import TOOL_MAP, TOOLS, ToolError, download_suffix_error, validate_tool

ROOT = Path(__file__).resolve().parents[1]
REV = "0123456789abcdef"


class SchemaTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dir = Path(self.temp.name)
        self.clip = self.dir / "clip.mp4"
        self.clip.write_bytes(b"x")

    # SEC-03: the shape is judged on the string, before any filesystem call.
    def test_unc_and_device_paths_are_refused_before_any_filesystem_call(self):
        refused = [r"\\host\share\a.mp4", "//host/share/a.mp4", r"\\?\C:\x\a.mp4", r"\\?\UNC\host\share\a.mp4",
                   r"\\.\pipe\x", "//?/C:/x/a.mp4", r"\\host@8080\share\a.mp4", r"\\host@SSL\share\a.mp4",
                   r"\\nas\DavWWWRoot\a.mp4", r"\\host", r"\\\share\a.mp4", "C:rel.mp4", "relative.mp4", "/d/Media/a.mp4"]
        with patch.dict(os.environ, {"CUTBRIDGE_UNC_HOSTS": ""}), \
                patch.object(Path, "is_file", side_effect=AssertionError("touched the filesystem")), \
                patch.object(Path, "is_dir", side_effect=AssertionError("touched the filesystem")), \
                patch.object(Path, "exists", side_effect=AssertionError("touched the filesystem")):
            for path in refused:
                for name, arguments in (("vegas_probe_media", {"paths": [path]}), ("cutbridge_list_media", {"directory": path}),
                                        ("vegas_save_project", {"path": path + ".veg"})):
                    with self.subTest(path=path, tool=name), self.assertRaises(ToolError):
                        validate_tool(name, arguments)

    def test_local_drive_path_is_accepted(self):
        validate_tool("vegas_probe_media", {"paths": [str(self.clip)]})

    def test_unc_allowlist_admits_only_listed_hosts(self):
        with patch.dict(os.environ, {"CUTBRIDGE_UNC_HOSTS": "nas, Backup"}):
            schemas.check_path_text(r"\\NAS\media\a.mp4")
            schemas.check_path_text("//backup/share/a.mp4")
            for path in (r"\\evil\media\a.mp4", r"\\nas@8080\media\a.mp4", r"\\nas\DavWWWRoot\a.mp4", r"\\?\UNC\nas\media\a.mp4"):
                with self.subTest(path=path), self.assertRaises(ToolError):
                    schemas.check_path_text(path)

    # SEC-01
    def test_download_suffix_allowlist(self):
        for name in ("a.mp4", "A.MP3", "b.srt", "c.cube", "d.OTF", "e.vtt", "f.ttf", r"C:\x\clip.webm"):
            self.assertIsNone(download_suffix_error(name), name)
        for name in ("x.cmd", "x.bat", "x.dll", "x.exe", "x.pth", "x.lnk", "x.ps1", "x.json", "x.zip", "noext", "a.mp3:evil.dll",
                     "x.cutbridge.json", ".cutbridge.json", "NUL.mp4", "x.mp4.", "x.dll ", "x.vbs"):
            self.assertTrue(download_suffix_error(name), name)

    def test_download_destination_is_checked_by_validate_tool(self):
        arguments = {"url": "https://example.com/a", "source": "s", "author": "a", "license": "l", "credits": "c"}
        validate_tool("cutbridge_download_asset", {**arguments, "destination": str(self.dir / "ok.mp4")})
        for name in ("run.cmd", "x.dll", "x.pth", "noext", "a.mp3:evil.dll"):
            with self.subTest(name=name), self.assertRaises(ToolError):
                validate_tool("cutbridge_download_asset", {**arguments, "destination": str(self.dir / name)})

    # SEC-06
    def test_output_root_is_optional_and_confines_outputs_even_with_overwrite(self):
        inside, outside = self.dir / "out", self.dir / "elsewhere"
        inside.mkdir()
        outside.mkdir()
        existing = outside / "keep.veg"
        existing.write_bytes(b"keep")
        with patch.dict(os.environ, {"CUTBRIDGE_OUTPUT_ROOT": str(inside)}):
            validate_tool("vegas_save_project", {"path": str(inside / "new.veg")})
            for overwrite in (False, True):
                with self.assertRaises(ToolError):
                    validate_tool("vegas_save_project", {"path": str(existing), "overwrite": overwrite})
            with self.assertRaises(ToolError):  # a sibling that merely shares the prefix
                sibling = self.dir / "out-evil"
                sibling.mkdir()
                validate_tool("vegas_save_project", {"path": str(sibling / "x.veg")})
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CUTBRIDGE_OUTPUT_ROOT", None)
            validate_tool("vegas_save_project", {"path": str(existing), "overwrite": True})

    # PROTO-01/02/03
    def test_schema_descriptions_name_the_index_spaces_defaults_and_fades(self):
        clip = TOOL_MAP["vegas_add_clips"]["inputSchema"]["properties"]["clips"]["items"]["properties"]
        self.assertIn("among", clip["video_track"]["description"])
        self.assertIn("among", clip["audio_track"]["description"])
        self.assertIn("absolute", TOOL_MAP["vegas_set_audio"]["inputSchema"]["properties"]["track_index"]["description"].lower())
        self.assertIn("absolute", schemas.EVENT["track_index"]["description"].lower())
        self.assertIn("video and audio", clip["fade_in"]["description"])
        self.assertIn("video and audio", clip["fade_out"]["description"])
        listing = TOOL_MAP["vegas_list_effects"]["description"]
        for promise in ("current value", "OFX", "choices"):  # the connector returns parameters: null here
            self.assertNotIn(promise, listing)
        source = (ROOT / "vegas" / "Actions.cs").read_text("utf-8")
        fallback = re.search(r'"include_audio",\s*(true|false)', source).group(1) == "true"
        self.assertIs(clip["include_audio"]["default"], fallback)

    # PROTO-06
    def test_python_bounds_stay_inside_the_connector_literal_bounds(self):
        source = (ROOT / "vegas" / "Actions.cs").read_text("utf-8") + (ROOT / "vegas" / "Protocol.cs").read_text("utf-8")
        connector = {}
        for name, low, high in re.findall(r'Protocol\.Number\(\w+, "(\w+)", ([-\d.]+), ([-\d.]+)\)', source):
            connector.setdefault(name, []).append((float(low), float(high)))
        for name in ("start", "end", "offset", "fade_in", "fade_out", "position"):
            connector.setdefault(name, []).append((0.0, 2592000.0))  # Protocol.Seconds / Number(…, 0, 2592000)

        def walk(schema, found):
            if isinstance(schema, dict):
                for key, value in schema.get("properties", {}).items():
                    if value.get("type") == "number" and "maximum" in value:
                        found.append((key, value))
                    walk(value, found)
                walk(schema.get("items"), found)
            return found

        checked = 0
        for entry in TOOLS:
            for name, schema in walk(entry["inputSchema"], []):
                if name not in connector:
                    continue
                checked += 1
                low = schema.get("minimum", -float("inf"))
                fits = [c for c in connector[name] if schema["maximum"] <= c[1] and (low >= c[0] or "exclusiveMinimum" in schema)]
                self.assertTrue(fits, f"{entry['name']}.{name} {low}..{schema['maximum']} exceeds connector bounds {connector[name]}")
        self.assertGreater(checked, 5)

    def test_integral_floats_become_ints_and_other_numbers_are_refused(self):
        arguments = validate_tool("vegas_set_project", {"width": 1920.0, "fps": 29.97})
        self.assertIsInstance(arguments["width"], int)
        self.assertEqual(arguments["fps"], 29.97)
        arguments = validate_tool("cutbridge_contact_sheet", {"path": str(self.clip), "count": 4.0, "columns": 2.0, "tile_width": 320.0})
        self.assertTrue(all(type(arguments[key]) is int for key in ("count", "columns", "tile_width")))
        for bad in (2.5, 1e300, float("nan")):
            with self.subTest(bad=bad), self.assertRaises(ToolError):
                validate_tool("vegas_set_project", {"width": bad})

    def test_connector_bounds_are_enforced_before_queueing(self):
        motion = {"event_id": "1", "keyframes": [{"time": 0, "x": 0, "y": 0, "width": 100, "height": 100}]}
        validate_tool("vegas_set_event_motion", motion)
        refused = [("vegas_set_event_motion", {**motion, "keyframes": [{**motion["keyframes"][0], "width": 0}]}),
                   ("vegas_set_event_motion", {**motion, "keyframes": [{**motion["keyframes"][0], "height": 100001}]}),
                   ("vegas_set_transition", {"event_id": "1", "side": "in", "plugin": "F", "duration": 3601}),
                   ("vegas_set_transition", {"event_id": "1", "side": "in", "plugin": "F", "duration": 0.0005}),
                   ("vegas_split_event", {"event_id": "1", "position": 2592001}),
                   ("vegas_split_event", {"event_id": str(2**63), "position": 1}),
                   ("vegas_set_project", {"project_token": "a" * 32})]
        for name, arguments in refused:
            with self.subTest(name=name), self.assertRaises(ToolError):
                validate_tool(name, arguments)
        validate_tool("vegas_set_transition", {"event_id": "1", "side": "in", "plugin": "F", "duration": 3600})

    # PROTO-09
    def test_tool_annotations(self):
        frozen = {"cutbridge_status", "cutbridge_job_status", "cutbridge_list_media", "vegas_get_project",
                  "vegas_list_renderers", "vegas_list_effects"}
        mutating = {"vegas_add_clips", "vegas_edit_event", "vegas_split_event", "vegas_delete_event", "vegas_set_audio",
                    "vegas_set_event_speed", "vegas_set_event_motion", "vegas_add_effect", "vegas_remove_effect",
                    "vegas_set_transition", "vegas_undo_last", "vegas_save_project", "vegas_render", "vegas_cancel_render",
                    "vegas_set_project", "vegas_probe_media", "cutbridge_download_asset", "cutbridge_report_session"}
        read_only = {entry["name"] for entry in TOOLS if entry["annotations"]["readOnlyHint"]}
        self.assertEqual(read_only, frozen)
        self.assertFalse(read_only & mutating)
        self.assertEqual({entry["name"] for entry in TOOLS if entry["annotations"].get("destructiveHint")},
                         {"vegas_delete_event", "vegas_undo_last", "vegas_render", "vegas_save_project", "vegas_cancel_render"})
        for entry in TOOLS:
            if entry["annotations"]["readOnlyHint"]:
                self.assertNotIn("destructiveHint", entry["annotations"])
            self.assertEqual(entry["annotations"]["openWorldHint"], entry["name"] == "cutbridge_download_asset")

    # PROTO-11
    def test_index_only_targeting_needs_expected_revision(self):
        table = [("vegas_edit_event", {"mute": True}), ("vegas_split_event", {"position": 1}), ("vegas_delete_event", {}),
                 ("vegas_set_event_speed", {"rate": 2}), ("vegas_set_event_motion", {"keyframes": [{"time": 0, "x": 0, "y": 0, "width": 1, "height": 1}]}),
                 ("vegas_add_effect", {"plugin": "X"}), ("vegas_remove_effect", {"index": 0, "plugin": "X"}),
                 ("vegas_set_transition", {"side": "in", "plugin": "X", "duration": 1})]
        for name, extra in table:
            with self.subTest(name=name):
                validate_tool(name, {"event_id": "5", **extra})  # stable ID: no guard needed
                validate_tool(name, {"track_index": 0, "event_index": 1, "expected_revision": REV, **extra})
                with self.assertRaises(ToolError):
                    validate_tool(name, {"track_index": 0, "event_index": 1, **extra})
        for name, extra in (("vegas_add_effect", {"plugin": "X"}), ("vegas_remove_effect", {"index": 0, "plugin": "X"}),
                            ("vegas_set_audio", {"volume_db": -3})):
            with self.subTest(name=name, target="track"):
                validate_tool(name, {"track_index": 2, "expected_revision": REV, **extra})
                with self.assertRaises(ToolError):
                    validate_tool(name, {"track_index": 2, **extra})

    # UX-06
    def test_messages_name_the_argument_the_bound_and_the_value(self):
        cases = [("vegas_set_event_speed", {"event_id": "1", "rate": 9}, ("rate", "4", "9")),
                 ("vegas_set_event_speed", {"event_id": "1", "rate": 0.01}, ("rate", "0.1", "0.01")),
                 ("vegas_get_project", {"limit": 501}, ("limit", "500", "501")),
                 ("vegas_split_event", {"event_id": "1", "position": -1}, ("position", "-1")),
                 ("vegas_probe_media", {"paths": []}, ("paths", "0 items", "1..100")),
                 ("vegas_set_transition", {"event_id": "1", "side": "up", "plugin": "F", "duration": 1}, ("side", "'up'")),
                 ("vegas_get_project", {"project_token": "xyz"}, ("project_token", "'xyz'")),
                 ("vegas_probe_media", {"paths": [str(self.clip), "D:/nope/missing.mp4"]}, ("paths[1]",)),
                 ("vegas_probe_media", {"paths": ["/d/Media/clip.mp4"]}, ("paths", "drive-letter")),
                 ("vegas_add_clips", {"clips": [{"path": str(self.clip), "start": 0, "duration": 1, "fade_in": 2}]}, ("clips[0]", "fade_in", "2", "duration"))]
        for name, arguments, fragments in cases:
            with self.subTest(name=name, arguments=arguments):
                with self.assertRaises(ToolError) as caught:
                    validate_tool(name, arguments)
                for fragment in fragments:
                    self.assertIn(fragment, str(caught.exception))

    def test_output_messages_separate_directory_from_existing_file(self):
        folder = self.dir / "folder.veg"
        folder.mkdir()
        existing = self.dir / "there.veg"
        existing.write_bytes(b"x")
        with self.assertRaises(ToolError) as as_dir:
            validate_tool("vegas_save_project", {"path": str(folder), "overwrite": True})
        self.assertIn("directory", str(as_dir.exception))
        with self.assertRaises(ToolError) as exists:
            validate_tool("vegas_save_project", {"path": str(existing)})
        self.assertIn("overwrite=true", str(exists.exception))

    # TEST-03: render and motion validation
    def test_render_and_motion_validation(self):
        target = self.dir / "out.mp4"
        render = {"path": str(target), "renderer": "R", "template": "T"}
        validate_tool("vegas_render", render)
        target.write_bytes(b"old")
        with self.assertRaises(ToolError):
            validate_tool("vegas_render", render)
        validate_tool("vegas_render", {**render, "overwrite": True})
        for path in ("out.mp4", str(self.dir / "missing" / "out.mp4")):
            with self.subTest(path=path), self.assertRaises(ToolError):
                validate_tool("vegas_render", {**render, "path": path})
        key = {"time": 0, "x": 0, "y": 0, "width": 10, "height": 10}
        for keyframes in ([{**key, "time": 1}], [key, {**key, "time": 2}, {**key, "time": 1}], [key, key], [{**key, "width": 0}]):
            with self.subTest(keyframes=keyframes), self.assertRaises(ToolError):
                validate_tool("vegas_set_event_motion", {"event_id": "1", "keyframes": keyframes})
        with self.assertRaises(ToolError):
            validate_tool("vegas_edit_event", {"event_id": "1", "duration": 1, "fade_out": 1.5})

    # PROTO-15
    def test_tool_list_stays_within_its_size_budget(self):
        # Measured 26.1 KB with annotations; every tools/list turn pays for this in client context.
        self.assertLess(len(json.dumps(TOOLS, separators=(",", ":"))), 27000)


if __name__ == "__main__":
    unittest.main()
