"""Art-direction documents (step D0): simulated tests on temporary folders. No VEGAS, no personal media."""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from cutbridge import direction
from cutbridge.bridge import EXPECTED_CONNECTOR, SERVER_ROOT, Bridge, read_json, timestamp, utc_now, write_json
from cutbridge.schemas import ToolError, validate

TOKEN = "0123456789abcdef0123456789abcdef"
REV = "0123456789abcdef"
HAVE_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))

os.environ.pop("CUTBRIDGE_CACHE_DIR", None)   # a developer's own cache must not receive test files


def info(duration=10.0, fps=30.0, variable=False):
    return {"kind": "info", "duration": duration,
            "streams": [{"type": "video", "fps": fps, "nominal_fps": fps, "variable_rate": variable}]}


class DirectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop("CUTBRIDGE_OUTPUT_ROOT", None)
        self.bridge = Bridge(self.root / "bridge")
        self.clip = self.root / "edit" / "clip.mp4"
        self.clip.parent.mkdir()
        self.clip.write_bytes(b"synthetic bytes; media.info is stubbed")
        self.folder = self.workspace("direction")

    def workspace(self, name):
        folder = self.root / "edit" / name
        folder.mkdir()
        self.call("init", folder=folder)
        return folder

    def call(self, action, folder=None, author=None, **arguments):
        return self.bridge.call("cutbridge_direction", {"action": action, "workspace": str(folder or self.folder), **arguments}, author=author)

    def source(self, path=None):
        metadata = (path or self.clip).stat()
        return {"path": str(path or self.clip), "bytes": metadata.st_size, "modified_ns": str(metadata.st_mtime_ns)}

    def put(self, doc_type, folder=None, **fields):
        return self.call("put", folder=folder, document={"cutbridge_doc": {"type": doc_type, "version": 1}, **fields})

    def material(self, *items, media=None, folder=None):
        items = items or ({"kind": "moment", "by": "user", "source": self.source(), "time": 1.5},)
        with patch("cutbridge.media.info", return_value=media or info()):
            return self.put("material", folder=folder, items=list(items))

    def files(self, folder=None):
        folder = folder or self.folder
        return sorted(path.relative_to(folder).as_posix() for path in folder.rglob("*") if path.is_file())

    def refused(self, pattern, call, *args, **kwargs):
        """The call fails with that message and writes no file in the workspace."""
        before = self.files()
        with self.assertRaisesRegex(ToolError, pattern):
            call(*args, **kwargs)
        self.assertEqual(self.files(), before)

    def requests(self):
        return list((self.bridge.home / "requests").iterdir())

    def online(self, token=TOKEN):
        write_json(self.bridge.home / "heartbeat.json", {"connector": "VEGAS", "version": EXPECTED_CONNECTOR, "updated_utc": timestamp(utc_now()),
                                                         "busy": False, "process_id": 123, "project_token": token})

    def intention(self, **fields):
        return self.put("intention", stance="Quiet, then fast.", **fields)

    # Workspace

    def test_init_writes_the_first_entry_and_the_head_copy_once(self):
        first = read_json(self.folder / "journal" / "000001.json")
        self.assertEqual((first["seq"], first["kind"], first["author"]), (1, "init", {"agent": "cli"}))
        self.assertNotIn("prev_hash", first)
        head = read_json(self.bridge.home / "direction" / f"{first['workspace']}.json")
        self.assertEqual((head["seq"], head["hash"]), (1, direction.digest(first)))
        self.refused("already holds", self.call, "init")

    def test_workspace_must_be_an_absolute_folder_outside_the_cache_and_the_repository(self):
        cache = self.bridge.media_cache()
        cache.mkdir(parents=True)
        for value, pattern in (("relative\\folder", "absolute"), ("\\\\server\\share\\edit", "UNC"),
                               (str(self.root / "missing" / "direction"), "does not exist"), (str(cache), "media cache"),
                               (str(cache / "new-direction"), "media cache"),
                               (str(SERVER_ROOT / "tests"), "CutBridge folder")):
            with self.subTest(value=value), self.assertRaisesRegex(ToolError, pattern):
                self.bridge.call("cutbridge_direction", {"action": "init", "workspace": value})
        with self.assertRaisesRegex(ToolError, "does not exist"):
            self.bridge.call("cutbridge_direction", {"action": "list", "workspace": str(self.root / "missing")})
        self.assertFalse((cache / "new-direction").exists())
        self.assertFalse((SERVER_ROOT / "tests" / "journal").exists())
        self.assertFalse((SERVER_ROOT / "tests" / direction.LOCK).exists())

    def test_init_creates_a_missing_workspace_folder_when_its_parent_exists(self):
        fresh = self.root / "edit" / "fresh-direction"
        self.assertFalse(fresh.exists())
        reply = self.call("init", folder=fresh)
        self.assertEqual(reply["seq"], 1)
        self.assertTrue((fresh / "journal" / "000001.json").is_file())
        self.assertTrue((fresh / "documents").is_dir())
        with self.assertRaisesRegex(ToolError, "not a directory"):
            self.call("init", folder=self.clip)
        allowed, outside = self.root / "out-root", self.root / "outside-root"
        allowed.mkdir()
        outside.mkdir()
        os.environ["CUTBRIDGE_OUTPUT_ROOT"] = str(allowed)
        inside_new = allowed / "new-ws"
        self.assertEqual(self.call("init", folder=inside_new)["seq"], 1)
        outside_new = outside / "new-ws"
        with self.assertRaisesRegex(ToolError, "CUTBRIDGE_OUTPUT_ROOT"):
            self.call("init", folder=outside_new)
        self.assertFalse(outside_new.exists())
        link = allowed / "link-out"
        try:
            if os.name == "nt":
                subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], check=True, capture_output=True)
            else:
                os.symlink(outside, link)
        except (OSError, subprocess.CalledProcessError):
            return
        with self.assertRaisesRegex(ToolError, "CUTBRIDGE_OUTPUT_ROOT"):
            self.call("init", folder=link / "escaped-ws")
        self.assertFalse((outside / "escaped-ws").exists())

    def test_schema_action_describes_each_type_without_opening_the_workspace(self):
        examples = {"brief": {"mode": "guided", "budget": {"sketches": 2}},
                    "material": {"items": [{"kind": "moment", "by": "user", "source": self.source(), "time": 1.5}]},
                    "intention": {"stance": "Two halves.", "fx": {"tokens": {"accent": {"value": "#ff0000", "by": "agent"}}}},
                    "proposal": {"scope": "edit", "kind": "repair", "starting_point": "The second half drags."},
                    "sketch": {"proposal": "abc", "output": self.source(), "kind": "vegas_render"},
                    "evaluation": {"level": "edit", "evaluator": {"blind": True}}}
        elsewhere = self.root / "edit" / "not-a-workspace"   # never opened: it does not even exist
        for doc_type, fields in examples.items():
            reply = self.bridge.call("cutbridge_direction", {"action": "schema", "workspace": str(elsewhere), "type": doc_type})
            version = 2 if doc_type == "brief" else 1   # the newest version of each type
            self.assertEqual((reply["type"], reply["version"]), (doc_type, version))
            json.dumps(reply)
            validate({"cutbridge_doc": {"type": doc_type, "version": version}, **fields}, reply["schema"], "document")
            with self.assertRaisesRegex(ToolError, "unexpected fields"):
                validate({"cutbridge_doc": {"type": doc_type, "version": version}, **fields, "unknown": 1}, reply["schema"], "document")
            self.assertEqual(reply["server_fields"], ["id", "workspace", "created_utc", "author", *(["media_transfer"] if doc_type == "brief" else [])])
        self.assertFalse(elsewhere.exists())
        with self.assertRaisesRegex(ToolError, "action schema takes workspace, type"):
            self.bridge.call("cutbridge_direction", {"action": "schema", "workspace": str(elsewhere)})
        with self.assertRaisesRegex(ToolError, "absolute"):
            self.bridge.call("cutbridge_direction", {"action": "schema", "workspace": "relative", "type": "brief"})

    def test_recipe_conventions_are_stored_and_read_back_as_given(self):
        # Conventions on existing opaque fields (docs/art-direction.md, Recipes): nothing reads or executes them.
        tokens = {"accent": {"value": "#ff3b30", "by": "agent"}, "cut_pace": {"value": 0.8, "by": "user", "case": "c_example"}}
        intention = self.put("intention", stance="Fast and red.", fx={"tokens": tokens})
        binding = {"applies": ["accent"], "resolved": {"chain": [{"effect": "impact_bloom", "params": {"accent": "#ff3b30"}}]},
                   "exceptions": [{"token": "cut_pace", "value": 0.6, "reason": "The last shot is a held look."}],
                   "applied": [{"event_id": "4611686018427387904", "job_id": "a" * 32, "revision_after": REV},
                               {"bake_key": "b" * 64, "output": str(self.clip)}]}
        proposal = self.put("proposal", scope="edit", kind="enrichment", starting_point="The accent colour.", experimental={"binding": binding})
        sketches = [self.put("sketch", proposal=proposal["id"], output=self.source(), kind="vegas_render")["id"] for _ in range(2)]
        evaluation = self.put("evaluation", level="edit", evaluator={"blind": True}, compared=sketches,
                              appraisals=[{"text": "The second keeps the look readable.", "by": "evaluator",
                                           "comparison": {"pair": sketches, "preference": sketches[1]}}])
        self.assertEqual(self.call("get", id=intention["id"])["document"]["fx"], {"tokens": tokens})
        self.assertEqual(self.call("get", id=proposal["id"])["document"]["experimental"], {"binding": binding})
        self.assertEqual(self.call("get", id=evaluation["id"])["document"]["appraisals"][0]["comparison"], {"pair": sketches, "preference": sketches[1]})
        written = self.call("journal", entry={"kind": "decision", "text": "Accent bound to the bloom.", "refs": [intention["id"], proposal["id"]],
                                              "revision": REV})
        entry = read_json(self.folder / "journal" / f"{written['seq']:06d}.json")
        self.assertEqual((entry["kind"], entry["refs"], entry["revision"]), ("decision", [intention["id"], proposal["id"]], REV))

    def test_verify_reports_what_can_be_checked_of_recipes_comparisons_and_budgets(self):
        # Reports only: ok stays about integrity, nothing is refused or written, and no field is a verdict.
        self.put("brief", mode="guided", budget={"sketches": 1, "directions": 2})
        self.intention(fx={"tokens": {"accent": {"value": "#ff3b30", "by": "agent"}}})
        clip = self.root / "edit" / "clip one.fx-0123456789ab.mp4"
        clip.write_bytes(b"clip")
        clip.with_suffix(".json").write_text(json.dumps({"key": "c" * 64, "chain": [{"effect": "impact_bloom"}]}), "utf-8")
        done, failed = "d" * 32, "e" * 32
        write_json(self.bridge.home / "responses" / f"{done}.json", {"id": done, "state": "completed", "result": {"revision": REV}})
        write_json(self.bridge.home / "responses" / f"{failed}.json", {"id": failed, "state": "failed", "result": {}, "error": "x"})
        binding = {"applies": ["accent", "speed"], "resolved": {"chain": [{"effect": "glow"}]},
                   "applied": [{"bake_key": "c" * 64, "output": str(clip)}, {"bake_key": "f" * 64, "output": str(clip)},
                               {"bake_key": "c" * 64, "output": str(self.clip)},
                               {"event_id": "1", "job_id": done, "revision_after": REV}, {"event_id": "1", "job_id": failed, "revision_after": REV},
                               {"event_id": "1", "job_id": "9" * 32, "revision_after": REV}]}
        proposal = self.put("proposal", scope="direction", kind="alternative", starting_point="Red.", experimental={"binding": binding})
        odd = self.put("proposal", scope="edit", kind="enrichment", starting_point="Odd.", experimental={"binding": ["not", "an", "object"]})
        sketches = [self.put("sketch", proposal=proposal["id"], output=self.source(), kind="vegas_render", region=region)["id"]
                    for region in ({"start": 0, "end": 5}, {"start": 0, "end": 6})]
        self.put("evaluation", level="edit", evaluator={"blind": True},
                 appraisals=[{"text": "The first reads better.", "by": "evaluator", "comparison": {"pair": sketches, "preference": sketches[0]}}])
        before = self.files()
        with patch("cutbridge.media.info", return_value={**info(), "streams": [{**info()["streams"][0], "width": 1920, "height": 1080}]}):
            report = self.call("verify")
        self.assertTrue(report["ok"], report["problems"])
        self.assertEqual(self.files(), before)
        coherence = report["coherence"]
        self.assertEqual([item["proposal"] for item in coherence["bindings"]], [proposal["id"], odd["id"]])
        bound, unreadable = coherence["bindings"]
        self.assertEqual(bound["unknown_tokens"], ["speed"])
        self.assertEqual([item["status"] for item in bound["applied"]],
                         ["verified", "key_mismatch", "not_checked", "verified", "mismatch", "unverifiable"])
        self.assertEqual((bound["applied"][0].get("chain_differs"), unreadable["binding_unreadable"]), (True, True))
        self.assertEqual(coherence["comparisons"], [{"pair": sketches, "same_region": False, "same_shape": True}])
        self.assertEqual(coherence["budget"], {"directions": {"declared": 2, "recorded": 1}, "sketches": {"declared": 1, "recorded": 2}})
        from test_profiles import VERDICT, words
        self.assertEqual(words(coherence) & VERDICT, set())

    def test_verify_checks_that_a_user_value_names_a_case_of_the_memory(self):
        memory = self.root / "memory"
        with patch.dict(os.environ, {"CUTBRIDGE_MEMORY": str(memory)}):
            self.assertEqual(self.call("verify")["coherence"]["cases"], [])
            self.assertFalse(memory.exists(), "a check creates no memory")
            case = self.bridge.call("cutbridge_memory", {"action": "add", "case": {"cutbridge_doc": {"type": "case", "version": 1}, "user_words": "Plus rouge."}})["id"]
            (self.root / "secret.json").write_text("{}")
            intention = self.intention(fx={"tokens": {
                "accent": {"value": "#ff3b30", "by": "user", "case": case}, "cut_pace": {"value": 0.8, "by": "user", "case": "deleted_case"},
                "grain": {"value": 0.2, "by": "user"}, "escape": {"value": 1, "by": "user", "case": "../secret"}, "font": {"value": "Anton", "by": "agent"}, "odd": 3}})
            report = self.call("verify")
        self.assertTrue(report["ok"], report["problems"])   # a convention, not the journal's integrity
        self.assertEqual({item["token"]: (item["status"], item.get("case")) for item in report["coherence"]["cases"]},
                         {"accent": ("found", case), "cut_pace": ("missing", "deleted_case"), "grain": ("not_named", None), "escape": ("not_named", None)})
        self.assertEqual({item["intention"] for item in report["coherence"]["cases"]}, {intention["id"]})
        self.assertNotIn("Plus rouge.", json.dumps(report))   # the words stay in the memory

    def test_verify_lists_the_sketches_of_discarded_proposals_and_deletes_nothing(self):
        proposals = [self.put("proposal", scope="direction", kind="alternative", starting_point=name, status="sketched") for name in ("Red.", "Blue.", "Green.")]
        gone = self.root / "edit" / "gone.mp4"
        gone.write_bytes(b"later deleted by the user")
        sketches = [self.put("sketch", proposal=proposal["id"], output=self.source(path), kind="vegas_render")["id"]
                    for proposal, path in zip(proposals, (self.clip, gone, self.clip))]
        gone.unlink()
        self.assertEqual(self.call("verify")["coherence"]["discarded_sketches"], [])
        for proposal in proposals[:2]:   # the decision is a new version; the sketch still names the first one
            self.put("proposal", scope="direction", kind="alternative", starting_point="Same.", status="discarded", reason="Reads as calm.",
                     supersedes=proposal["id"])
        report = self.call("verify")
        self.assertTrue(report["ok"], report["problems"])
        self.assertEqual(report["coherence"]["discarded_sketches"], [
            {"id": sketches[0], "path": str(self.clip), "bytes": self.clip.stat().st_size}, {"id": sketches[1], "path": str(gone), "bytes": None}])
        self.assertTrue(self.clip.is_file())

    # Look kits, intention treatment of memory, bakes against looks (step D4). One workspace per test, small fixtures.

    KIT = {"name": "Night bus", "palette": {"colours": [{"color": "#1c1c22", "share": 0.3}], "tolerance_distance": 48},
           "rhythm": {"average_shot_seconds": 1.5, "tolerance_seconds": 0.3}, "loudness": {"integrated_lufs": -16, "tolerance_lu": 1},
           "safe_zones": {"top": 0.1, "bottom": 0.1, "left": 0.05, "right": 0.05}, "subtitles": {"style": "bold", "position": "bottom"},
           "looks": [{"name": "accent", "chain": [{"effect": "vignette_soft"}]}], "tokens": [{"name": "accent", "value": "#ff3b30", "by": "agent"}]}

    def profile(self, intention=None, target=None, loudness=-15.2, shot=1.62, colour="#1c1c22", folder=None):
        """A profile document as cutbridge_profile stores it (synthetic numbers, no decoding)."""
        path = self.clip.parent / target if target else self.clip
        if not path.exists():
            path.write_bytes(b"synthetic bytes")
        fields = {"target": self.source(path), "rate": "30/1",
                  "tracks": {"cuts": [30, 600, 900], "shot_durations": [30, 570, 300, 900], "loudness": {"step_seconds": 0.5, "first_end_seconds": 0.5,
                                                                                                         "momentary_lufs": [-18.0, -18.4, -18.2], **({} if loudness is None else {"integrated_lufs": loudness})}},
                  "summaries": {"whole": {"frames": 1800, "cuts": 2, "shots": 3, "cuts_per_minute": 2.0, "average_shot_seconds": shot,
                                          "momentary_lufs": {"min": -18.4, "median": -18.2, "max": -18.0},
                                          "palette": [{"color": colour, "share": 0.31}, {"color": "#ff0000", "share": 0.1}]}},
                  "measures": {"cuts": {"version": 1}}}
        if intention:
            fields["intention"] = intention
        return direction.put_server(direction.Workspace(folder or self.folder, self.bridge.home), "profile", fields, {"agent": "cli"})

    def test_a_kit_moves_between_workspaces_by_digest_and_its_values_are_checked(self):
        kit = self.put("kit", **self.KIT)
        stored = self.call("get", id=kit["id"])["document"]
        portable = {key: value for key, value in stored.items() if key not in ("id", "workspace", "created_utc", "author")}
        other = self.workspace("other")
        self.put("kit", folder=other, **{key: value for key, value in portable.items() if key != "cutbridge_doc"},
                 cutbridge_doc=portable["cutbridge_doc"])
        digests = [kit_entry["digest"] for folder in (self.folder, other) for kit_entry in self.call("verify", folder=folder)["coherence"]["kits"]]
        self.assertEqual(len(digests), 2)
        self.assertEqual(digests[0], digests[1])
        self.refused("repeats a colour", self.put, "kit", name="x", palette={"colours": [{"color": "#000000"}, {"color": "#000000"}],
                                                                             "tolerance_distance": 1})
        self.refused("add up to more than 1", self.put, "kit", name="x", palette={"colours": [{"color": "#000000", "share": 0.8},
                                                                                             {"color": "#ffffff", "share": 0.5}],
                                                                                 "tolerance_distance": 1})
        self.refused("leave no picture", self.put, "kit", name="x", safe_zones={"top": 0.5, "bottom": 0.5, "left": 0, "right": 0})
        self.refused("by user needs case", self.put, "kit", name="x", tokens=[{"name": "accent", "value": 1, "by": "user"}])
        self.refused("number or a string", self.put, "kit", name="x", tokens=[{"name": "accent", "value": True, "by": "agent"}])
        self.refused("is not in this workspace|unexpected fields", self.put, "kit", name="x", against="abc")   # no against: a profile id is workspace-bound

    def test_an_intention_adopts_a_kit_and_verify_compares_it_with_its_profiles_only(self):
        kit = self.put("kit", **self.KIT)
        self.refused("kit: nope is not in this workspace", self.intention, kit="nope")
        intention = self.intention(kit=kit["id"], fx={"tokens": {"accent": {"value": "#ff3b30", "by": "agent"}}})
        made = self.profile(intention=intention["id"])
        self.profile(intention=intention["id"], target="other.mp4", loudness=None, shot=1.4)   # another file, no integrated loudness
        self.profile(target="reference.mp4")   # a reference: no intention, not compared
        reply = self.call("verify")
        self.assertTrue(reply["ok"], reply["problems"])
        entry = reply["coherence"]["kits"][0]
        self.assertEqual(entry["adopted_by"], [intention["id"]])
        by_profile = {row["profile"]: row for row in entry["measures"]}
        self.assertEqual(len(by_profile), 2)
        first = by_profile[made["id"]]
        self.assertEqual(first["palette"]["colours"][0]["distance"], 0.0)
        self.assertEqual(first["rhythm"]["average_shot_seconds"], {"target": 1.5, "measured": 1.62, "difference": 0.12})
        self.assertEqual(first["loudness"]["integrated_lufs"], {"target": -16, "measured": -15.2, "difference": 0.8})
        self.assertEqual(entry["declared_only"], ["subtitles", "safe_zones"])
        other = next(row for row in entry["measures"] if row["profile"] != made["id"])
        self.assertEqual(other["loudness"], {"absent": "profile has no integrated loudness (measured before this field, or no sound)"})
        self.assertEqual(entry["tokens"], [{"token": "accent", "intention": intention["id"], "kit_value": "#ff3b30",
                                            "intention_value": "#ff3b30", "differs": False}])
        page = self.page(self.call("report"))[2]
        for row, name in ((first, self.clip.name), (other, "other.mp4")):   # two files compared with one kit: each group of rows names its own
            self.assertIn(f"{name}, profile {row['profile']}", page.split("Target and measured", 1)[1].split("Measures of", 1)[0])
        from test_profiles import VERDICT, words
        self.assertEqual(words(reply["coherence"]["kits"]) & VERDICT, set())
        unadopted = self.put("kit", name="Unused")
        listed = {row["kit"]: row for row in self.call("verify")["coherence"]["kits"]}
        self.assertEqual((listed[unadopted["id"]]["adopted_by"], listed[unadopted["id"]]["note"]), ([], "no current intention adopts this kit"))

    def test_verify_compares_a_bake_with_the_look_of_the_same_name(self):
        from cutbridge import fx
        kit = self.put("kit", **self.KIT)
        self.intention(kit=kit["id"], fx={"tokens": {"accent": {"value": "#ff3b30", "by": "agent"}}})
        expected = fx.resolve_chain([{"effect": "vignette_soft"}], self.bridge.home)[0]
        chain = [{"effect": "vignette_soft", "version": expected["effect"]["version"], "anchor_frame": 0, "params": expected["values"]}]
        numeric = next(name for name, value in expected["values"].items() if isinstance(value, (int, float)) and not isinstance(value, bool))
        bake = self.root / "edit" / "clip.fx-0123456789ab.mp4"
        bake.write_bytes(b"baked")
        bake.with_suffix(".json").write_text(json.dumps({"key": "k" * 64, "chain": chain}), "utf-8")
        proposal = self.put("proposal", scope="sequence", kind="repair", starting_point="Warm", status="sketched",
                            experimental={"binding": {"applies": ["accent"], "resolved": {"chain": chain},
                                                      "applied": [{"bake_key": "k" * 64, "output": str(bake)}]}})
        self.assertTrue(proposal["id"])
        row = self.call("verify")["coherence"]["bindings"][0]["looks"][0]
        self.assertEqual((row["token"], row["effects"][0]["params"]), ("accent", {}))
        receipt = bake.with_suffix(".json")
        changed = json.loads(receipt.read_text("utf-8"))
        changed["chain"][0]["params"][numeric] = "moved"
        receipt.write_text(json.dumps(changed), "utf-8")
        row = self.call("verify")["coherence"]["bindings"][0]["looks"][0]
        self.assertEqual(row["effects"][0]["params"], {numeric: [expected["values"][numeric], "moved"]})
        receipt.unlink()
        self.assertEqual(self.call("verify")["coherence"]["bindings"][0]["looks"][0]["absent"], "receipt_missing")

    def test_a_look_with_a_lut_compares_contents_and_never_opens_a_network_path(self):
        from cutbridge import fx
        lut = self.root / "look d'été.cube"
        lut.write_text("LUT_3D_SIZE 2\n" + "".join(f"{r} {g} {b}\n" for b in (0, 1) for g in (0, 1) for r in (0, 1)), "utf-8")
        item = {"effect": "lut", "params": {"path": str(lut)}}
        chain = fx.receipt_chain(fx.resolve_chain([item]))
        row = direction._look([item], chain, self.bridge.home)["effects"][0]
        self.assertEqual(row["lut"]["sha256"][0], row["lut"]["sha256"][1])
        lut.write_text(lut.read_text("utf-8").replace("1 1 1", "0.9 1 1"), "utf-8")
        row = direction._look([item], chain, self.bridge.home)["effects"][0]
        self.assertNotEqual(row["lut"]["sha256"][0], row["lut"]["sha256"][1])
        with patch("pathlib.Path.open", side_effect=AssertionError("a network path was opened")):
            row = direction._look([{"effect": "lut", "params": {"path": r"\\attacker\share\x.cube"}}], chain, self.bridge.home)["effects"][0]
        self.assertIn("network", row["lut"]["absent"])

    def test_a_receipt_written_by_hand_never_breaks_verify(self):
        bake = self.clip.parent / "a.fx-0123456789ab.mp4"
        entry = {"bake_key": "k" * 64, "output": str(bake)}
        for chain in ("text", [3], [{"effect": "identity"}], [{"effect": "identity", "params": []}]):
            bake.with_suffix(".json").write_text(json.dumps({"key": "k" * 64, "chain": chain}), "utf-8")
            with self.subTest(chain=chain):
                found = direction._binding({"applies": ["accent"], "applied": [entry]}, set(), self.bridge, {"accent": ("kit", [{"effect": "identity"}])})
                self.assertEqual(found["looks"][0]["absent"], "the receipt holds no readable chain")

    def test_same_shape_is_absent_when_a_file_cannot_be_read(self):
        sketches = [self.put("sketch", proposal=self.put("proposal", scope="sequence", kind="repair", starting_point=text, status="sketched")["id"],
                             output=self.source(self.clip), kind="vegas_render") for text in ("A", "B")]
        self.put("evaluation", level="sequence", evaluator={"blind": True}, compared=[item["id"] for item in sketches],
                 appraisals=[{"text": "Same.", "by": "evaluator", "comparison": {"pair": [item["id"] for item in sketches], "preference": sketches[0]["id"]}}])
        self.assertNotIn("same_shape", self.call("verify")["coherence"]["comparisons"][0])

    def test_memory_search_and_the_intention_treatment_of_always_cases(self):
        memory = self.root / "memory"
        with patch.dict(os.environ, {"CUTBRIDGE_MEMORY": str(memory)}):
            def add(words, applies_to="always"):
                return self.bridge.call("cutbridge_memory", {"action": "add", "case": {"cutbridge_doc": {"type": "case", "version": 1},
                                                                                         "user_words": words, "applies_to": applies_to}})["id"]
            red = add("Plus de rouge, moins de flash.")
            pace = add("Coupe plus vite.")
            this = add("Ce plan-ci reste long.", "this_video")
            def listed(**arguments):
                return {case["id"] for case in self.bridge.call("cutbridge_memory", {"action": "list", **arguments})["cases"]}
            self.assertEqual(listed(keywords=["ROUGE", "flash"]), {red})
            self.assertEqual(listed(keywords=["Flash"], applies_to="always"), {red})
            self.assertEqual(listed(keywords=["bleu"]), set())
            self.assertEqual(listed(applies_to="this_video"), {this})
            self.assertEqual(listed(applies_to="always", keywords=["coupe"]), {pace})
            intention = self.intention(cases=[{"case": red, "treatment": "follows"}, {"case": this, "treatment": "sets_aside",
                                                                                  "reason": "Le plan doit rester long."}])
            self.refused("sets_aside needs a reason", self.intention, cases=[{"case": red, "treatment": "sets_aside"}])
            self.refused("named twice", self.intention, cases=[{"case": red, "treatment": "follows"}, {"case": red, "treatment": "follows"}])
            time.sleep(0.01)
            late = add("Pas de musique.")
            memory_view = self.call("verify")["coherence"]["memory"]
            self.assertEqual(memory_view["intention"], intention["id"])
            rows = {row["case"]: row for row in memory_view["always"]}
            self.assertEqual(rows[red]["treatment"], "follows")
            self.assertEqual(rows[pace], {"case": pace, "treatment": None})
            self.assertEqual(rows[late]["created_after_intention"], True)
            self.assertNotIn("created_after_intention", rows[red])
            self.assertEqual(memory_view["named_other"], [{"case": this, "treatment": "sets_aside", "applies_to": "this_video"}])
            self.assertTrue(self.call("verify")["ok"])
            self.assertNotIn("Plus de rouge", json.dumps(self.call("verify")))   # the words stay in the memory

    def page(self, reply):
        """(tags, attributes, visible text) of a report."""
        from html.parser import HTMLParser
        tags, attributes, text = set(), [], []

        class Reader(HTMLParser):
            def handle_starttag(self, tag, attrs):
                tags.add(tag)
                attributes.extend(attrs)

            def handle_data(self, data):
                text.append(data)
        Reader().feed(Path(reply["path"]).read_text("utf-8"))
        return tags, attributes, " ".join(text)

    def test_report_is_a_new_page_with_its_media_and_leaves_the_journal_alone(self):
        proposal = self.put("proposal", scope="direction", kind="alternative", starting_point="Red.", status="sketched")
        self.put("proposal", scope="direction", kind="alternative", starting_point="Blue & grey.", status="adopted", supersedes=proposal["id"])
        self.call("journal", entry={"kind": "decision", "text": "Keep the long take.", "refs": [proposal["id"]]})
        still = self.root / "edit" / "it's a sheet.JPG"
        still.write_bytes(b"jpeg")
        before = self.files()
        reply = self.call("report", files=[{"path": str(still), "label": "Cut at frame 180"}, {"path": str(self.clip)}])
        folder = self.folder / "reports" / "0001"
        self.assertEqual((reply["path"], reply["documents"]), (str(folder / "report.html"), 1))
        self.assertEqual(sorted(path.name for path in folder.iterdir()), ["01.jpg", "02.mp4", "report.html"])
        self.assertEqual((folder / "02.mp4").read_bytes(), self.clip.read_bytes())
        _, attributes, text = self.page(reply)
        self.assertEqual([value for name, value in attributes if name == "src"], ["01.jpg", "02.mp4"])
        self.assertIn("#sec-journal", [value for name, value in attributes if name == "href"])
        for shown in ("Cut at frame 180", "clip.mp4", "Blue & grey.", "Keep the long take."):
            self.assertIn(shown, text)
        self.assertNotIn("Red.", text)   # a replaced version is not the current state
        self.assertEqual([name for name in self.files() if not name.startswith("reports/")], before)
        # Cached media on the same volume is hardlinked (zero extra bytes and survives cache pruning).
        cached = self.bridge.media_cache() / ("a" * 24 + ".jpg")
        cached.parent.mkdir(parents=True, exist_ok=True)
        cached.write_bytes(b"cached-jpeg")
        cached_reply = self.call("report", files=[{"path": str(cached)}])
        linked = Path(cached_reply["media"][0])
        self.assertEqual(linked.stat().st_ino, cached.stat().st_ino)
        cached.unlink()
        self.assertEqual(linked.read_bytes(), b"cached-jpeg")
        self.assertTrue(self.call("verify")["ok"])
        last = sorted((self.folder / "journal").iterdir())[-1]   # an entry edited by hand is shown, with what the check says of it
        last.write_text(json.dumps({**read_json(last), "refs": 7, "text": ["odd"]}), "utf-8")
        self.assertIn("The journal check reports:", self.page(self.call("report"))[2])
        first = (folder / "report.html").read_bytes()
        self.assertEqual(Path(self.call("report")["path"]).parent.name, "0004")
        self.assertEqual((folder / "report.html").read_bytes(), first)

    def test_report_draws_the_edit_on_one_axis_with_numeric_styles_only(self):
        from cutbridge import report
        profile = self.profile()
        reply = self.call("report")
        tags, attributes, text = self.page(reply)
        self.assertEqual(tags & {"script", "iframe", "object", "embed", "link", "form", "base", "svg"}, set())
        styles = [value for name, value in attributes if name == "style"]
        self.assertTrue(styles)
        self.assertTrue(all(report.STYLE_VALUE.fullmatch(value) for value in styles), styles)   # numbers and checked colours only
        self.assertIn("flex-grow:570", styles)   # the 570-frame shot is a block as wide as its frames
        self.assertIn("scale -40 to 0 LUFS", text)
        self.assertIn(f"profile {profile['id']}", text)
        self.assertIn(f'id="{profile["id"]}"', Path(reply["path"]).read_text("utf-8"))

    def test_report_names_the_file_each_profile_measured(self):
        from cutbridge import report
        stored = [self.profile(target=name) for name in ("cut & v1.mp4", "cut v2.mp4")]
        text = self.page(self.call("report"))[2]
        for profile in stored:
            target = json.loads((self.folder / "documents" / f"{profile['id']}.json").read_text("utf-8"))["target"]
            with self.subTest(target["path"]):
                self.assertIn(f"Measures of {Path(target['path']).name}, profile {profile['id']}", text)
                self.assertIn(target["path"], text)
        dated = {"target": {"path": "D:/a/<b>.mp4", "bytes": 1234567, "modified_ns": "1766440874123456700"}, "rate": "30/1"}
        for drawn in ({}, {"summaries": {"whole": {"frames": 30}}}):   # without a frame count, only the file is shown
            page = report._profile("x", {**dated, **drawn}, [], True)
            self.assertIn("1,234,567 bytes, modified 2025-12-22T22:01:14.123Z", page)
            self.assertIn("Measures of &lt;b&gt;.mp4, profile x", page)

    def test_report_ids_are_unique_and_a_track_has_no_empty_column_between_values(self):
        from cutbridge import report
        self.profile()
        self.profile()
        self.material()
        page = Path(self.call("report")["path"]).read_text("utf-8")
        ids = re.findall(r' id="([^"]+)"', page)
        self.assertEqual(len(ids), len(set(ids)))
        self.assertTrue(set(re.findall(r'aria-labelledby="([^"]+)"', page)) <= set(ids))
        row = report._series_row("x", "Motion", [1.0] * 40, 0.0, 0.5, 600, 30.0, report.MOTION)   # 20 s: 40 values, 40 columns
        self.assertEqual((row.count('class="col"'), row.count("<i ")), (40, 40))
        self.assertLessEqual(report._series_row("x", "Motion", [1.0] * 9000, 0.0, 0.5, 135000, 30.0, report.MOTION).count('class="col"'), report.MAX_COLUMNS)

    def test_a_document_modified_by_hand_is_listed_and_never_breaks_the_page(self):
        attack = "<img src=x onerror=alert(1)>"
        for doc_type, stored in (("profile", self.profile()), ("material", self.material())):
            path = self.folder / "documents" / f"{stored['id']}.json"
            path.write_text(json.dumps({"cutbridge_doc": {"type": doc_type, "version": 1}, "rate": attack, "items": 3, "summaries": attack, "tracks": 7}), "utf-8")
        tags, attributes, text = self.page(self.call("report"))
        self.assertNotIn("img", tags)
        self.assertEqual(text.count("This document was modified outside CutBridge."), 2)

    def test_names_from_a_bake_receipt_are_text(self):
        from cutbridge import report
        attack = "<img src=x onerror=alert(1)>"
        table = report._looks_table([{"token": attack, "output": attack, "effects": [{"effect": attack, "anchor_frame": [attack, 0], "params": {attack: [attack, 1]}}]}])
        self.assertNotIn("<img", table)

    def test_findings_link_to_their_media_and_a_compared_pair_shows_both_pictures(self):
        other = self.clip.parent / "b.mp4"
        other.write_bytes(b"second")
        first, second = (self.put("sketch", proposal=self.put("proposal", scope="sequence", kind="repair", starting_point=text, status="sketched")["id"],
                                  output=self.source(path), kind="vegas_render")
                         for text, path in (("A", self.clip), ("B", other)))
        self.put("evaluation", level="sequence", evaluator={"blind": True}, compared=[first["id"], second["id"]],
                 findings=[{"register": "technical", "status": "signal", "range": {"domain": "source", "start": 0, "end": 10},
                            "evidence": {"kind": "clip", "ref": "Sketch A"}, "text": "Plus tenu, sans flash."}],
                 appraisals=[{"text": "Plus tenu.", "by": "evaluator", "comparison": {"pair": [first["id"], second["id"]], "preference": second["id"]}}])
        reply = self.call("report", files=[{"path": str(self.clip), "label": "Sketch A"}, {"path": str(other), "label": "Sketch B"}])
        page = Path(reply["path"]).read_text("utf-8")
        _, attributes, text = self.page(reply)
        self.assertIn('href="#m-01"', page)   # the finding's evidence names the copy by its label
        self.assertIn("Plus tenu, sans flash.", text)   # the finding's text, exactly
        self.assertEqual([value for name, value in attributes if name == "src"], ["01.mp4", "02.mp4"])
        self.assertIn('class="pair"', page)
        self.assertIn("Preference: B.", text)

    def test_report_shows_every_text_as_text(self):
        attack = "</dd><script>alert(1)</script><img src=x onerror=alert(1)> \"' & https://example.com/x.png"
        self.intention(fx={"tokens": {attack: {"value": attack, "by": "agent", "nested": [attack, {"deep": {attack: [attack]}}]}}}, doubts=[attack])
        self.call("journal", entry={"kind": "doubt", "text": attack})
        reply = self.call("report", files=[{"path": str(self.clip), "label": "\"><script>alert(1)</script>"}])
        tags, attributes, text = self.page(reply)
        self.assertEqual(tags & {"script", "iframe", "object", "embed", "link", "form", "base", "svg"}, set())
        self.assertEqual([value for name, value in attributes if name == "src"], ["01.mp4"])
        self.assertEqual([name for name, _ in attributes if name.startswith("on")], [])
        self.assertGreaterEqual(text.count("<script>alert(1)</script>"), 5)
        policy = next(value for name, value in attributes if name == "content" and "default-src" in value)
        self.assertIn("default-src 'none'", policy)
        self.assertNotIn("http", policy)

    def test_report_refuses_what_it_cannot_show_and_leaves_nothing_behind(self):
        note = self.root / "edit" / "page.html"
        note.write_text("x")
        for files, pattern in (([{"path": str(note)}], "a report shows"), ([{"path": str(self.root / "missing.mp4")}], "does not exist"),
                               ([{"path": "relative.mp4"}], "absolute"), ([str(self.clip)], "must be an object")):
            with self.subTest(files=files):
                self.refused(pattern, self.call, "report", files=files)
        with patch("cutbridge.report.MAX_MEDIA_BYTES", 1):
            self.refused("Pass evidence clips", self.call, "report", files=[{"path": str(self.clip)}])
        with patch("cutbridge.report.shutil.copyfile", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.call("report", files=[{"path": str(self.clip)}])
        self.assertEqual(list((self.folder / "reports").iterdir()), [])
        with self.assertRaisesRegex(ToolError, "takes workspace, ids"):   # files belong to report only
            self.call("export", ids=["a"], files=[{"path": str(self.clip)}])

    def test_workspace_stays_inside_the_output_root(self):
        allowed = self.root / "allowed"
        outside = self.root / "outside"
        allowed.mkdir()
        outside.mkdir()
        os.environ["CUTBRIDGE_OUTPUT_ROOT"] = str(allowed)
        with self.assertRaisesRegex(ToolError, "CUTBRIDGE_OUTPUT_ROOT"):
            self.bridge.call("cutbridge_direction", {"action": "init", "workspace": str(outside)})
        self.bridge.call("cutbridge_direction", {"action": "init", "workspace": str(allowed)})
        link = allowed / "link"
        try:
            if os.name == "nt":
                subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], check=True, capture_output=True)
            else:
                os.symlink(outside, link)
        except (OSError, subprocess.CalledProcessError):
            self.skipTest("cannot create a link or junction here")
        with self.assertRaisesRegex(ToolError, "CUTBRIDGE_OUTPUT_ROOT"):
            self.bridge.call("cutbridge_direction", {"action": "init", "workspace": str(link)})
        self.assertEqual(list(outside.iterdir()), [])

    def test_an_init_stopped_before_its_first_entry_can_be_run_again(self):
        folder = self.root / "edit" / "stopped"
        (folder / "journal").mkdir(parents=True)
        self.assertEqual(self.call("init", folder=folder)["seq"], 1)

    def test_a_head_copy_that_cannot_be_written_does_not_fail_the_put(self):
        workspace = read_json(self.folder / "journal" / "000001.json")["workspace"]
        head = self.bridge.home / "direction" / f"{workspace}.json"
        head.unlink()
        head.mkdir()   # a folder where the head file should be: writing it fails
        stored = self.put("brief", mode="guided")
        self.assertIn("head copy could not be written", stored["warnings"][0])
        self.assertTrue((self.folder / "documents" / f"{stored['id']}.json").is_file())
        report = self.call("verify")
        self.assertFalse(report["ok"])
        self.assertIn("head copy is unreadable", " ".join(report["problems"]))

    def test_a_tampered_document_type_in_the_journal_is_not_fatal(self):
        stored = self.put("brief", mode="guided")
        path = self.folder / "journal" / f"{stored['seq']:06d}.json"
        entry = read_json(path)
        entry["doc_type"] = ["brief"]
        path.write_text(json.dumps(entry), "utf-8")
        self.put("brief", mode="autonomous")
        self.assertFalse(self.call("verify")["ok"])

    def test_a_folder_without_journal_is_not_a_workspace(self):
        bare = self.root / "edit" / "bare"
        bare.mkdir()
        with self.assertRaisesRegex(ToolError, "call action init"):
            self.call("list", folder=bare)

    def test_each_action_takes_only_its_arguments(self):
        self.refused("takes workspace, document", self.call, "put")
        self.refused("takes workspace, id", self.call, "get", id="abc", document={})
        self.refused("takes workspace, ids", self.call, "export")

    # Validation

    def test_unknown_fields_are_refused_except_inside_opaque_objects(self):
        self.refused("unexpected fields: colour", self.put, "brief", mode="guided", colour="red")
        self.refused(r"budget has unexpected fields: hours", self.put, "brief", mode="guided", budget={"hours": 3})
        self.refused("unexpected fields: weight", self.material, {"kind": "hook", "by": "model", "source": self.source(), "time": 1, "weight": 2})
        fx = {"tokens": {"accent": "#ff8800"}, "limits": {"mode": "enforce", "anything": [1, {"deep": True}]}}
        stored = self.intention(fx=fx, experimental={"trial": {"x": [1, 2]}})
        document = self.call("get", id=stored["id"])["document"]
        self.assertEqual((document["fx"], document["experimental"]), (fx, {"trial": {"x": [1, 2]}}))

    def test_a_brief_records_the_media_transfer_setting(self):
        os.environ.pop("CUTBRIDGE_MEDIA_TRANSFER", None)
        first = self.put("brief", mode="guided")
        self.assertEqual(self.call("get", id=first["id"])["document"]["media_transfer"], "none")
        os.environ["CUTBRIDGE_MEDIA_TRANSFER"] = "session_model"
        stored = self.put("brief", mode="guided", supersedes=first["id"])   # one live brief per workspace
        self.assertEqual(self.call("get", id=stored["id"])["document"]["media_transfer"], "session_model")
        self.refused("written by the server", self.put, "brief", mode="guided", media_transfer="external_allowed")

    def test_server_fields_types_and_headers_are_checked(self):
        self.refused("written by the server", self.put, "brief", mode="guided", id="abc")
        self.refused("written by CutBridge itself", self.put, "profile", target=self.source(), rate="30/1")
        self.refused("needs cutbridge_doc", self.call, "put", document={"mode": "guided"})
        self.refused("must be one of", self.call, "put", document={"cutbridge_doc": {"type": "memo", "version": 1}})
        self.refused("is required", self.put, "brief")

    def test_size_caps(self):
        self.refused("4097 characters", self.put, "brief", mode="guided", request="x" * 4097)
        self.refused("at most 262144 bytes", self.put, "brief", mode="guided", constraints=["x" * 4096] * 64)
        journal = self.files()
        with self.assertRaisesRegex(ToolError, "at most 16384 bytes"):
            self.call("journal", entry={"kind": "decision", "text": "\U0001F600" * 4096})
        self.assertEqual(self.files(), journal)

    def test_non_finite_numbers_and_unpaired_surrogates_are_refused(self):
        self.refused("finite numbers", self.put, "brief", mode="guided", experimental={"x": float("nan")})
        self.refused("unpaired surrogate", self.put, "brief", mode="guided", request="\ud800")

    def test_identifiers_follow_the_shared_pattern(self):
        self.refused("invalid format", self.call, "get", id="Bad-Id")
        stored = self.material()
        self.assertRegex(stored["id"], direction.ID_PATTERN)
        self.assertEqual(stored["assigned"]["items"], [stored["id"] + "_i1"])

    # Material

    def test_material_items_need_a_source_and_a_place(self):
        self.refused("needs a source and a frame or a time", self.material, {"kind": "moment", "by": "user", "source": self.source()})
        self.refused("need a source", self.material, {"kind": "speech", "by": "measure", "time": 1})
        self.refused("range.end must be greater", self.material, {"kind": "music_section", "by": "measure", "source": self.source(), "range": {"start": 2, "end": 2}})
        self.refused("inside the frame", self.material, {"kind": "hook", "by": "model", "source": self.source(), "time": 1,
                                                          "roi": {"x": 0.5, "y": 0, "width": 0.6, "height": 0.5}})
        self.material({"kind": "source_limit", "by": "user", "text": "Compressed recording."})

    def test_file_identity_must_match_the_disk(self):
        for change, pattern in (({"bytes": 1}, "does not match"), ({"modified_ns": "1"}, "does not match"),
                                ({"modified_ns": 1}, "must be a string")):
            with self.subTest(change=change):
                self.refused(pattern, self.material, {"kind": "moment", "by": "user", "source": {**self.source(), **change}, "time": 1})

    def test_times_are_checked_against_the_media(self):
        moment = {"kind": "moment", "by": "measure", "source": self.source()}
        self.refused("past the end", self.material, {**moment, "time": 10.0})
        self.refused("range ends past", self.material, {**moment, "time": 1, "range": {"start": 9, "end": 10.5}})
        self.refused("frame 300 lies past", self.material, {**moment, "frame": 300})
        self.refused("disagree", self.material, {**moment, "frame": 30, "time": 2.0})
        self.refused("variable frame rate", self.material, {**moment, "frame": 3}, media=info(variable=True))
        stored = self.material({**moment, "time": 4.0}, media=info(variable=True))
        self.assertIn("variable frame rate", stored["warnings"][0])
        self.material({**moment, "frame": 299, "time": 9.97, "range": {"start": 9, "end": 10}})
        self.material({**moment, "frame": 3}, media=info(fps=29.97002997))   # 30000/1001

    def test_an_unreadable_duration_refuses_the_item(self):
        moment = {"kind": "moment", "by": "measure", "source": self.source(), "time": 1}
        with patch("cutbridge.media.info", side_effect=ToolError("ffprobe was not found on PATH. Nothing was installed.")):
            self.refused("could not be read", self.put, "material", items=[moment])

    @unittest.skipUnless(HAVE_FFMPEG, "ffmpeg and ffprobe are not on PATH")
    def test_times_against_a_real_synthetic_clip(self):
        clip = self.root / "edit" / "bars.mp4"
        subprocess.run([shutil.which("ffmpeg"), "-v", "error", "-f", "lavfi", "-i", "testsrc=size=160x90:rate=30:duration=2",
                        "-pix_fmt", "yuv420p", str(clip)], check=True, capture_output=True, timeout=60)
        moment = {"kind": "moment", "by": "measure", "source": self.source(clip)}
        self.put("material", items=[{**moment, "frame": 30, "time": 1.0}])
        self.refused("past the end", self.put, "material", items=[{**moment, "time": 2.5}])
        self.refused("frame 60 lies past", self.put, "material", items=[{**moment, "frame": 60}])

    # Other documents

    def test_findings_need_range_and_evidence_and_respect_declared_choices(self):
        stored = self.intention(declared_choices=[{"text": "Cuts off the beat in the chase."}])
        choice = stored["assigned"]["declared_choices"][0]
        finding = {"register": "coherence", "status": "intent_gap", "range": {"domain": "render", "start": 10, "end": 20},
                   "evidence": {"kind": "frame", "ref": "frame 12"}, "text": "The chase reads as calm."}
        evaluator = {"blind": True}
        self.refused("range is required", self.put, "evaluation", level="sequence", evaluator=evaluator,
                     findings=[{key: value for key, value in finding.items() if key != "range"}])
        self.refused("evidence is required", self.put, "evaluation", level="sequence", evaluator=evaluator,
                     findings=[{key: value for key, value in finding.items() if key != "evidence"}])
        self.refused("cannot be an integrity error", self.put, "evaluation", level="sequence", evaluator=evaluator,
                     findings=[{**finding, "status": "integrity", "declared_choice": choice}])
        self.refused("not one of the intentions' declared_choices", self.put, "evaluation", level="sequence", evaluator=evaluator,
                     findings=[{**finding, "declared_choice": stored["id"]}])
        self.refused("must be a number|unexpected fields: score", self.put, "evaluation", level="edit", evaluator=evaluator,
                     appraisals=[{"text": "Lively.", "by": "agent", "score": 8}])
        self.put("evaluation", level="sequence", evaluator=evaluator, findings=[{**finding, "declared_choice": choice, "status": "signal"}])

    def test_timeline_ranges_follow_the_sealed_intention(self):
        finding = {"register": "technical", "status": "signal", "range": {"domain": "timeline", "start": 0, "end": 900},
                   "evidence": {"kind": "measure", "ref": "cuts"}, "text": "Long shot."}
        stored = self.put("evaluation", level="edit", evaluator={"blind": False}, findings=[finding])
        self.assertIn("range not checked", stored["warnings"][0])
        intention = self.intention()
        self.call("seal", id=intention["id"], timeline={"rate": "60000/1001", "length": 600})
        self.refused("past the declared timeline", self.put, "evaluation", level="edit", evaluator={"blind": False}, findings=[finding])

    def test_references_must_exist_with_the_right_type(self):
        brief = self.put("brief", mode="autonomous")
        self.refused("is not in this workspace", self.put, "proposal", scope="edit", kind="structure", starting_point="The music.", targets=["abc"])
        self.refused("must be a proposal", self.put, "sketch", proposal=brief["id"], output=self.source())
        self.refused("no proposal", self.put, "proposal", scope="edit", kind="structure", starting_point="x", supersedes=brief["id"])
        proposal = self.put("proposal", scope="edit", kind="structure", starting_point="The music.", targets=[brief["id"]])
        sketch = self.put("sketch", proposal=proposal["id"], output=self.source(), kind="vegas_render", export_mode_at_render="approval")
        self.put("evaluation", level="edit", evaluator={"blind": True}, compared=[proposal["id"], sketch["id"]],
                 appraisals=[{"text": "The second breathes more.", "by": "evaluator",
                              "comparison": {"pair": [proposal["id"], sketch["id"]], "preference": sketch["id"]}}])
        self.refused("must be one of its pair", self.put, "evaluation", level="edit", evaluator={"blind": True},
                     appraisals=[{"text": "x", "by": "agent", "comparison": {"pair": [proposal["id"], sketch["id"]], "preference": brief["id"]}}])

    def test_versions(self):
        self.refused("newer than this CutBridge", self.call, "put", document={"cutbridge_doc": {"type": "brief", "version": 9}, "mode": "guided"})
        stored = self.put("brief", mode="guided")
        with patch.dict(direction.VERSIONS, {"brief": (1, 2), "kit": (1, 2)}):
            self.assertEqual(self.call("get", id=stored["id"])["document"]["mode"], "guided")   # version n-1 is still read
            self.refused("write kit version 2", self.put, "kit", name="Night")
            self.put("brief", mode="guided", supersedes=stored["id"])   # 1.5.0: a 1.4 client may keep writing its version of a brief (STILL_WRITTEN)
        path = self.folder / "documents" / f"{stored['id']}.json"
        document = read_json(path)
        document["cutbridge_doc"]["version"] = 9
        path.write_text(json.dumps(document), "utf-8")
        with self.assertRaisesRegex(ToolError, "version 9 is newer"):
            self.call("get", id=stored["id"])

    def test_review_feedback_form(self):
        form = {"v": 1, "item_id": "glow_02", "decision": "revise", "notes": "Less bloom on the faces.", "changes": {"strength": 0.5}}
        self.assertEqual(direction.review_form(form), form)
        self.assertEqual(direction.review_form({**form, "decision": "accept"}, by_agent=False)["decision"], "accept")
        for bad, pattern in (({**form, "decision": "accept"}, "user's word"), ({**form, "v": 2}, "at most 1"),
                             ({**form, "extra": 1}, "unexpected fields"), ({**form, "item_id": "Glow-2"}, "invalid format")):
            with self.subTest(bad=bad), self.assertRaisesRegex(ToolError, pattern):
                direction.review_form(bad)

    def test_server_written_types_have_a_schema(self):
        validate({"cutbridge_doc": {"type": "case", "version": 1}, "user_words": "Too flashy here.", "scope": "effect_item"},
                 direction.schema("case"))
        with self.assertRaisesRegex(ToolError, "user_words is required"):
            validate({"cutbridge_doc": {"type": "case", "version": 1}, "scope": "edit"}, direction.schema("case"))
        validate({"cutbridge_doc": {"type": "profile", "version": 1}, "target": self.source(), "rate": "30000/1001", "tracks": {}},
                 direction.schema("profile"))

    # Storage

    def test_documents_are_never_overwritten_and_change_by_supersession(self):
        first = self.put("brief", mode="guided")
        path = self.folder / "documents" / f"{first['id']}.json"
        content = path.read_bytes()
        second = self.put("brief", mode="collaborative", supersedes=first["id"])
        self.assertEqual(path.read_bytes(), content)
        self.assertEqual(self.call("get", id=first["id"])["superseded_by"], second["id"])
        self.refused("already superseded", self.put, "brief", mode="autonomous", supersedes=first["id"])
        listed = {item["id"]: item for item in self.call("list", type="brief")["documents"]}
        self.assertEqual(listed[second["id"]]["supersedes"], first["id"])
        stray = self.folder / "documents" / "ffffffffffffffff.json"
        stray.write_text('{"keep": true}', "utf-8")
        with patch("cutbridge.direction.new_id", return_value="ffffffffffffffff"), self.assertRaisesRegex(ToolError, "nothing was overwritten"):
            self.put("brief", mode="guided", supersedes=second["id"])
        self.assertEqual(stray.read_text("utf-8"), '{"keep": true}')

    def test_the_journal_is_read_again_only_for_new_or_changed_entries(self):
        for text in ("One.", "Two."):
            self.call("journal", entry={"kind": "decision", "text": text})
        workspace = direction.Workspace(self.folder, self.bridge.home)
        self.assertEqual(len(workspace.entries()), 3)
        with patch("cutbridge.direction.read_json", wraps=direction.read_json) as reads:
            self.assertEqual(len(workspace.entries()), 3)
        self.assertEqual(reads.call_count, 0)
        with direction.Workspace(self.folder, self.bridge.home).lock():   # another process appends an entry
            direction.Workspace(self.folder, self.bridge.home).append({"kind": "decision", "text": "Three."}, {"agent": "test"})
        with patch("cutbridge.direction.read_json", wraps=direction.read_json) as reads:
            self.assertEqual([entry["seq"] for entry in workspace.entries()], [1, 2, 3, 4])
        self.assertEqual(reads.call_count, 1)
        entry = self.folder / "journal" / "000003.json"   # an edited entry is read again, never served from the cache
        entry.write_text(entry.read_text("utf-8").replace("Two.", "Changed text!"), "utf-8")
        self.assertIn("Changed text!", [item.get("text") for item in workspace.entries()])
        partial = self.folder / "journal" / "000009.json"   # a write that stopped half way is skipped, then read once complete
        partial.write_text('{"seq": 9, "kind": "dec', "utf-8")
        self.assertNotIn(9, [item["seq"] for item in workspace.entries()])
        partial.write_text(json.dumps({"seq": 9, "kind": "decision", "text": "Late.", "author": {}, "utc": "x", "prev_hash": "x"}), "utf-8")
        self.assertIn(9, [item["seq"] for item in workspace.entries()])

    def test_the_journal_cache_is_right_after_a_second_process_writes_and_after_a_hand_edit_or_removal(self):
        workspace = direction.Workspace(self.folder, self.bridge.home)
        self.call("journal", entry={"kind": "decision", "text": "One."})
        self.assertEqual([item["seq"] for item in workspace.entries()], [1, 2])
        code = ("import sys\nfrom pathlib import Path\nfrom cutbridge import direction\n"
                "ws = direction.Workspace(Path(sys.argv[1]), Path(sys.argv[2]))\n"
                "with ws.lock():\n    ws.append({'kind': 'decision', 'text': 'Second process.'}, {'agent': 'test'})\n")
        subprocess.run([sys.executable, "-c", code, str(self.folder), str(self.bridge.home)], cwd=Path(__file__).resolve().parents[1],
                       check=True, capture_output=True, env={**os.environ})   # a real second process appends entry 3
        with patch("cutbridge.direction.read_json", wraps=direction.read_json) as reads:
            self.assertEqual([item["seq"] for item in workspace.entries()], [1, 2, 3])
        self.assertEqual(reads.call_count, 1)   # only the entry the other process wrote is read
        entry = self.folder / "journal" / "000002.json"
        before = entry.stat()
        entry.write_text(entry.read_text("utf-8").replace("One.", "Ona."), "utf-8")   # same size: the new modification time tells it apart
        os.utime(entry, ns=(before.st_atime_ns, before.st_mtime_ns + 5_000_000_000))
        self.assertIn("Ona.", [item.get("text") for item in workspace.entries()])
        (self.folder / "journal" / "000003.json").unlink()   # removed by hand: gone from the cache and from the index
        self.assertEqual([item["seq"] for item in workspace.entries()], [1, 2])

    def test_a_put_that_names_no_sub_item_reads_no_other_document(self):
        """A put's cost must not grow with the documents already stored: sub-items are read only for a reference to one."""
        for number in range(12):
            self.material({"kind": "speech", "by": "user", "text": f"Passage {number}"})
        with patch("cutbridge.direction.read_json", wraps=direction.read_json) as reads:
            self.material({"kind": "speech", "by": "user", "text": "Last one."})
        self.assertEqual([call.args[0] for call in reads.call_args_list if "documents" in str(call.args[0])], [])
        self.assertEqual(len(self.call("list", type="material")["documents"]), 13)

    def test_a_readable_case_without_an_id_is_skipped_with_a_warning(self):
        folder = direction.memory_folder(self.bridge)
        (folder / "noid.json").write_text(json.dumps({"cutbridge_doc": {"type": "case", "version": 2}, "user_words": "sans id"}), "utf-8")
        reply = self.bridge.call("cutbridge_memory", {"action": "list"})
        self.assertEqual(reply["cases"], [])
        self.assertIn("noid.json: skipped (no case id).", reply["warnings"])

    def test_outside_modification_is_reported(self):
        stored = self.material()
        path = self.folder / "documents" / f"{stored['id']}.json"
        document = read_json(path)
        self.assertFalse(self.call("get", id=stored["id"])["modified_outside_cutbridge"])
        self.assertEqual(len(self.call("export", ids=stored["assigned"]["items"])["moments"]), 1)
        document["items"][0]["time"] = 2.0
        path.write_text(json.dumps(document), "utf-8")
        self.assertTrue(self.call("get", id=stored["id"])["modified_outside_cutbridge"])
        self.refused("unmodified material", self.call, "export", ids=stored["assigned"]["items"])
        path.write_text('{"a": 1, "a": 2}', "utf-8")   # duplicate keys are refused by the strict reader
        self.assertTrue(self.call("get", id=stored["id"])["modified_outside_cutbridge"])

    def test_export_gives_c1_moment_forms(self):
        stored = self.material({"kind": "moment", "by": "measure", "source": self.source(), "frame": 45, "time": 1.5,
                                "roi": {"x": 0.1, "y": 0.2, "width": 0.3, "height": 0.4}},
                               {"kind": "candidate", "by": "model", "source": self.source(), "time": 3.25},
                               {"kind": "music_section", "by": "measure", "source": self.source(), "range": {"start": 0, "end": 4}})
        moment, candidate, section = stored["assigned"]["items"]
        forms = self.call("export", ids=[moment, candidate])["moments"]
        self.assertEqual(forms[0], {"v": 1, "id": moment, "source": self.source(), "frame": 45,
                                    "roi": {"x": 0.1, "y": 0.2, "width": 0.3, "height": 0.4}})
        self.assertEqual(forms[1], {"v": 1, "id": candidate, "source": self.source(), "time": 3.25})
        self.assertIsInstance(forms[0]["source"]["modified_ns"], str)
        self.refused("is not a moment", self.call, "export", ids=[section])
        self.refused("is not a moment", self.call, "export", ids=["abc"])

    # Seal and amend

    def test_seal_without_vegas_sends_no_job(self):
        stored = self.intention(sequences=[{"range": {"start": 0, "end": 300}, "purpose": "Set the place."}])
        self.refused("pass timeline", self.call, "seal", id=stored["id"])
        self.refused("past the timeline", self.call, "seal", id=stored["id"], timeline={"rate": "30/1", "length": 200})
        sealed = self.call("seal", id=stored["id"], timeline={"rate": "120000/2002", "length": 600})
        self.assertEqual(sealed["vegas"], {"state": "disconnected"})
        self.assertEqual(sealed["timeline"], {"rate": "60000/1001", "length": 600})
        self.refused("already sealed", self.call, "seal", id=stored["id"], timeline={"rate": "30/1", "length": 600})
        self.refused("use action amend", self.put, "intention", stance="Fast.", supersedes=stored["id"])
        self.assertEqual(self.call("get", id=stored["id"])["sealed"]["kind"], "seal")
        self.assertEqual(self.requests(), [])

    def test_seal_records_the_declared_project_and_compares_the_token(self):
        self.online()
        first, second = self.intention(), self.intention()
        self.refused("VEGAS is connected", self.call, "seal", id=first["id"])
        sealed = self.call("seal", id=first["id"], project_token=TOKEN, expected_revision=REV)
        self.assertEqual(sealed["vegas"], {"state": "connected", "declared_by": "agent", "project_token": TOKEN,
                                           "revision": REV, "token_matches_heartbeat": True})
        stale = self.call("seal", id=second["id"], project_token="f" * 32, expected_revision=REV)
        self.assertFalse(stale["vegas"]["token_matches_heartbeat"])
        self.assertIn("stale", stale["warnings"][0])
        self.assertEqual(self.requests(), [])

    def test_amend_replaces_a_sealed_intention_and_marks_late_ones(self):
        first = self.intention()
        self.refused("not sealed", self.call, "amend", document={"cutbridge_doc": {"type": "intention", "version": 1}, "stance": "x", "supersedes": first["id"]})
        self.call("seal", id=first["id"])
        self.refused("amend needs supersedes", self.call, "amend", document={"cutbridge_doc": {"type": "intention", "version": 1}, "stance": "x"})
        self.refused("applies to intentions", self.call, "amend", document={"cutbridge_doc": {"type": "brief", "version": 1}, "mode": "guided"})
        early = self.call("amend", document={"cutbridge_doc": {"type": "intention", "version": 1}, "stance": "Slower.", "supersedes": first["id"]})
        self.assertFalse(early["late"])
        evaluation = self.put("evaluation", level="edit", evaluator={"blind": True})
        late = self.call("amend", document={"cutbridge_doc": {"type": "intention", "version": 1}, "stance": "Darker.", "supersedes": early["id"]})
        self.assertTrue(late["late"])
        entry = read_json(self.folder / "journal" / f"{late['seal_seq']:06d}.json")
        self.assertEqual((entry["kind"], entry["refs"], entry["late"]), ("amend", [late["id"], evaluation["id"]], True))
        self.assertTrue(self.call("get", id=late["id"])["sealed"]["late"])

    # Journal

    def test_journal_entries_chain_and_verify(self):
        self.put("brief", mode="guided", request="A tense two-minute edit.")
        stored = self.intention()
        written = self.call("journal", entry={"kind": "decision", "text": "Keep the long take.", "refs": [stored["id"]], "revision": REV})
        self.refused("is not in this workspace", self.call, "journal", entry={"kind": "doubt", "text": "x", "refs": ["abc"]})
        self.refused("must be one of", self.call, "journal", entry={"kind": "put", "text": "x"})
        entries = [read_json(path) for path in sorted((self.folder / "journal").iterdir())]
        self.assertEqual([entry["seq"] for entry in entries], [1, 2, 3, 4])
        self.assertEqual(written, {"seq": 4, "hash": direction.digest(entries[-1])})
        for previous, entry in zip(entries, entries[1:]):
            self.assertEqual(entry["prev_hash"], direction.digest(previous))
        report = self.call("verify")
        self.assertEqual((report["ok"], report["entries"], report["documents"], report["problems"]), (True, 4, 2, []))
        self.assertIn("not tamper-proof", report["limit"])

    def tampered(self, name, change):
        folder = self.workspace(name)
        brief = self.put("brief", folder=folder, mode="guided")
        for text in ("one", "two", "three"):
            self.call("journal", folder=folder, entry={"kind": "checkpoint", "text": text})
        change(folder, folder / "journal", brief["id"])
        report = self.call("verify", folder=folder)
        self.assertFalse(report["ok"])
        return " | ".join(report["problems"])

    def test_verify_detects_each_tampering_case(self):
        def edit(path, **fields):
            entry = read_json(path)
            entry.update(fields)
            path.write_text(json.dumps(entry), "utf-8")

        def insert(folder, journal, _):
            for number in (5, 4, 3):
                (journal / f"{number:06d}.json").rename(journal / f"{number + 1:06d}.json")
            shutil.copy(journal / "000002.json", journal / "000003.json")

        def swap(folder, journal, _):
            a, b = journal / "000003.json", journal / "000004.json"
            text = a.read_text("utf-8")
            a.write_text(b.read_text("utf-8"), "utf-8")
            b.write_text(text, "utf-8")

        def head(folder, journal, _):
            (self.bridge.home / "direction" / f"{read_json(journal / '000001.json')['workspace']}.json").unlink()

        cases = {
            "edited middle entry": (lambda folder, journal, _: edit(journal / "000003.json", text="ONE"), "does not follow entry 3"),
            "edited last entry": (lambda folder, journal, _: edit(journal / "000005.json", text="THREE"), "head copy"),
            "removed middle entry": (lambda folder, journal, _: (journal / "000003.json").unlink(), "entry 3 is missing"),
            "removed last entry": (lambda folder, journal, _: (journal / "000005.json").unlink(), "head copy records entry 5"),
            "inserted entry": (insert, "says seq 2"),
            "reordered entries": (swap, "says seq 4"),
            "missing head copy": (head, "head copy is missing"),
            "edited document": (lambda folder, journal, brief: (folder / "documents" / f"{brief}.json").write_text('{"mode":"x"}', "utf-8"),
                                "modified outside CutBridge"),
            "unjournaled document": (lambda folder, journal, _: (folder / "documents" / "aaaaaaaaaaaaaaaa.json").write_text("{}", "utf-8"),
                                     "has no journal entry"),
            "stray journal file": (lambda folder, journal, _: (journal / "notes.txt").write_text("x", "utf-8"), "not a journal entry name"),
            "removed documents folder": (lambda folder, journal, _: shutil.rmtree(folder / "documents"), "documents folder is missing"),
        }
        for index, (case, (change, expected)) in enumerate(cases.items()):
            with self.subTest(case=case):
                self.assertIn(expected, self.tampered(f"t{index}", change))

    def test_concurrent_appends_get_distinct_sequence_numbers(self):
        errors = []

        def work(name):
            try:
                for index in range(8):
                    self.call("journal", entry={"kind": "checkpoint", "text": f"{name} {index}"})
            except Exception as error:   # reported below; a thread cannot fail the test itself
                errors.append(error)

        threads = [threading.Thread(target=work, args=(name,)) for name in ("a", "b")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(sorted(path.name for path in (self.folder / "journal").iterdir()), [f"{n:06d}.json" for n in range(1, 18)])
        self.assertTrue(self.call("verify")["ok"])

    # Author and determinism

    def test_author_is_recorded_as_declared(self):
        author = {"agent": "Claude Code", "model": "test-model", "model_source": "agent_reported"}
        stored = self.call("put", author=author, document={"cutbridge_doc": {"type": "brief", "version": 1}, "mode": "guided"})
        document = self.call("get", id=stored["id"])["document"]
        self.assertEqual(document["author"], author)
        self.assertEqual(read_json(self.folder / "journal" / f"{stored['seq']:06d}.json")["author"], author)
        anonymous = self.put("brief", mode="guided", supersedes=stored["id"])   # a CLI call has no MCP session, so no model
        self.assertEqual(read_json(self.folder / "journal" / f"{anonymous['seq']:06d}.json")["author"], {"agent": "cli"})

    def test_canonical_hash_is_fixed(self):
        value = {"b": [1, 2.5, "café", 1e-7], "a": {"z": True, "y": None}}
        self.assertEqual(direction.canonical(value), '{"a":{"y":null,"z":true},"b":[1,2.5,"café",1e-07]}'.encode("utf-8"))
        # Same on Python 3.10 and 3.14 (CI matrix): sorted keys, no spaces, UTF-8, repr floats.
        self.assertEqual(direction.digest(value), "c6c52f3ab281722c3f41d40fd7f6c166bb8824bc6ed48c45e5156303adc3ff14")


class MemoryTests(unittest.TestCase):
    """The user's cases (step D3): capture only, in the user's words."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop("CUTBRIDGE_MEMORY", None)
        self.bridge = Bridge(Path(self.temp.name) / "work" / "bridge")
        self.folder = Path(self.temp.name) / "work" / "memory"

    def memory(self, action, author=None, **arguments):
        return self.bridge.call("cutbridge_memory", {"action": action, **arguments}, author=author)

    def add(self, **fields):
        return self.memory("add", case={"cutbridge_doc": {"type": "case", "version": 1}, **fields})

    def test_a_case_needs_the_users_words_and_defaults_to_this_video(self):
        with self.assertRaisesRegex(ToolError, "user_words is required"):
            self.add(scope="edit", context="The chase.")
        self.assertEqual(list(self.folder.glob("*.json")) if self.folder.exists() else [], [])
        stored = self.memory("add", author={"agent": "test"}, case={"cutbridge_doc": {"type": "case", "version": 1},
                                                                  "user_words": "Trop de flashs ici.", "scope": "sequence"})
        self.assertEqual(stored["applies_to"], "this_video")
        case = read_json(self.folder / f"{stored['id']}.json")
        self.assertEqual((case["user_words"], case["author"], case["applies_to"]), ("Trop de flashs ici.", {"agent": "test"}, "this_video"))
        for fields, pattern in (({"user_words": "x", "id": "abc"}, "written by the server"), ({"user_words": "x", "rating": 4}, "unexpected fields"),
                                ({"user_words": "x", "scope": "edit", "decision": "accept"}, "effect_item takes"),
                                ({"user_words": "x", "scope": "effect_item", "decision": "revise"}, "effect_item takes")):
            with self.subTest(fields=fields), self.assertRaisesRegex(ToolError, pattern):
                self.add(**fields)

    def test_a_case_over_the_size_cap_is_refused(self):
        with self.assertRaisesRegex(ToolError, "at most 262144 bytes"):
            self.add(user_words="x", before_after={"notes": ["y" * 4000] * 70})
        self.assertEqual(list(self.folder.glob("*.json")), [])

    def test_list_get_narrow_and_delete(self):
        wide = self.add(user_words="Keep the game sound under the music.", scope="edit", applies_to="always")
        other = self.add(user_words="Too dark.", scope="sequence")
        self.assertEqual({case["id"] for case in self.memory("list")["cases"]}, {wide["id"], other["id"]})
        self.assertEqual([case["id"] for case in self.memory("list", scope="edit")["cases"]], [wide["id"]])
        self.assertEqual(self.memory("narrow", id=wide["id"], applies_to="similar_context")["applies_to"], "similar_context")
        self.assertEqual(self.memory("get", id=wide["id"])["case"]["applies_to"], "similar_context")
        with self.assertRaisesRegex(ToolError, "narrow only goes towards this_video"):
            self.memory("narrow", id=other["id"], applies_to="always")
        self.assertTrue(self.memory("delete", id=other["id"])["deleted"])
        self.assertFalse((self.folder / f"{other['id']}.json").exists())
        with self.assertRaisesRegex(ToolError, "no case"):
            self.memory("get", id=other["id"])

    def test_effect_item_cases_export_as_c5_reviews(self):
        accepted = self.add(user_words="Ce glow-là, je le garde.", scope="effect_item", item_id="glow_02", decision="accept")
        revised = self.add(user_words="Moins fort sur les visages.", scope="effect_item", item_id="glow_03", decision="revise",
                           changes={"strength": 0.5})
        plain = self.add(user_words="Bien.", scope="edit")
        reviews = self.memory("export", ids=[accepted["id"], revised["id"]])["reviews"]
        self.assertEqual(reviews, [{"v": 1, "item_id": "glow_02", "decision": "accept", "notes": "Ce glow-là, je le garde."},
                                   {"v": 1, "item_id": "glow_03", "decision": "revise", "notes": "Moins fort sur les visages.",
                                    "changes": {"strength": 0.5}}])
        with self.assertRaisesRegex(ToolError, "only those export as C5"):
            self.memory("export", ids=[plain["id"]])

    def test_the_memory_folder_follows_cutbridge_memory(self):
        chosen = Path(self.temp.name) / "my memory"
        os.environ["CUTBRIDGE_MEMORY"] = str(chosen)
        stored = self.add(user_words="Plus court.")
        self.assertTrue((chosen / f"{stored['id']}.json").is_file())
        os.environ["CUTBRIDGE_MEMORY"] = "relative"
        with self.assertRaisesRegex(ToolError, "absolute"):
            self.add(user_words="x")

    def test_list_warns_on_unreadable_oversized_and_non_object_cases_without_creating_folder(self):
        import cutbridge.bridge as bridge_module
        os.environ.pop("CUTBRIDGE_HOME", None)
        missing_sidecar = Path(self.temp.name) / "missing" / "CutBridge.home"
        with patch.object(bridge_module, "sidecar_path", return_value=missing_sidecar):
            empty = self.memory("list")
        self.assertEqual(empty, {"cases": [], "folder": str(self.folder)})
        self.assertFalse(self.folder.exists())
        kept = self.add(user_words="Keep the bass clean.", scope="edit")
        (self.folder / "broken.json").write_text("{not json", "utf-8")
        (self.folder / "notobj.json").write_text("[1, 2]", "utf-8")
        (self.folder / "oversized.json").write_text('{"x":"' + "a" * (direction.MAX_DOCUMENT * 2 + 16) + '"}', "utf-8")
        with patch.object(bridge_module, "sidecar_path", return_value=missing_sidecar):
            listed = self.memory("list")
        self.assertEqual([case["id"] for case in listed["cases"]], [kept["id"]])
        joined = "\n".join(listed.get("warnings", []))
        for name in ("broken.json", "notobj.json", "oversized.json"):
            self.assertIn(name, joined)

    def test_list_warns_when_connector_home_differs_without_cutbridge_memory(self):
        import cutbridge.bridge as bridge_module
        os.environ.pop("CUTBRIDGE_HOME", None)
        old_home = Path(self.temp.name) / "old-clone" / "work" / "bridge"
        sidecar = Path(self.temp.name) / "CutBridge.home"
        sidecar.write_text(str(old_home), "utf-8")
        with patch.object(bridge_module, "sidecar_path", return_value=sidecar):
            listed = self.memory("list")
        joined = "\n".join(listed.get("warnings", []))
        self.assertIn(str(old_home.parent / "memory"), joined)
        self.assertIn("CUTBRIDGE_MEMORY", joined)
        # Also warns when a stale heartbeat in this folder came from a moved home, even with no sidecar.
        missing_sidecar = Path(self.temp.name) / "missing" / "CutBridge.home"
        moved_home = Path(self.temp.name) / "moved-clone" / "work" / "bridge"
        write_json(self.bridge.home / "heartbeat.json", {"connector": "VEGAS", "version": bridge_module.EXPECTED_CONNECTOR,
                   "updated_utc": "2020-01-01T00:00:00Z", "busy": False, "home": str(moved_home)})
        with patch.object(bridge_module, "sidecar_path", return_value=missing_sidecar):
            moved = self.memory("list")
        self.assertIn(str(moved_home.parent / "memory"), "\n".join(moved.get("warnings", [])))
        # Pinning CUTBRIDGE_MEMORY suppresses the moved-home warning.
        os.environ["CUTBRIDGE_MEMORY"] = str(Path(self.temp.name) / "pinned")
        with patch.object(bridge_module, "sidecar_path", return_value=sidecar):
            pinned = self.memory("list")
        self.assertNotIn("warnings", pinned)


class JournalGapTests(unittest.TestCase):
    """Audit memory-brief-context safety: an unreadable entry in the middle must be visible to every document's lookup (A8, B6)."""

    def test_an_unreadable_entry_marks_every_document_as_unconfirmed_and_a_listing_shows_the_full_length(self):
        with tempfile.TemporaryDirectory() as tmp:
            home, folder = Path(tmp) / "home", Path(tmp) / "ws"
            home.mkdir()
            direction.init(folder, home, "t")
            journal = folder / "journal"
            (journal / "000002.json").write_text(json.dumps({"seq": 2, "kind": "put", "refs": ["doc1"], "doc_type": "brief", "hash": "h"}), "utf-8")
            (journal / "000003.json").write_text("{not json", "utf-8")
            (journal / "000004.json").write_text(json.dumps({"seq": 4, "kind": "seal", "refs": ["doc1"]}), "utf-8")
            docs = direction.Workspace(folder, home).index()
            self.assertEqual(docs["doc1"]["journal_gap"], [3])
        self.assertTrue(direction._listed_words("x" * 300)["user_words_truncated"])
        self.assertNotIn("user_words_truncated", direction._listed_words("short"))


if __name__ == "__main__":
    unittest.main()
