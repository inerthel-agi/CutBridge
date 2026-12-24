"""Editorial memory, version 2 (lot A): legacy cases, scope, corrections, resolution, lifecycle, patterns and the library.

Simulated on temporary folders: no VEGAS, no media. The memory folder is pinned with CUTBRIDGE_MEMORY; fixtures are written by hand.
"""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cutbridge import direction, preferences
from cutbridge.bridge import Bridge, write_json
from cutbridge.schemas import ToolError

ROOT = Path(__file__).resolve().parents[1]
LEGACY_ROOT = ROOT / "tests" / "legacy-1.4"   # frozen output of the 1.4.0 CLI (see README.md there)

# Anonymized 1.4 cases, as the 1.4 writer stored them: one per scope, plus an unreadable file.
LEGACY = {
    "sequence": {"cutbridge_doc": {"type": "case", "version": 1}, "id": "1a2b3c4d5e6f0001", "created_utc": "2026-01-02T10:00:00.000Z",
                 "author": {"agent": "cli"}, "scope": "sequence", "user_words": "Trop de flashs ici, c'est pénible.", "context": "Séquence de la course.",
                 "applies_to": "this_video"},
    "edit": {"cutbridge_doc": {"type": "case", "version": 1}, "id": "1a2b3c4d5e6f0002", "created_utc": "2026-01-03T10:00:00.000Z",
             "author": {"agent": "cli"}, "scope": "edit", "user_words": "Garder le son du jeu sous la musique.", "applies_to": "always"},
    "effect": {"cutbridge_doc": {"type": "case", "version": 1}, "id": "1a2b3c4d5e6f0003", "created_utc": "2026-01-04T10:00:00.000Z",
               "author": {"agent": "cli"}, "scope": "effect_item", "item_id": "glow_02", "decision": "accept",
               "user_words": "Ce glow-là, je le garde.", "applies_to": "this_video"},
}
UNREADABLE = "1a2b3c4d5e6f0004.json"


def digests(folder):
    """Name -> sha256 of every file in the folder (the proof that a read changed nothing)."""
    if not folder.is_dir():
        return {}
    return {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(folder.iterdir()) if path.is_file()}


def tree(folder):
    """Relative path -> sha256 of every file under the folder, subfolders included."""
    return {path.relative_to(folder).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(folder.rglob("*")) if path.is_file()}


class PreferenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop("CUTBRIDGE_OUTPUT_ROOT", None)
        os.environ.pop("CUTBRIDGE_CACHE_DIR", None)
        self.folder = Path(self.temp.name) / "work" / "memory"
        os.environ["CUTBRIDGE_MEMORY"] = str(self.folder)
        self.bridge = Bridge(Path(self.temp.name) / "work" / "bridge")

    def memory(self, action, **arguments):
        return self.bridge.call("cutbridge_memory", {"action": action, **arguments})

    def add(self, words="Une consigne.", **fields):
        return self.memory("add", case={"cutbridge_doc": {"type": "case", "version": 2}, "user_words": words, **fields})

    def case_id(self, words="Une consigne.", **fields):
        return self.add(words, **fields)["id"]

    def resolve(self, context, **arguments):
        return self.memory("resolve", context=context, **arguments)

    def ids(self, result):
        return [row["id"] for row in result["applicable"]]

    def write_case(self, case_id, created, **fields):
        """A fixture written in place: fixed id and time, so that two folders can be compared exactly."""
        folder = Path(os.environ["CUTBRIDGE_MEMORY"])
        folder.mkdir(parents=True, exist_ok=True)
        write_json(folder / f"{case_id}.json", {"cutbridge_doc": {"type": "case", "version": 2}, "id": case_id, "created_utc": created,
                                               "author": {"agent": "test"}, "applies_to": "this_video", **fields})

    def cli(self, root, tool, arguments):
        """One call in a new process of the CLI of the tree at root (1.4 or 1.5); the memory is pinned by the environment. Its JSON reply."""
        done = subprocess.run([sys.executable, "-m", "cutbridge", "--home", str(self.bridge.home), "--call", tool,
                               "--arguments", json.dumps(arguments)], cwd=str(root), env=dict(os.environ), capture_output=True, text=True,
                              encoding="utf-8", timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def workspace(self, name="direction"):
        folder = Path(self.temp.name) / "edit" / name
        folder.mkdir(parents=True)
        self.bridge.call("cutbridge_direction", {"action": "init", "workspace": str(folder)})
        return folder

    def workspace_id(self, folder):
        return direction.Workspace(folder, self.bridge.home).id

    def put(self, folder, document):
        return self.bridge.call("cutbridge_direction", {"action": "put", "workspace": str(folder), "document": document})

    # A1: legacy cases

    def test_legacy_cases_load_unchanged_and_reads_never_write(self):
        self.folder.mkdir(parents=True)
        for case in LEGACY.values():
            (self.folder / f"{case['id']}.json").write_text(json.dumps(case, ensure_ascii=False), "utf-8")
        (self.folder / UNREADABLE).write_text("{not json", "utf-8")
        before = digests(self.folder)
        listed = self.memory("list")
        self.assertEqual({case["id"] for case in listed["cases"]}, {case["id"] for case in LEGACY.values()})
        self.assertTrue(any(UNREADABLE in warning for warning in listed["warnings"]))
        for case in LEGACY.values():
            self.assertEqual(self.memory("get", id=case["id"])["case"], case)
        resolved = self.resolve({"project": "proj1", "sequence": "intro"})
        self.assertEqual(self.ids(resolved), [LEGACY["edit"]["id"]])   # the standing rule only: no subject, so no local case applies
        self.assertEqual(resolved["left_out"]["unscoped"], 2)
        self.assertTrue(any(UNREADABLE in warning for warning in resolved["warnings"]))
        self.memory("patterns")
        self.assertEqual(digests(self.folder), before, "reads changed a file, the unreadable one included")
        self.memory("narrow", id=LEGACY["edit"]["id"], applies_to="similar_context")
        self.assertEqual(self.memory("get", id=LEGACY["edit"]["id"])["case"]["user_words"], LEGACY["edit"]["user_words"])
        self.assertTrue(self.memory("delete", id=LEGACY["effect"]["id"])["deleted"])
        self.assertFalse((self.folder / f"{LEGACY['effect']['id']}.json").exists())

    def legacy_memory(self):
        """The frozen 1.4 cases (tests/legacy-1.4/memory) copied to the memory folder: the same bytes, in a temporary folder."""
        shutil.copytree(LEGACY_ROOT / "memory", self.folder)
        return {case["scope"]: case for case in (json.loads(path.read_text("utf-8")) for path in self.folder.glob("*.json"))}

    def legacy_workspace(self, name="v14"):
        """The frozen 1.4 workspace (tests/legacy-1.4/workspace) in a temporary folder; its head copy in the bridge home, as 1.4 kept it."""
        folder = Path(self.temp.name) / "edit" / name
        shutil.copytree(LEGACY_ROOT / "workspace", folder)
        (self.bridge.home / "direction").mkdir(parents=True, exist_ok=True)
        for head in (LEGACY_ROOT / "head").iterdir():
            shutil.copyfile(head, self.bridge.home / "direction" / head.name)
        return folder

    def test_a_frozen_1_4_workspace_and_memory_are_read_by_15_and_reads_change_no_byte(self):
        """tests/legacy-1.4, written by the 1.4.0 CLI: the three scopes and a workspace with a brief, an intention and a proposal.
        1.5 reads them, each call in its own process, with no byte changed; the user's words come back exactly."""
        stored = self.legacy_memory()
        ids = {scope: case["id"] for scope, case in stored.items()}
        self.assertEqual(set(ids), {"sequence", "edit", "effect_item"})
        self.assertEqual({scope: case["user_words"] for scope, case in stored.items()},
                         {"sequence": "Trop de flashs ici, c'est pénible.", "edit": "Garder le son du jeu sous la musique.",
                          "effect_item": "Ce glow-là, je le garde."})
        (self.folder / UNREADABLE).write_text("{not json", "utf-8")
        workspace = self.legacy_workspace()
        before = {"memory": tree(self.folder), "workspace": tree(workspace), "home": tree(self.bridge.home)}
        listed = self.cli(ROOT, "cutbridge_memory", {"action": "list"})
        self.assertEqual({row["id"] for row in listed["cases"]}, set(ids.values()))
        self.assertTrue(any(UNREADABLE in warning for warning in listed["warnings"]))
        for scope, case_id in ids.items():
            self.assertEqual(self.cli(ROOT, "cutbridge_memory", {"action": "get", "id": case_id})["case"], stored[scope])
        resolved = self.cli(ROOT, "cutbridge_memory", {"action": "resolve", "context": {"project": "proj1"}})
        self.assertEqual([row["id"] for row in resolved["applicable"]], [ids["edit"]])
        self.assertEqual(resolved["left_out"]["unscoped"], 2)   # the two this_video cases name no project
        self.assertTrue(any(UNREADABLE in warning for warning in resolved["warnings"]))
        library = self.cli(ROOT, "cutbridge_memory", {"action": "library", "workspace": str(workspace)})
        self.assertEqual(library["cases"], 3)
        self.cli(ROOT, "cutbridge_memory", {"action": "patterns"})
        documents = self.cli(ROOT, "cutbridge_direction", {"action": "list", "workspace": str(workspace)})["documents"]
        self.assertEqual(sorted(row["type"] for row in documents), ["brief", "intention", "proposal"])
        verified = self.cli(ROOT, "cutbridge_direction", {"action": "verify", "workspace": str(workspace)})
        self.assertEqual((verified["ok"], verified["entries"], verified["problems"]), (True, 4, []))
        self.assertEqual({"memory": tree(self.folder), "workspace": tree(workspace), "home": tree(self.bridge.home)}, before,
                         "reads changed a file, the unreadable one included")
        self.cli(ROOT, "cutbridge_memory", {"action": "narrow", "id": ids["edit"], "applies_to": "similar_context"})
        changed = {name for name, digest in tree(self.folder).items() if before["memory"].get(name) != digest}
        self.assertEqual(changed - {"memory.lock"}, {f"{ids['edit']}.json"}, "a narrow writes its own case only")
        self.assertEqual(tree(workspace), before["workspace"])
        self.assertEqual(self.cli(ROOT, "cutbridge_memory", {"action": "get", "id": ids["edit"]})["case"]["user_words"],
                         "Garder le son du jeu sous la musique.")

    # O1: the digest of a 1.4 workspace

    def test_the_digest_of_a_1_4_workspace_names_what_is_missing_and_changes_no_byte(self):
        self.legacy_memory()
        workspace = self.legacy_workspace()
        before = {"memory": tree(self.folder), "workspace": tree(workspace), "home": tree(self.bridge.home)}
        for action in ("summary", "full"):
            reply = self.bridge.call("cutbridge_project_context", {"action": action, "workspace": str(workspace)})
            self.assertNotIn("error", reply)
        summary = self.bridge.call("cutbridge_project_context", {"action": "summary", "workspace": str(workspace)})
        self.assertEqual(summary["missing"], "not recorded: audit, materials, plans, protection")
        self.assertEqual((summary["brief"]["mode"], summary["intention"]["stance"]), ("guided", "Tension, sans flash."))
        self.assertEqual(summary["counts"]["by_type"], {"intention": 1, "proposal": 1, "brief": 1})
        full = self.bridge.call("cutbridge_project_context", {"action": "full", "workspace": str(workspace)})
        self.assertEqual(full["total"], 7)
        self.assertEqual({"memory": tree(self.folder), "workspace": tree(workspace), "home": tree(self.bridge.home)}, before)
        self.assertFalse((workspace / "index").exists())
        self.assertFalse((workspace / "reports").exists())

    def test_version_1_is_still_written_and_refuses_version_2_fields(self):
        stored = self.memory("add", case={"cutbridge_doc": {"type": "case", "version": 1}, "user_words": "Plus court."})
        self.assertNotIn("kind", self.memory("get", id=stored["id"])["case"])
        with self.assertRaisesRegex(ToolError, "unexpected fields"):
            self.memory("add", case={"cutbridge_doc": {"type": "case", "version": 1}, "user_words": "x", "subject": {"project": "p"}})

    # A2: contextual scope

    def test_selectors_match_only_their_own_project_series_genre_and_sequence(self):
        p1 = self.case_id("Séquence intro du projet un.", subject={"project": "proj1", "sequence": "intro"}, applies_to="this_video")
        p2 = self.case_id("Même nom, autre projet.", subject={"project": "proj2", "sequence": "intro"}, applies_to="this_video")
        s1 = self.case_id("Saison une.", subject={"series": "Saison 1"}, applies_to="similar_context")
        s2 = self.case_id("Saison deux.", subject={"series": "Saison 2"}, applies_to="similar_context")
        g1 = self.case_id("Action.", subject={"genre": "action"}, applies_to="similar_context")
        g2 = self.case_id("Documentaire.", subject={"genre": "documentaire"}, applies_to="similar_context")
        warm = self.case_id("Un projet chaud.", subject={"project": "proj1"}, applies_to="this_video", parameter="grade", value="warm")
        always = self.case_id("Son propre.", applies_to="always")
        full = self.resolve({"project": "proj1", "sequence": "intro", "series": "Saison 1", "genre": "action"})
        self.assertEqual(self.ids(full), [p1, warm, s1, g1, always])
        self.assertEqual([row["rank"] for row in full["applicable"]], ["sequence", "project", "series", "genre", "always"])
        self.assertEqual((full["left_out"]["other_project"], full["left_out"]["other_context"], full["left_out"]["context_missing"]), (1, 2, 0))
        bare = self.resolve({"project": "proj1"})
        self.assertEqual(self.ids(bare), [warm, always])
        self.assertEqual((bare["left_out"]["context_missing"], bare["left_out"]["other_project"]), (5, 1))   # a missing selector never widens
        unknown = self.resolve({"project": "proj9", "sequence": "intro", "series": "Saison 1", "genre": "action"})
        self.assertEqual(self.ids(unknown), [s1, g1, always])
        self.assertEqual(unknown["left_out"]["other_project"], 3)   # the same sequence name in two projects never crosses
        other = self.resolve({"project": "proj2", "sequence": "intro"})
        self.assertIn(p2, self.ids(other))
        self.assertNotIn(p1, self.ids(other))

    def test_a_sequence_or_effect_name_needs_its_project_and_an_exception_needs_one(self):
        with self.assertRaisesRegex(ToolError, "belongs to one project"):
            self.add(subject={"sequence": "intro"})
        with self.assertRaisesRegex(ToolError, "exception is local"):
            self.add(kind="exception", parameter="grade", value="cold")
        self.assertFalse(self.folder.exists(), "a refused case leaves no folder")

    # A3: corrections and outcomes

    def test_a_correction_waits_for_the_users_outcome_and_keeps_its_links(self):
        ws = self.workspace()
        wsid = self.workspace_id(ws)
        proposal = self.put(ws, {"cutbridge_doc": {"type": "proposal", "version": 1}, "scope": "edit", "kind": "repair",
                                 "starting_point": "Secousse à 0:42"})["id"]
        first = self.case_id("Moins de secousses.", kind="correction", subject={"project": wsid},
                             correction={"parameter": "shake", "before": "strong", "after": "light", "proposal": proposal,
                                         "evidence": ["evidence_gone"]})
        self.assertEqual(self.resolve({"project": wsid})["left_out"]["pending_correction"], 1)
        self.assertEqual(self.resolve({"project": wsid})["applicable"], [], "a requested correction is not an accepted one")
        self.memory("outcome", outcome={"id": first, "outcome": "rejected", "user_words": "Trop mou, reviens au premier."})
        second = self.case_id("Secousse légère, une fois.", kind="correction", subject={"project": wsid},
                              correction={"parameter": "shake", "before": "strong", "after": "light", "proposal": proposal, "evidence": [proposal]})
        self.memory("outcome", outcome={"id": second, "outcome": "accepted", "user_words": "Oui, c'est ça."})
        applied = self.resolve({"project": wsid})["applicable"]
        self.assertEqual([row["id"] for row in applied], [second])
        self.assertEqual(applied[0]["setting"], {"parameter": "shake", "value": "light"})
        self.assertFalse(applied[0]["evidence_missing"])
        stored = self.memory("get", id=first)["case"]
        self.assertEqual((stored["outcome"], stored["outcome_words"], stored["correction"]["evidence"]), ("rejected", "Trop mou, reviens au premier.", ["evidence_gone"]))
        self.assertEqual(stored["correction"]["proposal"], proposal)
        self.assertEqual(self.memory("get", id=second)["case"]["outcome"], "accepted")
        with self.assertRaisesRegex(ToolError, "already has the outcome"):
            self.memory("outcome", outcome={"id": second, "outcome": "rejected", "user_words": "Non."})
        plain = self.case_id("Une préférence.")
        with self.assertRaisesRegex(ToolError, "not a correction"):
            self.memory("outcome", outcome={"id": plain, "outcome": "accepted", "user_words": "Oui."})
        with self.assertRaisesRegex(ToolError, "a new correction is pending"):
            self.add(kind="correction", subject={"project": wsid}, correction={"parameter": "shake", "after": "light"}, outcome="accepted")
        waiting = self.case_id("Encore plus doux.", kind="correction", subject={"project": wsid}, correction={"parameter": "shake", "after": "soft"})
        library = self.memory("library", workspace=str(ws))
        self.assertEqual([item["id"] for item in library["applied"]], [second])
        pending = next(item for item in library["set_aside"] if item["id"] == waiting)
        self.assertEqual((pending["reason"], pending["evidence_missing"]), ("no outcome yet: not applied", True))
        self.assertEqual(next(item for item in library["set_aside"] if item["id"] == first)["reason"], "the user rejected this correction")

    # A4: resolution order, keywords, paging, processes

    def test_identical_queries_do_not_depend_on_creation_order_or_process(self):
        cases = [("0000000000000a01", "2026-01-01T00:00:00.000Z", {"parameter": "grade", "value": "warm", "applies_to": "always", "user_words": "Chaud."}),
                 ("0000000000000a02", "2026-01-02T00:00:00.000Z", {"subject": {"project": "proj1"}, "parameter": "grade", "value": "cool", "applies_to": "this_video", "user_words": "Éclairs au froid."}),
                 ("0000000000000a03", "2026-01-03T00:00:00.000Z", {"subject": {"genre": "action"}, "applies_to": "similar_context", "user_words": "Plus d'éclairs ici."})]
        context = {"project": "proj1", "genre": "action"}
        for home, order in (("forward", cases), ("reverse", list(reversed(cases)))):
            os.environ["CUTBRIDGE_MEMORY"] = str(Path(self.temp.name) / home)
            for case_id, created, fields in order:
                self.write_case(case_id, created, **fields)
        results = {}
        for home in ("forward", "reverse"):
            os.environ["CUTBRIDGE_MEMORY"] = str(Path(self.temp.name) / home)
            results[home] = preferences.resolve(self.bridge, context, None, ["eclairs"])
        self.assertEqual(results["forward"], results["reverse"])
        self.assertEqual(self.ids(results["forward"]), ["0000000000000a02", "0000000000000a03"])   # accents folded; the project case first
        accented = self.resolve(context, keywords=["ÉCLAIRS"])
        self.assertEqual(self.ids(accented), ["0000000000000a02", "0000000000000a03"])
        child = subprocess.run([sys.executable, "-c", CHILD, str(self.bridge.home), json.dumps(context)], cwd=str(ROOT), env=dict(os.environ),
                               capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(child.stdout), json.loads(json.dumps(results["reverse"])))

    def test_pages_join_back_to_the_whole_ranked_list(self):
        for index in range(5):
            self.case_id(f"Règle {index}.", applies_to="always", parameter=f"p{index}", value="x")
        whole = self.resolve({})
        self.assertEqual(whole["total"], 5)
        pages = [self.resolve({}, limit=2, offset=offset) for offset in (0, 2, 4)]
        self.assertEqual([row["id"] for page in pages for row in page["applicable"]], self.ids(whole))
        self.assertIn("next", pages[0])
        self.assertNotIn("next", pages[2])

    def test_a_project_case_ranks_ahead_of_a_generic_one_and_missing_context_is_counted(self):
        generic = self.case_id("Générique.", applies_to="always")
        local = self.case_id("Ce projet.", subject={"project": "proj1"}, applies_to="this_video", parameter="grade", value="warm")
        result = self.resolve({"project": "proj1"})
        self.assertEqual(self.ids(result), [local, generic])
        self.assertIn("why", result["applicable"][0])
        self.assertEqual(self.resolve({})["left_out"]["context_missing"], 1)

    # A5: contradictions

    def test_an_instruction_beats_an_exception_which_beats_a_standing_rule(self):
        warm = self.case_id("Chaud, toujours.", applies_to="always", parameter="grade", value="warm")
        cold = self.case_id("Froid pour cette bande-annonce.", kind="exception", subject={"project": "trailer"}, parameter="grade", value="cold")
        before = digests(self.folder)
        during = self.resolve({"project": "trailer"})
        self.assertEqual(self.ids(during), [cold, warm])
        self.assertEqual(during["contradictions"], [{"parameter": "grade", "winner": {"case": cold, "value": "cold"}, "reason": "exception",
                                                     "overridden": [warm]}])
        after = self.resolve({"project": "other"})
        self.assertEqual(self.ids(after), [warm])
        self.assertEqual(after["contradictions"], [])
        self.assertEqual(self.ids(self.resolve({"project": "trailer"}, instruction={"text": "Froid ici.", "topic": "grade", "value": "neutral"})),
                         [cold, warm])
        instructed = self.resolve({"project": "other"}, instruction={"text": "Froid pour ce film.", "topic": "grade", "value": "cold"})
        self.assertEqual(instructed["contradictions"], [{"parameter": "grade", "winner": {"by": "instruction", "value": "cold"}, "reason": "instruction",
                                                         "overridden": [warm]}])
        with self.assertRaisesRegex(ToolError, "a topic needs a value"):
            self.resolve({}, instruction={"text": "x", "topic": "grade"})
        with self.assertRaisesRegex(ToolError, "a value needs a topic"):   # an unnamed setting would be silently ignored
            self.resolve({}, instruction={"text": "x", "value": "cold"})
        self.assertEqual(digests(self.folder), before, "neither the warm rule nor the exception was rewritten")

    def test_equal_standing_rules_stay_unresolved_with_one_question_and_the_narrower_one_wins(self):
        self.case_id("Chaud.", applies_to="always", parameter="grade", value="warm")
        self.case_id("Froid.", applies_to="always", parameter="grade", value="cool")
        tied = self.resolve({"project": "p"})
        self.assertEqual(tied["contradictions"], [{"parameter": "grade", "unresolved": True, "values": ["cool", "warm"],
                                                   "cases": sorted(row["id"] for row in tied["applicable"])}])
        self.assertIn("grade", tied["question"])
        narrow = self.case_id("Chaud dans ce projet.", subject={"project": "p"}, applies_to="this_video", parameter="grade", value="warm")
        resolved = self.resolve({"project": "p"})
        self.assertEqual(resolved["contradictions"][0]["winner"], {"case": narrow, "value": "warm"})
        self.assertNotIn("question", resolved)
        self.assertEqual(self.resolve({"project": "p"})["compared"].split(":")[0], "Only cases with a parameter and a value can contradict")

    # A6: lifecycle

    def test_disable_enable_supersede_and_delete_change_what_steers_a_plan(self):
        first = self.case_id("Chaud.", applies_to="always", parameter="grade", value="warm")
        self.memory("disable", id=first)
        self.assertEqual(self.resolve({})["applicable"], [])
        self.assertEqual(self.resolve({})["left_out"]["disabled"], 1)
        with self.assertRaisesRegex(ToolError, "only an active case can be disabled"):
            self.memory("disable", id=first)
        self.memory("enable", id=first)
        self.assertEqual(self.ids(self.resolve({})), [first])
        with self.assertRaisesRegex(ToolError, "only a disabled case can be enabled"):
            self.memory("enable", id=first)
        before = digests(self.folder)
        second = self.add("Froid.", applies_to="always", parameter="grade", value="cool", supersedes=first)
        self.assertEqual(second["superseded"], first)
        after = digests(self.folder)
        self.assertEqual({name: after[name] for name in before}, before, "the replaced case file was not written: one write records the replacement")
        self.assertLessEqual(set(after) - set(before), {f"{second['id']}.json", "memory.lock"})
        old = self.memory("get", id=first)["case"]
        self.assertEqual((old["status"], old["superseded_by"]), ("superseded", second["id"]))
        self.assertEqual(self.memory("get", id=second["id"])["case"]["history"][0]["action"], "supersedes")
        self.assertEqual({row["id"]: row.get("status") for row in self.memory("list")["cases"]}[first], "superseded")
        self.assertEqual(self.ids(self.resolve({})), [second["id"]])
        self.assertEqual(self.resolve({})["left_out"]["superseded"], 1)
        with self.assertRaisesRegex(ToolError, "superseded by"):
            self.add("Encore.", supersedes=first)
        local = self.case_id("Projet.", subject={"project": "p"}, applies_to="this_video")
        with self.assertRaisesRegex(ToolError, "cannot widen"):
            self.add("Partout.", applies_to="always", supersedes=local)
        with self.assertRaisesRegex(ToolError, "keeps every selector"):
            self.add("Autre projet.", applies_to="this_video", subject={"project": "q"}, supersedes=local)
        deleted = self.memory("delete", id=second["id"])
        self.assertTrue(deleted["deleted"])
        self.assertEqual(deleted["stays_replaced"]["case"], first, "the reply names the older case that stays replaced")
        self.assertIn("cutbridge_memory add", deleted["stays_replaced"]["how_to_restore"])
        self.assertEqual(self.memory("get", id=first)["case"]["status"], "superseded", "deleting the replacement must not bring the old case back")
        self.bridge = Bridge(Path(self.temp.name) / "work" / "bridge")   # a restarted process reads the same memory
        self.assertEqual(self.ids(self.resolve({"project": "p"})), [local])
        self.assertEqual(self.ids(self.resolve({})), [])   # the project's own case still steers its project only
        restored = self.add("Chaud.", applies_to="always", parameter="grade", value="warm")   # the way back the reply names: words stated again
        self.assertEqual(self.ids(self.resolve({})), [restored["id"]])
        self.assertEqual(self.memory("get", id=first)["case"]["status"], "superseded")
        self.assertNotIn("stays_replaced", self.memory("delete", id=restored["id"]))

    def test_a_narrow_that_widens_changes_nothing_and_a_disabled_case_stays_out_after_a_restart(self):
        local = self.case_id("Projet.", subject={"project": "p"}, applies_to="this_video", parameter="grade", value="warm")
        before = digests(self.folder)
        with self.assertRaisesRegex(ToolError, "narrow only goes towards this_video"):
            self.memory("narrow", id=local, applies_to="always")
        self.assertEqual(digests(self.folder), before)
        off = self.case_id("Désactivé.", applies_to="always", parameter="sound", value="game")
        self.memory("disable", id=off)
        restarted = self.cli(ROOT, "cutbridge_memory", {"action": "resolve", "context": {"project": "p"}})   # a new process reads the same memory
        self.assertEqual(self.ids(restarted), [local])
        self.assertEqual(restarted["left_out"]["disabled"], 1)

    def test_a_crash_before_the_new_case_is_written_changes_nothing(self):
        first = self.case_id("Chaud.", applies_to="always", parameter="grade", value="warm")
        with patch("cutbridge.preferences.write_json", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.add("Froid.", applies_to="always", parameter="grade", value="cool", supersedes=first)
        self.assertEqual(self.memory("get", id=first)["case"]["status"], "active")
        self.assertEqual(self.ids(self.resolve({})), [first])
        self.assertEqual(self.resolve({})["contradictions"], [])

    def test_a_busy_memory_refuses_every_write_and_changes_nothing(self):
        case = self.case_id("Chaud.", applies_to="always", parameter="grade", value="warm")
        before = digests(self.folder)
        with patch("cutbridge.preferences.file_lock", side_effect=TimeoutError("held")):
            for call in (lambda: self.memory("disable", id=case), lambda: self.memory("narrow", id=case, applies_to="this_video"),
                         lambda: self.memory("delete", id=case), lambda: self.add("Autre.", supersedes=case)):
                with self.assertRaisesRegex(ToolError, "busy"):
                    call()
        self.assertEqual(digests(self.folder), before)

    def test_a_deleted_or_disabled_case_cannot_steer_a_new_plan_and_references_show_missing(self):
        ws = self.workspace()
        kept = self.case_id("Son propre.", applies_to="always", parameter="sound", value="game")
        gone = self.case_id("Hors sujet.", applies_to="always")
        off = self.case_id("Désactivé.", applies_to="always", parameter="grade", value="warm")
        self.memory("disable", id=off)
        intention = self.put(ws, {"cutbridge_doc": {"type": "intention", "version": 1}, "stance": "Tension.",
                                  "cases": [{"case": gone, "treatment": "sets_aside", "reason": "Ne concerne pas ce montage."},
                                            {"case": kept, "treatment": "follows"}, {"case": off, "treatment": "follows"}]})
        self.memory("delete", id=gone)
        verified = self.bridge.call("cutbridge_direction", {"action": "verify", "workspace": str(ws)})
        memory_view = verified["coherence"]["memory"]
        self.assertNotIn("Son propre.", json.dumps(verified), "verify names the cases by id: the user's words stay in the memory")
        self.assertEqual([row["case"] for row in memory_view["always"]], [kept])
        self.assertEqual({row["case"]: row.get("missing") for row in memory_view["named_other"]}, {gone: True, off: True})
        library = self.memory("library", workspace=str(ws))
        self.assertEqual([item["id"] for item in library["set_aside"]], [gone])
        self.assertEqual(library["set_aside"][0]["references"], [{"id": gone, "kind": "case", "status": "missing"}])
        self.assertEqual([item["id"] for item in library["disabled"]], [off])
        self.assertTrue(intention["id"])

    def test_verify_journal_and_coherence_hold_after_disable_delete_and_a_refused_widening(self):
        ws = self.workspace()
        kept = self.case_id("Son propre.", applies_to="always", parameter="sound", value="game")
        gone = self.case_id("Hors sujet.", applies_to="always")
        off = self.case_id("Désactivé.", applies_to="always", parameter="grade", value="warm")
        local = self.case_id("Projet.", subject={"project": "p"}, applies_to="this_video")
        self.put(ws, {"cutbridge_doc": {"type": "intention", "version": 1}, "stance": "Tension.",
                      "cases": [{"case": gone, "treatment": "sets_aside", "reason": "Ne concerne pas ce montage."},
                                {"case": kept, "treatment": "follows"}, {"case": off, "treatment": "follows"}]})
        def check():
            return self.bridge.call("cutbridge_direction", {"action": "verify", "workspace": str(ws)})
        before = check()
        self.assertEqual((before["ok"], before["problems"]), (True, []))
        self.memory("disable", id=off)
        disabled = check()
        self.assertEqual((disabled["ok"], disabled["problems"], disabled["entries"]), (True, [], before["entries"]))
        self.assertEqual({row["case"] for row in disabled["coherence"]["memory"]["always"]}, {kept, gone})
        self.assertIn({"case": off, "treatment": "follows", "missing": True}, disabled["coherence"]["memory"]["named_other"],
                      "a disabled case is not in force: verify names it as not in force, with its id only")
        self.memory("delete", id=gone)
        deleted = check()
        self.assertEqual((deleted["ok"], deleted["problems"], deleted["entries"]), (True, [], before["entries"]))
        self.assertIn({"case": gone, "treatment": "sets_aside", "missing": True},
                      deleted["coherence"]["memory"]["named_other"])
        self.assertNotIn("Son propre.", json.dumps(deleted))
        before_refusal = digests(self.folder)
        with self.assertRaisesRegex(ToolError, "cannot widen"):
            self.add("Partout.", applies_to="always", supersedes=local)
        with self.assertRaisesRegex(ToolError, "narrow only goes towards this_video"):
            self.memory("narrow", id=local, applies_to="always")
        self.assertEqual(digests(self.folder), before_refusal, "a refused widening writes no byte")
        self.assertEqual(check(), deleted, "verify's journal and coherence sections are the same after a refused widening")

    # A7: patterns

    def test_repeated_accepts_count_per_project_and_nothing_is_stored(self):
        pa, pb, pc = "proja", "projb", "projc"
        accepted = []
        for project, value in ((pa, "light"), (pa, "light"), (pb, "light"), (pa, "soft"), (pa, "soft")):
            case_id = self.case_id("Secousse.", kind="correction", subject={"project": project, "genre": "action"},
                                   correction={"parameter": "shake", "after": value})
            self.memory("outcome", outcome={"id": case_id, "outcome": "accepted", "user_words": "Oui."})
            accepted.append((project, value, case_id))
        rejected = self.case_id("Non.", kind="correction", subject={"project": pc, "genre": "action"}, correction={"parameter": "shake", "after": "light"})
        self.memory("outcome", outcome={"id": rejected, "outcome": "rejected", "user_words": "Non."})
        light = [case_id for project, value, case_id in accepted if value == "light"]
        before = digests(self.folder)
        candidates = self.memory("patterns")
        self.assertEqual(digests(self.folder), before, "inference wrote to the memory")
        self.assertFalse(candidates["stored"])
        self.assertEqual(candidates["candidates"], [{"parameter": "shake", "value": "light", "context": {"genre": "action"}, "projects": 2,
                                                     "supporting": sorted(light), "contrary": 1, "inferred": True}])
        self.assertEqual(self.ids(self.resolve({"project": "projd", "genre": "action"})), [])   # a candidate is never a rule in a new project
        duplicate = self.case_id("Secousse.", kind="correction", subject={"project": pa, "genre": "action"}, correction={"parameter": "shake", "after": "light"})
        self.memory("outcome", outcome={"id": duplicate, "outcome": "accepted", "user_words": "Oui."})
        self.assertEqual(self.memory("patterns")["candidates"][0]["projects"], 2, "a retry on one project counts once")

    # A8: decision library and report

    def test_the_library_traces_each_setting_and_the_report_escapes_and_hides_private_words(self):
        ws = self.workspace()
        wsid = self.workspace_id(ws)
        proposal = self.put(ws, {"cutbridge_doc": {"type": "proposal", "version": 1}, "scope": "edit", "kind": "repair",
                                 "starting_point": "Secousse"})["id"]
        standing = self.case_id("Garder le son du jeu.", applies_to="always", parameter="sound", value="game")
        exception = self.case_id("<script>alert(1)</script> & <b>ici</b>", kind="exception", subject={"project": wsid},
                                 parameter="grade", value="cold")
        overridden = self.case_id("Chaud.", applies_to="always", parameter="grade", value="warm")
        fix = self.case_id("Secousse légère, une fois.", kind="correction", subject={"project": wsid},
                           correction={"parameter": "shake", "after": "light", "proposal": proposal, "evidence": ["evidence_gone"]})
        self.memory("outcome", outcome={"id": fix, "outcome": "accepted", "user_words": "Oui."})
        off = self.case_id("Désactivé pour ce montage.", subject={"project": wsid}, applies_to="this_video", parameter="pace", value="fast")
        self.memory("disable", id=off)
        library = self.memory("library", workspace=str(ws))
        self.assertEqual(sorted(item["id"] for item in library["applied"]), sorted([standing, exception, fix]))
        shake = next(item for item in library["applied"] if item["id"] == fix)
        self.assertEqual(shake["evidence_missing"], True)
        self.assertEqual(shake["references"], [{"id": proposal, "kind": "proposal", "status": "found"},
                                               {"id": "evidence_gone", "kind": "evidence", "status": "missing"}])
        self.assertEqual(library["set_aside"][0]["id"], overridden)
        self.assertEqual(library["set_aside"][0]["reason"], f"overridden by {exception}")
        self.assertEqual(library["contradictory"][0]["winner"], {"case": exception, "value": "cold"})
        self.assertEqual([item["id"] for item in library["disabled"]], [off])
        self.assertEqual(library["inferred"], [])
        self.assertNotIn("alert(1)", json.dumps(library))   # no words by default
        self.assertTrue(all("user_words" not in item for item in library["applied"]))
        page = Path(self.bridge.call("cutbridge_direction", {"action": "report", "workspace": str(ws)})["path"])
        html = page.read_text("utf-8")
        self.assertIn("Decision library", html)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt; &amp; &lt;b&gt;ici&lt;/b&gt;", html)
        self.assertNotIn("<script>alert", html)
        self.assertIn("missing", html)
        self.assertIn("Désactivé pour ce montage.", html)   # the local page shows the words of the disabled case
        self.assertIn("no evidence given", html)

    def test_the_library_shows_an_inferred_candidate_with_its_ids_and_applies_it_nowhere(self):
        ws = self.workspace()
        supporting = []
        for project in ("proja", "projb"):
            case_id = self.case_id("Secousse.", kind="correction", subject={"project": project, "genre": "action"},
                                   correction={"parameter": "shake", "after": "light"})
            self.memory("outcome", outcome={"id": case_id, "outcome": "accepted", "user_words": "Oui, léger."})
            supporting.append(case_id)
        library = self.memory("library", workspace=str(ws))
        self.assertEqual(library["inferred"], [{"parameter": "shake", "value": "light", "context": {"genre": "action"}, "projects": 2,
                                                "supporting": sorted(supporting), "contrary": 0, "inferred": True}])
        self.assertEqual((library["applied"], library["set_aside"]), ([], []), "a candidate is never a rule, and the other projects' cases stay out")
        self.assertNotIn("léger", json.dumps(library))

    def test_a_workspace_without_memory_cases_has_no_library_section(self):
        ws = self.workspace()
        page = Path(self.bridge.call("cutbridge_direction", {"action": "report", "workspace": str(ws)})["path"])
        self.assertNotIn("sec-library", page.read_text("utf-8"))


CHILD = ("import json, sys; from pathlib import Path; from cutbridge.bridge import Bridge; from cutbridge import preferences; "
         "print(json.dumps(preferences.resolve(Bridge(Path(sys.argv[1])), json.loads(sys.argv[2]), None, ['eclairs']), sort_keys=True))")


class ProjectCountAndSelectorTests(unittest.TestCase):
    """Audit memory-brief-context A7, A4: a projectless correction is no project; selector values fold case and accents."""

    def test_a_projectless_correction_does_not_make_a_second_project(self):
        cases = {"K1": {"kind": "correction", "outcome": "accepted", "subject": {"project": "p1"}, "correction": {"parameter": "grade", "after": "cold"}},
                 "K5": {"kind": "correction", "outcome": "accepted", "correction": {"parameter": "grade", "after": "cold"}}}
        self.assertEqual(preferences._patterns(cases), [])

    def test_a_selector_value_matches_whatever_its_case(self):
        case = {"kind": "preference", "applies_to": "similar_context", "subject": {"genre": "trailer"}, "setting": {"parameter": "pace", "value": "fast"}}
        self.assertIsNone(preferences._judge(case, {"genre": "Trailer"})[0])


if __name__ == "__main__":
    unittest.main()
