import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from cutbridge import schemas
from cutbridge.schemas import FX_CHAIN, PARAMETER, TOOL_MAP, TOOLS, ToolError, download_suffix_error, validate_tool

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

    def outputs(self, folder):
        """One call per tool that writes, into `folder`."""
        clip, download = str(self.clip), {"url": "https://example.com/a", "source": "s", "author": "a", "license": "l", "credits": "c"}
        return [("vegas_save_project", {"path": str(folder / "a.veg")}),
                ("vegas_render", {"path": str(folder / "a.mp4"), "renderer": "r", "template": "t"}),
                ("cutbridge_download_asset", {**download, "destination": str(folder / "a.mp3")}),
                ("cutbridge_interpolate", {"path": clip, "output": str(folder / "i.mp4"), "factor": 2}),
                ("cutbridge_master_audio", {"path": clip, "output": str(folder / "m.mp4")}),
                ("cutbridge_contact_sheet", {"path": clip, "output": str(folder / "c.jpg")}),
                ("cutbridge_frame_sheet", {"items": [{"path": clip, "time": 0}], "output": str(folder / "f.jpg")}),
                ("cutbridge_fx_bake", {"output_dir": str(folder), "bakes": [{"source": clip, "start": 0, "frames": 1, "chain": [{"effect": "identity"}]}]})]

    def test_every_output_in_the_cutbridge_folder_is_refused_unless_the_user_names_a_subfolder(self):
        repo = self.dir / "CutBridge"
        work, media = repo / "work", self.dir / "edit"
        for folder in (work, media):
            folder.mkdir(parents=True)
        source = work / "rush.mp4"
        source.write_bytes(b"x")
        self.assertEqual({name for name, _ in self.outputs(work)}, set(schemas.OUTPUT_FIELDS), "every tool with an output is covered")
        with patch.dict(os.environ), patch.object(schemas, "SERVER_ROOT", repo):
            os.environ.pop("CUTBRIDGE_OUTPUT_ROOT", None)
            for name, arguments in self.outputs(work) + [("vegas_generate_proxies", {"paths": [str(source)]})]:
                with self.subTest(name=name), self.assertRaisesRegex(ToolError, "inside the CutBridge folder"):
                    validate_tool(name, arguments)
            with self.assertRaisesRegex(ToolError, "inside the CutBridge folder"):   # overwriting changes nothing
                (work / "old.veg").write_bytes(b"x")
                validate_tool("vegas_save_project", {"path": str(work / "old.veg"), "overwrite": True})
            for name, arguments in self.outputs(media):
                with self.subTest(name=name, folder="edit"):
                    validate_tool(name, arguments)
            validate_tool("vegas_add_clips", {"clips": [{"path": str(source), "start": 0, "duration": 1}]})   # reading stays allowed
            os.environ["CUTBRIDGE_OUTPUT_ROOT"] = str(work)
            for name, arguments in self.outputs(work) + [("vegas_generate_proxies", {"paths": [str(source)]})]:
                with self.subTest(name=name, root="work"):
                    validate_tool(name, arguments)
            with self.assertRaisesRegex(ToolError, "inside the CutBridge folder"):   # the exception covers that subfolder only
                validate_tool("vegas_save_project", {"path": str(repo / "a.veg")})
            os.environ["CUTBRIDGE_OUTPUT_ROOT"] = str(repo)
            with self.assertRaisesRegex(ToolError, "inside the CutBridge folder"):
                validate_tool("vegas_save_project", {"path": str(work / "a.veg")})

    def test_a_link_into_the_cutbridge_folder_does_not_get_around_the_refusal(self):
        repo, link = self.dir / "CutBridge", self.dir / "exports-link"
        repo.mkdir()
        try:
            if os.name == "nt":
                subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(repo)], check=True, capture_output=True)
            else:
                os.symlink(repo, link)
        except (OSError, subprocess.CalledProcessError):
            self.skipTest("cannot create a link or junction here")
        with patch.dict(os.environ), patch.object(schemas, "SERVER_ROOT", repo), self.assertRaisesRegex(ToolError, "inside the CutBridge folder"):
            os.environ.pop("CUTBRIDGE_OUTPUT_ROOT", None)
            validate_tool("vegas_save_project", {"path": str(link / "a.veg")})

    def test_a_missing_project_folder_is_created_by_the_call_not_by_validation(self):
        with patch.dict(os.environ):
            os.environ.pop("CUTBRIDGE_OUTPUT_ROOT", None)
            for name, arguments in self.outputs(self.dir / "edit" / "exports"):
                with self.subTest(name=name), self.assertRaisesRegex(ToolError, "does not exist"):   # the project's own folder is missing
                    validate_tool(name, arguments)
            for index, (name, _) in enumerate(self.outputs(self.dir)):
                project = self.dir / f"edit{index}"
                project.mkdir()
                with self.subTest(name=name):
                    arguments = dict(self.outputs(project / "exports"))[name]
                    normalized = validate_tool(name, arguments)
                    self.assertFalse((project / "exports").exists())
                    schemas.create_project_folder(name, normalized)
                    self.assertTrue((project / "exports").is_dir())
                    with self.assertRaisesRegex(ToolError, "does not exist"):   # any other name is not created
                        validate_tool(name, dict(self.outputs(project / "renders"))[name])
            blocked = self.dir / "file-exports"
            blocked.mkdir()
            (blocked / "exports").write_bytes(b"not a directory")
            for name, arguments in self.outputs(blocked / "exports"):
                with self.subTest(name=name, blocked=True), self.assertRaisesRegex(ToolError, "does not exist"):
                    validate_tool(name, arguments)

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
        source = (ROOT / "vegas" / "StepRules.cs").read_text("utf-8")
        fallback = re.search(r'"include_audio",\s*(true|false)', source).group(1) == "true"
        self.assertIs(clip["include_audio"]["default"], fallback)

    # PROTO-06
    def test_python_bounds_stay_inside_the_connector_literal_bounds(self):
        source = "".join((ROOT / "vegas" / name).read_text("utf-8") for name in ("Actions.cs", "Protocol.cs", "StepRules.cs"))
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

    def test_variants_grid_and_transients_are_validated(self):
        clip = str(self.clip)
        preview = {"source": clip, "start": 0, "chain": [{"effect": "film_grain"}], "variants": [{"level": "0"}, {"params": {"amount": 0.1}}]}
        validate_tool("cutbridge_fx_preview", preview)
        validate_tool("cutbridge_frame_stats", {"path": clip, "times": [0], "grid": [5, 3]})
        validate_tool("cutbridge_detect", {"path": clip, "kind": "transients", "threshold": 40})
        for name, arguments, reason in (
                ("cutbridge_fx_preview", {**preview, "variants": [{"level": "0"}]}, "1 items"),
                ("cutbridge_fx_preview", {**preview, "variants": [{"level": "0"}, {"effect": "identity"}]}, r"variants\[1\] has unexpected"),
                ("cutbridge_fx_preview", {**preview, "output": "clip"}, "variants compares strips"),
                ("cutbridge_frame_stats", {"path": clip, "times": [0], "grid": [5]}, "1 items"),
                ("cutbridge_frame_stats", {"path": clip, "times": [0], "grid": [0, 3]}, "at least 1"),
                ("cutbridge_detect", {"path": clip, "kind": "transients", "min_duration": 1}, "kind transients takes"),
                ("cutbridge_detect", {"path": clip, "kind": "transients", "threshold": -3}, "kind transients takes")):
            with self.subTest(arguments=arguments), self.assertRaisesRegex(ToolError, reason):
                validate_tool(name, arguments)

    def batch(self, *steps):
        return validate_tool("vegas_batch", {"steps": list(steps), "expected_revision": REV})["steps"]

    def test_batch_steps_follow_the_rules_of_their_own_tool(self):
        clip = {"path": str(self.clip), "start": 0, "duration": 4.0}
        steps = [{"action": "add_clips", "clips": [clip, clip]}, {"action": "split_event", "event_id": "$0.0", "position": 2},
                 {"action": "edit_event", "event_id": "$1.0", "fade_in": 0.5}, {"action": "set_audio", "track_index": 1, "volume_db": -3},
                 {"action": "replace_media", "items": [{"event_id": "$0.1", "path": str(self.clip)}, {"event_id": "12", "path": str(self.clip)}]}]
        before = json.loads(json.dumps(steps))
        self.assertEqual(self.batch(*steps), before)   # references kept, guards not added to a step
        self.assertEqual(steps, before)
        edit = {"action": "edit_event", "event_id": "5", "fade_in": 0.5}
        for step, reason in (({**edit, "action": "render"}, "action must be one of"), ({**edit, "action": None}, "action must be one of"),
                             ({"action": "set_project", "width": 1920}, "action must be one of"), ({**edit, "expected_revision": REV}, "belong to the batch"),
                             ({"action": "edit_event", "track_index": 0, "event_index": 1, "mute": True}, "event indices"),
                             ({**edit, "event_id": "$1.0"}, "earlier step"), ({**edit, "event_id": "$2.0"}, "earlier step"), ({**edit, "event_id": "$0"}, "earlier step"),
                             ({**edit, "duration": 0.2}, r"steps\[1\] \(edit_event\): .*fade_in"), ({**edit, "speed": 2}, "unexpected fields"),
                             ({"action": "replace_media", "items": [{"event_id": "$0.0", "path": str(self.clip)}] * 2}, "an event twice"),
                             ({"action": "replace_media", "items": 3}, "must be an array"), ({"action": "replace_media", "items": [3]}, "must be an object")):
            with self.subTest(step=step), self.assertRaisesRegex(ToolError, reason):
                self.batch({"action": "add_clips", "clips": [clip]}, step)
        with self.assertRaisesRegex(ToolError, "earlier step"):   # an edit makes no event
            self.batch(edit, {**edit, "event_id": "$0.0"})
        with self.assertRaisesRegex(ToolError, "expected_revision is required"):
            validate_tool("vegas_batch", {"steps": [edit]})
        tools = {name.removeprefix("vegas_") for name in TOOL_MAP if name.startswith("vegas_")}
        self.assertLessEqual(set(schemas.BATCH_ACTIONS), tools)

    def test_ripple_and_duck_are_validated(self):
        for arguments in ({"delta": -1.5}, {"close_gap": True, "track_indices": [0, 1]}):
            validate_tool("vegas_ripple", {"start": 3, "expected_revision": REV, **arguments})
        for arguments in ({}, {"delta": 0}, {"delta": 1, "close_gap": True}, {"close_gap": False}):
            with self.subTest(arguments=arguments), self.assertRaisesRegex(ToolError, "delta .* or close_gap"):
                validate_tool("vegas_ripple", {"start": 3, "expected_revision": REV, **arguments})
        audio = {"track_index": 2, "expected_revision": REV}
        speech = [{"start": 1, "end": 2, "text": "Hello"}]
        validate_tool("vegas_set_audio", {**audio, "duck": {"speech": speech, "shift": -4.5}})
        for duck, reason in (({}, "speech is required"), ({"speech": []}, "0 items"), ({"speech": speech, "depth_db": 3}, "at most -1"),
                             ({"speech": speech, "ratio": 2}, "unexpected fields")):
            with self.subTest(duck=duck), self.assertRaisesRegex(ToolError, reason):
                validate_tool("vegas_set_audio", {**audio, "duck": duck})
        with self.assertRaisesRegex(ToolError, "not both"):
            validate_tool("vegas_set_audio", {**audio, "duck": {"speech": speech}, "envelope": [{"time": 0, "volume_db": 0}]})

    # PROTO-09
    def test_tool_annotations(self):
        frozen = {"cutbridge_status", "cutbridge_job_status", "cutbridge_list_media", "vegas_get_project",
                  "vegas_list_renderers", "vegas_list_effects"}
        mutating = {"vegas_add_clips", "vegas_edit_event", "vegas_split_event", "vegas_delete_event", "vegas_set_audio",
                    "vegas_set_event_speed", "vegas_set_event_motion", "vegas_add_effect", "vegas_remove_effect",
                    "vegas_set_transition", "vegas_undo_last", "vegas_save_project", "vegas_render", "vegas_cancel_render",
                    "vegas_set_project", "vegas_probe_media", "cutbridge_download_asset", "cutbridge_report_session",
                    "vegas_merge_project"}
        read_only = {entry["name"] for entry in TOOLS if entry["annotations"].get("readOnlyHint")}
        self.assertEqual(read_only, frozen)
        self.assertFalse(read_only & mutating)
        self.assertEqual({entry["name"] for entry in TOOLS if entry["annotations"].get("destructiveHint")},
                         {"vegas_delete_event", "vegas_undo_last", "vegas_render", "vegas_save_project", "vegas_cancel_render",
                          "cutbridge_master_audio", "cutbridge_interpolate", "vegas_new_project", "vegas_open_project", "cutbridge_memory"})
        for entry in TOOLS:
            # Absent means not read-only: the MCP default, not repeated in every tool.
            self.assertIn(entry["annotations"].get("readOnlyHint"), (None, True))
            if entry["annotations"].get("readOnlyHint"):
                self.assertNotIn("destructiveHint", entry["annotations"])
            self.assertEqual(entry["annotations"]["openWorldHint"], entry["name"] == "cutbridge_download_asset")

    def test_merge_project_needs_an_existing_absolute_veg(self):
        source = self.dir / "b.veg"
        source.write_bytes(b"x")
        self.assertEqual(validate_tool("vegas_merge_project", {"path": str(source)})["path"], str(source))
        for arguments in ({"path": "b.veg"}, {"path": str(self.clip)}, {"path": str(self.dir / "missing.veg")},
                          {"path": str(self.dir)}, {"path": str(source), "overwrite": True}, {}):
            with self.subTest(arguments=arguments), self.assertRaises(ToolError):
                validate_tool("vegas_merge_project", arguments)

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
        locked = self.dir / "locked.mp4"
        locked.write_bytes(b"keep")
        os.chmod(locked, stat.S_IREAD)
        self.addCleanup(os.chmod, locked, stat.S_IREAD | stat.S_IWRITE)
        render = {"path": str(locked), "renderer": "r", "template": "t", "overwrite": True}
        with self.assertRaisesRegex(ToolError, "read-only"):
            validate_tool("vegas_render", render)
        os.chmod(locked, stat.S_IREAD | stat.S_IWRITE)
        self.assertEqual(validate_tool("vegas_render", render)["path"], str(locked))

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

    def test_set_effect_and_new_flags_are_validated(self):
        token = {"expected_revision": "a" * 16}
        validate_tool("vegas_set_effect", {"event_id": "1", "index": 0, "plugin": "Brightness and Contrast", "preset": "Brighter"})
        validate_tool("vegas_set_effect", {"track_index": 3, "index": 1, "plugin": "LUT Filter", **token,
                                           "parameters": [{"name": "Path", "text": "D:/luts/film.cube"}]})
        with self.assertRaisesRegex(ToolError, "preset and/or parameters"):
            validate_tool("vegas_set_effect", {"event_id": "1", "index": 0, "plugin": "Glow"})
        with self.assertRaisesRegex(ToolError, "expected_revision"):
            validate_tool("vegas_set_effect", {"track_index": 3, "index": 0, "plugin": "Glow", "preset": "Soft"})
        with self.assertRaises(ToolError):
            validate_tool("vegas_set_effect", {"event_id": "1", "index": 0, "plugin": "Glow",
                                               "parameters": [{"name": "Size", "keyframes": [{"time": 1, "number": 1}, {"time": 1, "number": 2}]}]})
        validate_tool("vegas_add_effect", {"event_id": "1", "plugin": "Denoise", "allow_heavy": True})
        validate_tool("vegas_set_event_speed", {"event_id": "1", "rate": 0.5, "include_group": True})

    def test_set_effect_changes_an_events_generator(self):
        validate_tool("vegas_set_effect", {"event_id": "7", "generator": True, "plugin": "Titles & Text", "text": "FRAG 04"})
        validate_tool("vegas_set_effect", {"event_id": "7", "generator": True, "include_shared": True, "plugin": "Titles & Text", "text": "A",
                                           "font": "Arial", "size": 64, "parameters": [{"name": "TextColor", "color": [1, 0, 0, 1]}]})
        validate_tool("vegas_set_effect", {"track_index": 1, "event_index": 0, "expected_revision": REV, "generator": True, "plugin": "Solid Color",
                                           "parameters": [{"name": "Color", "color": [0, 0, 0, 1]}]})
        for arguments, reason in (({"event_id": "7", "plugin": "Titles & Text", "text": "A"}, "index .* or generator"),
                                  ({"event_id": "7", "index": 0, "generator": True, "plugin": "Glow", "preset": "Soft"}, "index .* or generator"),
                                  ({"track_index": 1, "expected_revision": REV, "generator": True, "plugin": "Titles & Text", "text": "A"}, "targets an event"),
                                  ({"event_id": "7", "generator": True, "plugin": "Titles & Text", "font": "Arial"}, "font and size need text"),
                                  ({"event_id": "7", "generator": True, "plugin": "Titles & Text", "size": 30, "preset": "Default"}, "font and size need text"),
                                  ({"event_id": "7", "generator": True, "plugin": "Titles & Text"}, "preset, parameters and/or text"),
                                  ({"event_id": "7", "index": 0, "plugin": "Glow", "text": "A"}, "apply to generator"),
                                  ({"event_id": "7", "index": 0, "plugin": "Glow", "preset": "Soft", "include_shared": True}, "apply to generator"),
                                  ({"event_id": "7", "generator": True, "plugin": "Titles & Text", "text": "A", "size": 501}, "at most 500")):
            with self.subTest(arguments=arguments), self.assertRaisesRegex(ToolError, reason):
                validate_tool("vegas_set_effect", arguments)

    def test_list_effects_inspects_an_event_or_a_track(self):
        token = {"project_token": "a" * 32}
        validate_tool("vegas_list_effects", {"event_id": "42", **token})
        validate_tool("vegas_list_effects", {"track_index": 2})
        validate_tool("vegas_list_effects", {"kind": "audio", "name": "Track EQ"})
        for arguments, reason in (({"event_id": "42", "track_index": 2}, "event_id or track_index"),
                                  ({"event_id": "42", "kind": "video"}, "kind and name list installed"),
                                  ({"track_index": 2, "name": "Glow"}, "kind and name list installed"),
                                  ({"event_id": "42", "expected_revision": REV}, "unexpected fields"),
                                  ({"event_index": 0, "track_index": 2}, "unexpected fields")):
            with self.subTest(arguments=arguments), self.assertRaisesRegex(ToolError, reason):
                validate_tool("vegas_list_effects", arguments)
        self.assertTrue(TOOL_MAP["vegas_list_effects"]["annotations"]["readOnlyHint"])

    def test_phase_two_tools_are_validated(self):
        validate_tool("vegas_add_generated", {"kind": "text", "start": 0, "duration": 3, "text": "FRAG 03", "size": 64,
                                              "parameters": [{"name": "TextColor", "color": [1, 1, 1, 1]}]})
        validate_tool("vegas_add_generated", {"kind": "solid", "start": 0, "duration": 3})
        with self.assertRaisesRegex(ToolError, "needs text"):
            validate_tool("vegas_add_generated", {"kind": "text", "start": 0, "duration": 3})
        with self.assertRaisesRegex(ToolError, "kind text only"):
            validate_tool("vegas_add_generated", {"kind": "solid", "start": 0, "duration": 3, "text": "x"})
        with self.assertRaisesRegex(ToolError, "unexpected fields"):  # shared parameter items keep their full validation
            validate_tool("vegas_add_generated", {"kind": "solid", "start": 0, "duration": 3, "parameters": [{"name": "Color", "colour": [1, 0, 0]}]})
        with self.assertRaisesRegex(ToolError, "unexpected fields"):
            validate_tool("vegas_set_effect", {"event_id": "1", "index": 0, "plugin": "Glow", "parameters": [{"name": "Size", "value": 2}]})
        validate_tool("vegas_set_markers", {"markers": [{"time": 1.5, "label": "kick"}], "regions": [{"start": 2, "duration": 4}], "bpm": 128})
        validate_tool("vegas_set_markers", {"replace": True})
        with self.assertRaisesRegex(ToolError, "Supply markers"):
            validate_tool("vegas_set_markers", {})
        validate_tool("vegas_snapshot", {"times": [0, 1.5]})
        with self.assertRaises(ToolError):
            validate_tool("vegas_snapshot", {"times": [1] * 17})
        validate_tool("vegas_new_project", {"discard_changes": False})
        validate_tool("vegas_set_project", {"render_quality": "best"})
        with self.assertRaises(ToolError):
            validate_tool("vegas_set_project", {"render_quality": "ultra"})
        validate_tool("vegas_edit_event", {"event_id": "1", "fade_in_curve": "smooth", "resample_mode": "disable", "gain_db": -3, "normalize": True})
        with self.assertRaises(ToolError):      # VEGAS refuses a positive event gain
            validate_tool("vegas_edit_event", {"event_id": "1", "gain_db": 3})
        with self.assertRaises(ToolError):
            validate_tool("vegas_edit_event", {"event_id": "1", "resample_mode": "blend"})

    def test_optional_editing_tools_are_validated(self):
        validate_tool("vegas_set_event_velocity", {"event_id": "1", "points": [{"time": 0, "speed": 1}, {"time": 1, "speed": 0.25, "curve": "smooth"}]})
        with self.assertRaisesRegex(ToolError, "start at 0"):
            validate_tool("vegas_set_event_velocity", {"event_id": "1", "points": [{"time": 0.5, "speed": 1}]})
        with self.assertRaises(ToolError):
            validate_tool("vegas_set_event_velocity", {"event_id": "1", "points": [{"time": 0, "speed": 11}]})
        revision = {"expected_revision": "0123456789abcdef"}
        validate_tool("vegas_set_track_motion", {"track_index": 0, "keyframes": [{"time": 0, "x": 500, "y": 250, "width": 640, "height": 360}],
                                                 "composite_mode": "screen", "composite_level": 0.5, **revision})
        with self.assertRaisesRegex(ToolError, "expected_revision"):  # an adjustment track shifts track indices
            validate_tool("vegas_set_track_motion", {"track_index": 0, "composite_mode": "screen"})
        with self.assertRaisesRegex(ToolError, "Supply keyframes"):
            validate_tool("vegas_set_track_motion", {"track_index": 0, **revision})
        validate_tool("vegas_add_adjustment_track", {})
        validate_tool("vegas_set_captions", {"captions": [{"time": 1, "text": "Hello"}, {"time": 2, "text": "Bye", "kind": "windows_media"}]})
        with self.assertRaisesRegex(ToolError, "Supply captions"):
            validate_tool("vegas_set_captions", {})
        validate_tool("vegas_generate_proxies", {"paths": [str(self.clip)]})

    def test_open_and_replace_are_validated(self):
        here = str(Path(__file__).resolve())
        with self.assertRaisesRegex(ToolError, "must be a .veg"):
            validate_tool("vegas_open_project", {"path": here})
        validate_tool("vegas_replace_media", {"items": [{"event_id": "1", "path": here}, {"event_id": "2", "path": here, "offset": 3.5}]})
        with self.assertRaisesRegex(ToolError, "twice"):
            validate_tool("vegas_replace_media", {"items": [{"event_id": "1", "path": here}, {"event_id": "1", "path": here}]})
        validate_tool("vegas_list_effects", {"kind": "audio"})
        self.assertIn("vegas_open_project", schemas.DESTRUCTIVE_TOOLS)

    def test_analysis_tools_are_validated(self):
        here = str(Path(__file__).resolve())
        with self.assertRaisesRegex(ToolError, "inside the frame"):
            validate_tool("cutbridge_frame_sheet", {"items": [{"path": here, "time": 0, "crop": {"x": 0.6, "y": 0, "width": 0.5, "height": 1}}]})
        with self.assertRaises(ToolError):
            validate_tool("cutbridge_frame_sheet", {"items": [{"path": here, "time": 0}] * 37})
        with self.assertRaisesRegex(ToolError, "no min_duration"):
            validate_tool("cutbridge_detect", {"path": here, "kind": "scenes", "min_duration": 1})
        validate_tool("cutbridge_detect", {"path": here, "kind": "silence", "threshold": -45, "min_duration": 1})
        with self.assertRaisesRegex(ToolError, "below 0"):
            validate_tool("cutbridge_detect", {"path": here, "kind": "silence", "threshold": 0})
        with self.assertRaisesRegex(ToolError, "bpm_max"):
            validate_tool("cutbridge_beat_grid", {"path": here, "bpm_min": 120, "bpm_max": 100})
        for energy in (True, False):
            self.assertIs(validate_tool("cutbridge_beat_grid", {"path": here, "energy": energy})["energy"], energy)
        for invalid in (1, "true"):
            with self.assertRaisesRegex(ToolError, "boolean"):
                validate_tool("cutbridge_beat_grid", {"path": here, "energy": invalid})
        with self.assertRaisesRegex(ToolError, "reference"):
            validate_tool("cutbridge_compare", {"path": here, "time": 0, "reference": here + ".missing", "reference_time": 0})

    def test_phase_three_tools_are_validated(self):
        validate_tool("vegas_preflight", {})
        validate_tool("vegas_preflight", {"renderer": "MAGIX AVC/AAC MP4", "template": "Internet UHD 2160p 59.94 fps (NVENC)"})
        with self.assertRaisesRegex(ToolError, "renderer and template"):
            validate_tool("vegas_preflight", {"renderer": "MAGIX AVC/AAC MP4"})
        with self.assertRaisesRegex(ToolError, "renderer and template"):
            validate_tool("vegas_preflight", {"template": "Internet UHD 2160p 59.94 fps (NVENC)"})
        validate_tool("vegas_preview_effect", {"event_id": "1", "plugin": "Glow", "presets": ["Default"], "times": [1, 2],
                                               "parameters": [{"name": "Intensity", "number": 0.5}]})
        with self.assertRaisesRegex(ToolError, "event_id"):
            validate_tool("vegas_preview_effect", {"plugin": "Glow", "times": [1]})
        with self.assertRaisesRegex(ToolError, "unexpected fields"):
            validate_tool("vegas_preview_effect", {"event_id": "1", "plugin": "Glow", "times": [1], "parameters": [{"name": "Size", "value": 2}]})
        with self.assertRaises(ToolError):
            validate_tool("vegas_preview_effect", {"event_id": "1", "plugin": "Glow", "times": [1, 2, 3, 4]})
        with self.assertRaises(ToolError):
            validate_tool("vegas_preview_effect", {"event_id": "1", "plugin": "Glow", "times": [1], "presets": ["a"] * 7})

    def test_track_insertion_positions_require_expected_revision_and_forbid_conflicts(self):
        # B4: optional absolute insertion index on track-creating tools requires expected_revision and cannot combine with video_track.
        validate_tool("vegas_add_adjustment_track", {"index": 1, "expected_revision": REV})
        with self.assertRaisesRegex(ToolError, "expected_revision"):
            validate_tool("vegas_add_adjustment_track", {"index": 1})
        validate_tool("vegas_add_generated", {"kind": "solid", "start": 0, "duration": 2, "insert_at": 1, "expected_revision": REV})
        with self.assertRaisesRegex(ToolError, "expected_revision"):
            validate_tool("vegas_add_generated", {"kind": "solid", "start": 0, "duration": 2, "insert_at": 1})
        with self.assertRaisesRegex(ToolError, "not both"):
            validate_tool("vegas_add_generated", {"kind": "solid", "start": 0, "duration": 2, "video_track": 0, "insert_at": 1, "expected_revision": REV})
        validate_tool("vegas_add_clips", {"clips": [{"path": str(self.clip), "start": 0, "duration": 1}], "insert_video_track": 1, "expected_revision": REV})
        with self.assertRaisesRegex(ToolError, "expected_revision"):
            validate_tool("vegas_add_clips", {"clips": [{"path": str(self.clip), "start": 0, "duration": 1}], "insert_video_track": 1})
        with self.assertRaisesRegex(ToolError, "not both"):
            validate_tool("vegas_add_clips", {"clips": [{"path": str(self.clip), "start": 0, "duration": 1, "video_track": 0}], "insert_video_track": 1, "expected_revision": REV})
        cue = [{"start": 0, "end": 1, "text": "hi"}]
        validate_tool("vegas_add_subtitles", {"cues": cue, "insert_at": 1, "expected_revision": REV})
        with self.assertRaisesRegex(ToolError, "expected_revision"):
            validate_tool("vegas_add_subtitles", {"cues": cue, "insert_at": 1})
        with self.assertRaisesRegex(ToolError, "not both"):
            validate_tool("vegas_add_subtitles", {"cues": cue, "video_track": 0, "insert_at": 1, "expected_revision": REV})

    def test_list_media_sort_and_token_are_validated(self):
        directory = str(Path(__file__).resolve().parent)
        for value in ("path", "newest"):
            self.assertEqual(validate_tool("cutbridge_list_media", {"directory": directory, "sort": value})["sort"], value)
        for value in ("typo", "Newest", "", 123, None, True, ["path"]):
            with self.subTest(value=value), self.assertRaisesRegex(ToolError, "arguments.sort"):
                validate_tool("cutbridge_list_media", {"directory": directory, "sort": value})
        validate_tool("cutbridge_list_media", {"directory": directory, "offset": 2, "token": "0" * 16})
        with self.assertRaisesRegex(ToolError, "arguments.token"):
            validate_tool("cutbridge_list_media", {"directory": directory, "offset": 2, "token": 5})

    def test_every_constrained_schema_declares_its_type(self):
        constraints = {"enum", "pattern", "minimum", "maximum", "exclusiveMinimum", "minLength", "maxLength", "minItems",
                       "maxItems", "items", "properties", "required", "minProperties", "maxProperties"}

        def nodes(schema, label):
            yield label, schema
            for key, child in schema.get("properties", {}).items():
                yield from nodes(child, f"{label}.{key}")
            if isinstance(schema.get("items"), dict):
                yield from nodes(schema["items"], f"{label}[]")

        roots = [(entry["name"], entry["inputSchema"]) for entry in TOOLS] + [("PARAMETER", PARAMETER), ("FX_CHAIN", FX_CHAIN)]
        untyped = [label for name, root in roots for label, node in nodes(root, name) if constraints & node.keys() and "type" not in node]
        self.assertEqual(untyped, [], "validate() ignores the constraints of a schema without type")

    def test_allowed_black_ranges_must_have_a_length(self):
        here = str(Path(__file__).resolve())
        for span in ({"start": 9, "end": 1}, {"start": 5, "end": 5}):
            with self.subTest(span=span), self.assertRaisesRegex(ToolError, r"allowed_black\[0\]"):
                validate_tool("cutbridge_check_render", {"path": here, "expect": {"allowed_black": [span]}})
        validate_tool("cutbridge_check_render", {"path": here, "expect": {"allowed_black": [{"start": 1, "end": 2}]}})

    def test_an_output_name_with_a_colon_is_refused(self):
        with tempfile.TemporaryDirectory() as folder, self.assertRaisesRegex(ToolError, "cannot hold a colon"):
            schemas.output_path(str(Path(folder) / "new.mp4:hidden"))          # an NTFS stream of new.mp4, not a file

    def test_sheet_output_path_validation(self):
        existing = self.dir / "existing.jpg"
        existing.write_bytes(b"keep")
        valid_out = str(self.dir / "sheet.jpg")
        cases = [("cutbridge_contact_sheet", {"path": str(self.clip)}),
                 ("cutbridge_frame_sheet", {"items": [{"path": str(self.clip), "time": 0}]})]
        for name, base in cases:
            with self.subTest(tool=name):
                self.assertEqual(validate_tool(name, {**base, "output": valid_out})["output"], valid_out)
                validate_tool(name, {**base, "output": str(self.dir / "sheet.JPEG")})
                for bad, pattern in (("sheet.jpg", "absolute"), (str(self.dir / "sheet.png"), r"\.jpg"),
                                     (str(self.dir / "missing" / "sheet.jpg"), "output parent does not exist"),
                                     (str(self.dir), "is a directory"),
                                     (str(existing), "file exists")):
                    with self.assertRaisesRegex(ToolError, pattern, msg=bad):
                        validate_tool(name, {**base, "output": bad})
                outside = self.dir / "outside"
                outside.mkdir(exist_ok=True)
                with patch.dict(os.environ, {"CUTBRIDGE_OUTPUT_ROOT": str(outside)}), \
                        self.assertRaisesRegex(ToolError, "CUTBRIDGE_OUTPUT_ROOT"):
                    validate_tool(name, {**base, "output": valid_out})

    def test_contact_sheet_fps_validation(self):
        for rate in (1, 12, 29.97, 30):
            with self.subTest(fps=rate):
                self.assertEqual(validate_tool("cutbridge_contact_sheet", {"path": str(self.clip), "fps": rate})["fps"], rate)
        for bad in (0, 0.5, 30.1, 60, True, "12"):
            with self.subTest(bad=bad), self.assertRaisesRegex(ToolError, "fps"):
                validate_tool("cutbridge_contact_sheet", {"path": str(self.clip), "fps": bad})
        with self.assertRaisesRegex(ToolError, "not both") as caught:
            validate_tool("cutbridge_contact_sheet", {"path": str(self.clip), "fps": 12, "count": 16})
        self.assertIn("omit", str(caught.exception))

    # PROTO-15
    def test_tool_list_stays_within_its_size_budget(self):
        # Every tools/list turn pays for this in client context. Measured 27557 bytes with vegas_merge_project and
        # the projects flag (2026-10-18), after shortening vegas_render; raise only for a new capability.
        # 30077 bytes with cutbridge_frame_stats, cutbridge_loudness and cutbridge_master_audio (2026-10-21).
        # 32534 with vegas_set_effect (it repeats the effect parameter schema, about 1.6 kB), allow_heavy and include_group.
        # 35627 with vegas_set_markers, vegas_add_generated, vegas_snapshot, vegas_new_project and the new edit_event fields; the
        # effect parameter schema is advertised once (vegas_add_effect) and validated server-side for the other tools.
        # 38384 with vegas_preflight, vegas_preview_effect and the check_render loudness, cut and frame expectations.
        # 42222 with cutbridge_frame_sheet, cutbridge_detect, cutbridge_beat_grid and cutbridge_compare (about 1 kB each).
        # 44037 with vegas_open_project, vegas_replace_media and audio effects in list/add/remove_effect.
        # 49169 with speed ramps, track motion, adjustment tracks, captions and proxies (five tools, about 1 kB each).
        # 52302 with cutbridge_transcribe and vegas_add_subtitles (about 1 kB and 2 kB).
        # 53425 with cutbridge_interpolate (about 1.1 kB).
        # 53693 with cutbridge_job_status wait_seconds; the VEGAS tools wait by a server setting instead of 43 more arguments (about 2.5 kB).
        # 55181 with cutbridge_fx_preview (about 1.5 kB: it also lists the effects, instead of a second tool).
        # 56468 with cutbridge_fx_bake (about 1.3 kB; its chain items are advertised short and checked against cutbridge_fx_preview's).
        # 56484 with list_media pages, audio_levels series and check_render allowed_black, paid for by shorter descriptions.
        # 56469 with list_media match and check_render background, likewise.
        # 56484 with list_media token and a typed sort, paid for by a shorter list_media description.
        # 57565 with cutbridge_fx_preview output clip, beside, audio and roi (about 1.1 kB; effects engine v2, step 1).
        # 59262 with cutbridge_direction (about 1.7 kB; art direction D0: its documents are advertised short).
        # 63532 with cutbridge_profile (1.4 kB, D1), cutbridge_evidence (1.8 kB, D2) and cutbridge_memory (1.1 kB, D3);
        # 63590 with cutbridge_profile background, paid in part by a shorter description.
        # 63596 with list_effects inspection, set_effect generator and cutbridge_direction schema, paid in part by shorter
        # event_id and expected_revision descriptions (repeated 12 and 25 times).
        # 63985 with cutbridge_frame_sheet guides and cutbridge_evidence cut measures (about 0.4 kB).
        # 64353 with cutbridge_direction report and its labelled files (about 0.4 kB).
        # 64605 with cutbridge_evidence scopes and diff (about 0.25 kB).
        # 64732 with cutbridge_profile and score picture (about 0.13 kB).
        # 64687 with vegas_batch and vegas_ripple (about 1.6 kB), duck, variants, grid, transients, kits and memory keywords (about
        # 1.3 kB), paid for by leaving out readOnlyHint false (the MCP default), empty required lists and repeated descriptions.
        # 1.4.0: the ceiling is 81920 (80 KiB) by the user's decision; it is a limit, not room to fill. 67822 with cutbridge_quality_check
        # (2.6 kB), vegas_batch dry_run and preview_id, get_project event_ids and summary.
        size = lambda value: len(json.dumps(value, separators=(",", ":")))
        largest = sorted(((size(tool), tool["name"]) for tool in TOOLS), reverse=True)[:5]
        self.assertLess(size(TOOLS), 81920, f"{size(TOOLS)} bytes; the largest: " + ", ".join(f"{name} {bytes_}" for bytes_, name in largest))

    def test_the_editorial_guide_lists_every_tool_and_action_with_its_access(self):
        import importlib
        guide = (Path(__file__).resolve().parents[1] / "docs" / "editorial-tools.md").read_text("utf-8")
        for name, entry in schemas.EDITORIAL.items():
            section = guide.split(f"## `{name}`", 1)
            self.assertEqual(len(section), 2, name)
            section = section[1].split("\n## ", 1)[0]
            for action, row in importlib.import_module(f"cutbridge.{entry[0]}").ACTIONS.items():
                self.assertIn(f"| `{action}` | {row.access} | {row.does.strip().replace('|', '/')} |", section, f"{name}.{action}: run the text of the Action again into the guide")


if __name__ == "__main__":
    unittest.main()
