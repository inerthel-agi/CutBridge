"""Brief version 2 (lot B): drafts from text, store rules, the ledger, questions, gates, budgets, seal and amendment. Temporary folders only."""

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from cutbridge import brief, direction, editorial, preferences
from cutbridge.bridge import Bridge
from cutbridge.direction import FIELDS, Workspace
from cutbridge.schemas import ToolError, validate


def doc(**fields):
    return {"cutbridge_doc": {"type": "brief", "version": 2}, **fields}


class DraftTests(unittest.TestCase):
    """B1: the draft reads what the words state and nothing more."""

    def test_durations_match_hand_worked_seconds(self):
        cases = {"Il dure 45 s.": [45.0], "45s": [45.0], "90-second cut": [90.0], "1 min 30": [90.0], "une minute trente": [90.0],
                 "0:45": [45.0], "1 min 30 s": [90.0], "a minute and a half": [90.0], "1,5 minute": [90.0], "1 min 75 s": [None],
                 "0:75": [None], "9:16 only": []}
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual([fact["seconds"] for fact in brief._durations(text)], expected)

    def test_a_bad_length_is_flagged_never_dropped_and_a_bound_is_not_an_exact_duration(self):
        cases = {"Trailer de -45 s": "invalid_duration", "Vidéo de 1e9 secondes": "invalid_duration", "Vidéo de 1h30": "unread_duration",
                 "Un clip de 45 s, pas plus de 30 s": "bound_not_read"}
        for text, code in cases.items():
            with self.subTest(text=text):
                draft, flags = brief.draft_brief(text)
                self.assertIn(code, [flag["code"] for flag in flags])
                self.assertNotIn(("duration", 30.0), [(item["topic"], item.get("value")) for item in draft.get("statements", [])])
        draft, _ = brief.draft_brief("Un clip de 45 s, pas plus de 30 s")
        self.assertEqual([(item["topic"], item["value"]) for item in draft["statements"]], [("duration", 45.0)])
        self.assertIn("pas plus de 30 s", brief._unread("Un clip de 45 s, pas plus de 30 s", draft))

    def test_one_file_asked_in_two_formats_is_flagged(self):
        _, flags = brief.draft_brief("Format 9:16 et 16:9 obligatoire, fichier unique en 9:16 et 16:9 au format MP4")
        self.assertIn("single_file_formats", [flag["code"] for flag in flags])
        _, clean = brief.draft_brief("Format 9:16 et 16:9 obligatoire, un fichier par format.")
        self.assertNotIn("single_file_formats", [flag["code"] for flag in clean])

    def test_trailer_request_gives_duration_format_and_avoid_statement_with_exact_spans(self):
        text = "Bande-annonce de 45 secondes en 16:9, pas de spoilers."
        draft, flags = brief.draft_brief(text)
        self.assertEqual(flags, [])
        self.assertEqual(draft["genre"], "trailer")
        self.assertEqual(draft["deliveries"], [{"name": "16_9", "aspect": "16:9"}])
        duration = next(item for item in draft["statements"] if item["topic"] == "duration")
        self.assertEqual((duration["value"], duration["strength"], duration["delivery"]), (45.0, "must", "16_9"))
        avoid = next(item for item in draft["statements"] if item["topic"] == "spoiler")
        self.assertTrue(avoid["forbids"])
        for item in draft["statements"]:
            if "span" in item:
                self.assertEqual(text[item["span"]["start"]:item["span"]["end"]], item["quote"])
        self.assertEqual({item["topic"] for item in draft["unknowns"]}, {"mode", "audience", "required_moments"})

    def test_vague_vlog_stays_vague_and_absent_fields_stay_absent(self):
        draft, flags = brief.draft_brief("Je fais un vlog sympa")
        self.assertEqual((draft["genre"], flags), ("vlog", []))
        for absent in ("statements", "deliveries", "audience", "title", "series", "mode"):
            self.assertNotIn(absent, draft)
        self.assertEqual({item["topic"] for item in draft["unknowns"]}, {"duration", "aspect", "mode", "audience", "required_moments"})

    def test_formats_and_rates_are_read_per_delivery(self):
        draft, _ = brief.draft_brief("Format 9:16, 1080p, 30 fps. Carré, 23,976 images par seconde. Cinémascope 2.39:1 et 4K.")
        by_name = {item["name"]: item for item in draft["deliveries"]}
        self.assertEqual(by_name["9_16"], {"name": "9_16", "aspect": "9:16", "height": 1080, "rate": "30/1"})
        self.assertEqual(by_name["1_1"], {"name": "1_1", "aspect": "1:1", "rate": "24000/1001"})
        self.assertEqual(by_name["2_39_1"]["aspect"], "2.39:1")
        self.assertEqual(by_name["2_39_1"]["height"], 2160)   # 4K names a height only; width stays unknown

    def test_impossible_facts_are_flagged_not_invented(self):
        _, zero = brief.draft_brief("Environ 30 s, max 60 secondes, 0 s")
        self.assertIn("zero_duration", {flag["code"] for flag in zero})
        _, invalid = brief.draft_brief("Interview 1 min 75 s")
        self.assertEqual([flag["code"] for flag in invalid], ["invalid_duration"])
        draft, two = brief.draft_brief("Gaming 90-second cut, il faut 45 s et 90 s aussi.")
        self.assertIn("two_mandatory_durations", {flag["code"] for flag in two})
        _, contradiction = brief.draft_brief("Format 16:9 1080x1920")
        self.assertIn("aspect_contradicts_size", {flag["code"] for flag in contradiction})

    def test_absurd_lengths_are_flagged_and_the_draft_stays_valid_json(self):
        for text in ("1" * 400 + " s", "90000 s", "entre 1 et " + "9" * 400 + " secondes"):
            with self.subTest(text=text[:24]):
                draft, flags = brief.draft_brief(text)
                self.assertEqual([flag["code"] for flag in flags], ["invalid_duration"])
                self.assertEqual([item for item in draft.get("statements", []) if item["topic"].startswith("duration")], [])
                json.dumps(draft, allow_nan=False)

    def test_a_draft_needs_no_workspace_and_writes_nothing(self):
        with tempfile.TemporaryDirectory() as home:
            bridge = Bridge(Path(home) / "bridge")
            reply = bridge.call("cutbridge_brief", {"action": "draft", "request": {"text": "Vlog de 30 secondes"}})
            self.assertFalse(reply["stored"])
            self.assertFalse(any(path.name in ("journal", "documents") for path in Path(home).rglob("*")))


ROOT = Path(__file__).resolve().parents[1]

# 45 requests, French and English. Each expectation is worked out from the words, not from the parser's output.
# Keys: timing (topic, value) pairs, deliveries (name, aspect, height, rate, width), genre, flags, forbids/must/should (topics present),
# unknown_has / unknown_lacks (topics of the open questions), must_any (at least one mandatory statement).
REQUESTS = [
    ("Vlog de 30 secondes", {"timing": [("duration", 30.0)], "genre": "vlog"}),
    ("Je veux une vidéo entre 30 et 45 secondes.", {"timing": [("duration", 45.0), ("duration_min", 30.0)], "unknown_has": ["required_moments"]}),
    ("Montage de 30 à 45 secondes maximum.", {"timing": [("duration", 45.0), ("duration_min", 30.0)]}),
    ("pas plus de 60 s", {"timing": [("duration", 60.0)]}),
    ("Format vertical, 60 secondes max.", {"timing": [("duration", 60.0)], "deliveries": [("9_16", "9:16", None, None, None)]}),
    ("un short de 30 s en format vertical", {"genre": "short", "timing": [("duration", 30.0)], "deliveries": [("9_16", "9:16", None, None, None)]}),
    ("Short TikTok de 45 s en 9:16", {"genre": "short", "timing": [("duration", 45.0)]}),
    ("Gaming highlight, environ 90 secondes.", {"genre": "gaming", "timing": [("duration", 90.0)], "should": ["duration"]}),
    ("Video of 1 minute 30 seconds for YouTube.", {"timing": [("duration", 90.0)]}),
    ("a 2 minute video", {"timing": [("duration", 120.0)]}),
    ("about 45 seconds, no music", {"timing": [("duration", 45.0)], "should": ["duration"], "forbids": ["music"]}),
    ("Mets le hook à 1:32 dans le montage.", {"timing": [], "unknown_has": ["duration"]}),
    ("Durée 1:30 au total.", {"timing": [("duration", 90.0)]}),
    ("Trailer 1080p60, 45 s.", {"genre": "trailer", "timing": [("duration", 45.0), ("frame_rate", "60/1"), ("resolution", "1080p")]}),
    ("Montage 16:9 en 1080p30", {"timing": [], "deliveries": [("16_9", "16:9", 1080, "30/1", None)], "unknown_has": ["duration"]}),
    ("garde mon intro", {"must_any": True, "unknown_has": ["duration"]}),
    ("Il faut garder la punchline.", {"must_any": True}),
    ("Keep the reveal at 0:42.", {"timing": [], "must_any": True}),
    ("No spoilers please.", {"forbids": ["spoiler"]}),
    ("Pas de musique, s'il te plaît.", {"forbids": ["music"]}),
    ("2 versions: une verticale et une horizontale, 30 s chacune.",
     {"timing": [("duration", 30.0)], "deliveries": [("9_16", "9:16", None, None, None), ("16_9", "16:9", None, None, None)]}),
    ("Trailer 45 seconds, 16:9, no spoilers, must include the final hit",
     {"timing": [("duration", 45.0)], "forbids": ["spoiler"], "unknown_lacks": ["required_moments"]}),
    ("Cinematic 2.39:1 short film 60 s", {"genre": None, "deliveries": [("2_39_1", "2.39:1", None, None, None)]}),
    ("Vlog", {"genre": "vlog", "timing": [], "unknown_has": ["duration"]}),
    ("Interview of 5 minutes max, 16:9", {"genre": "interview", "timing": [("duration", 300.0)]}),
    ("Duration: 0:45", {"timing": [("duration", 45.0)]}),
    ("Interview 1 min 75 s", {"timing": [], "flags": ["invalid_duration"]}),
    ("Au moins 20 secondes", {"timing": [("duration_min", 20.0)], "unknown_has": ["duration"]}),
    ("At least 30 seconds, under 60 seconds.", {"timing": [("duration", 60.0), ("duration_min", 30.0)], "flags": []}),
    ("Vertical 9:16, 1080x1920", {"deliveries": [("9_16", "9:16", 1920, None, 1080)]}),
    ("Format 1:1 at 720p, 25 fps", {"deliveries": [("1_1", "1:1", 720, "25/1", None)]}),
    ("Music video, la musique doit rester. 30 secondes.", {"timing": [("duration", 30.0)], "must": ["music"]}),
    ("Subtitles must be in English, 30 seconds.", {"timing": [("duration", 30.0)], "must": ["subtitle"]}),
    ("Pas de spoiler, il faut le hook à 0:03.", {"timing": [], "forbids": ["spoiler"], "must": ["hook"]}),
    ("Un vlog de deux minutes et demie.", {"genre": "vlog", "timing": [("duration", 150.0)]}),
    ("Trailer de 90 s, 60 fps, pas de voix off", {"genre": "trailer", "timing": [("duration", 90.0), ("frame_rate", "60/1")]}),
    ("Gaming: 8 minutes d'épisode, 3 ou 4 versions", {"genre": "gaming", "timing": [("duration", 480.0)]}),
    ("Shorts 9:16 de 15 à 30 secondes",
     {"genre": "short", "timing": [("duration", 30.0), ("duration_min", 15.0)], "deliveries": [("9_16", "9:16", None, None, None)]}),
    ("Film de 1h30", {"genre": "cinematic", "timing": [], "unknown_has": ["duration"]}),
    ("Clip de 0 s", {"timing": [("duration", 0.0)], "flags": ["zero_duration"]}),
    ("Pour YouTube, 1080p, 16:9, 45 s", {"timing": [("duration", 45.0)], "deliveries": [("16_9", "16:9", 1080, None, None)]}),
    ("Keep 600 seconds of interview, 45 seconds total", {"timing": [("duration", 45.0), ("keep", 600.0)], "flags": []}),
    ("Cinematic trailer, 2 minutes", {"genre": None, "timing": [("duration", 120.0)]}),
    ("Quelque chose de cool", {"genre": None, "timing": [], "unknown_has": ["duration", "aspect", "genre"]}),
    ("Keep it under 60 seconds.", {"timing": [("duration", 60.0)]}),
    ("Garde ça sous 60 secondes.", {"timing": [("duration", 60.0)]}),
    ("Pas moins de 30 secondes.", {"timing": [("duration_min", 30.0)]}),
    ("Plus de 60 secondes.", {"timing": [("duration_min", 60.0)]}),
    ("No more than 60 seconds.", {"timing": [("duration", 60.0)]}),
    ("Pas plus de 60 secondes.", {"timing": [("duration", 60.0)]}),
    ("Vlog de 30 s. Pas de musique. Il faut le hook.", {"timing": [("duration", 30.0)], "forbids": ["music"], "must": ["hook"]}),
    ("Bande-annonce de 45 secondes en 16:9, pas de spoilers.", {"genre": "trailer", "timing": [("duration", 45.0)], "forbids": ["spoiler"],
                                                                 "deliveries": [("16_9", "16:9", None, None, None)]}),
    ("Clip 1 min 30 s en 9:16 et 1080p60, garde mon intro.",
     {"timing": [("duration", 90.0)], "must_any": True, "deliveries": [("9_16", "9:16", 1080, "60/1", None)]}),
    ("Environ 1 minute et demie, sans musique.", {"timing": [("duration", 90.0)], "should": ["duration"], "forbids": ["music"]}),
    ("Tutorial de 3 min à 5 min", {"timing": [("duration", 300.0), ("duration_min", 180.0)], "flags": []}),
    ("Tutorial de 3 min et 5 min", {"timing": [("duration", 180.0), ("duration", 300.0)], "flags": ["two_mandatory_durations"]}),
]


CHILD_SPEND = ("import json, sys; from pathlib import Path; from cutbridge.bridge import Bridge; from cutbridge.schemas import ToolError\n"
               "try:\n"
               "    reply = Bridge(Path(sys.argv[1])).call('cutbridge_brief', {'action': 'spend', 'workspace': sys.argv[2], 'request': {'kind': 'sketch', 'ref': sys.argv[3]}})\n"
               "    print(json.dumps({'spent': reply['spent']}))\n"
               "except ToolError as error:\n"
               "    print(json.dumps({'refused': str(error)}))\n")


def read(text):
    """What the draft reads from one request: the values, the flags and the open questions, in a form the table can compare."""
    draft, flags = brief.draft_brief(text)
    statements = draft.get("statements", [])
    return {"timing": sorted((item["topic"], item["value"]) for item in statements if item["topic"] in (*brief.TIMING, "keep")),
            "deliveries": sorted((d["name"], d["aspect"], d.get("height"), d.get("rate"), d.get("width")) for d in draft.get("deliveries", [])),
            "genre": draft.get("genre"), "flags": sorted(flag["code"] for flag in flags),
            "forbids": sorted(item["topic"] for item in statements if item.get("forbids")),
            "must": sorted(item["topic"] for item in statements if item["strength"] == "must" and not item.get("forbids")),
            "should": sorted(item["topic"] for item in statements if item["strength"] == "should"),
            "unknown": sorted(item["topic"] for item in draft.get("unknowns", []))}


class FortyRequests(unittest.TestCase):
    """B1: the draft reads the stated values, leaves unknowns open and invents no duration from other numbers."""

    def test_every_request_reads_its_stated_values(self):
        self.assertGreaterEqual(len(REQUESTS), 40)
        for text, expected in REQUESTS:
            seen = read(text)
            with self.subTest(text=text):
                for key, value in expected.items():
                    if key == "timing":
                        self.assertEqual(seen["timing"], sorted(value), key)
                    elif key == "deliveries":
                        self.assertEqual(seen["deliveries"], sorted(value), key)
                    elif key in ("genre", "flags"):
                        self.assertEqual(seen[key], value, key)
                    elif key in ("forbids", "must", "should"):
                        self.assertTrue(set(value) <= set(seen[key]), f"{key}: wanted {value}, read {seen[key]}")
                    elif key == "unknown_has":
                        self.assertTrue(set(value) <= set(seen["unknown"]), f"unknown: wanted {value}, read {seen['unknown']}")
                    elif key == "unknown_lacks":
                        self.assertFalse(set(value) & set(seen["unknown"]), f"unknown: {value} should be answered, read {seen['unknown']}")
                    elif key == "must_any":
                        self.assertEqual(bool(seen["must"]), value, key)
                    else:
                        self.fail(f"unknown key {key}")


class Workbench(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        for name in ("CUTBRIDGE_CACHE_DIR", "CUTBRIDGE_OUTPUT_ROOT"):
            os.environ.pop(name, None)
        os.environ["CUTBRIDGE_MEMORY"] = str(self.root / "memory")
        self.bridge = Bridge(self.root / "bridge")
        self.folder = self.root / "edit" / "direction"
        self.folder.mkdir(parents=True)
        self.bridge.call("cutbridge_direction", {"action": "init", "workspace": str(self.folder)})

    def brief(self, action="store", folder=None, limit=None, cursor=None, **request):
        arguments = {"action": action, "workspace": str(folder or self.folder)}
        if request:
            arguments["request"] = request
        arguments.update({key: value for key, value in (("limit", limit), ("cursor", cursor)) if value is not None})
        return self.bridge.call("cutbridge_brief", arguments)

    def journal(self):
        return sorted(path.name for path in (self.folder / "journal").iterdir())

    def fresh_folder(self, name):
        """A new workspace: a second root brief is refused in one workspace, so each case that needs one gets its own."""
        folder = self.root / "edit" / name
        folder.mkdir(parents=True)
        self.bridge.call("cutbridge_direction", {"action": "init", "workspace": str(folder)})
        return folder


class StoreTests(Workbench):
    def test_a_sentence_that_gave_nothing_is_named_instead_of_being_lost(self):
        text = "A 45-second trailer in 16:9. Keep the opening shot. Leave a silence before the climax."
        reply = self.bridge.call("cutbridge_brief", {"action": "draft", "workspace": str(self.folder), "request": {"text": text}})
        self.assertEqual(reply["not_read"], ["Leave a silence before the climax"])

    def test_store_accepts_version_two_and_the_direction_put_path_accepts_it_too(self):
        stored = self.brief(document=doc(request="Trailer 45 s.", genre="trailer", statements=[
            {"text": "45 s", "topic": "duration", "strength": "must", "origin": "quoted", "value": 45}]))
        self.assertEqual((stored["type"], stored["seq"] > 1), ("brief", True))
        self.folder = self.fresh_folder("put")   # one live brief per workspace
        put = self.bridge.call("cutbridge_direction", {"action": "put", "workspace": str(self.folder), "document": {
            **doc(mode="guided", request="Vlog."), }})
        self.assertEqual(put["type"], "brief")
        self.folder = self.fresh_folder("v1")
        v1 = self.bridge.call("cutbridge_direction", {"action": "put", "workspace": str(self.folder), "document": {
            "cutbridge_doc": {"type": "brief", "version": 1}, "mode": "guided"}})
        self.assertEqual(v1["type"], "brief")

    def test_store_refuses_impossible_facts_and_writes_nothing(self):
        before = self.journal()
        refusals = {
            "two_mandatory_durations": [{"text": "45", "topic": "duration", "strength": "must", "origin": "quoted", "value": 45},
                                        {"text": "90", "topic": "duration", "strength": "must", "origin": "quoted", "value": 90}],
            "zero_duration": [{"text": "0", "topic": "duration", "strength": "must", "origin": "quoted", "value": 0}],
            "unknown_delivery": [{"text": "x", "topic": "music", "strength": "must", "origin": "quoted", "delivery": "nope"}],
        }
        for code, statements in refusals.items():
            with self.subTest(code=code), self.assertRaisesRegex(ToolError, code):
                self.brief(document=doc(statements=statements))
        with self.assertRaisesRegex(ToolError, "span_mismatch"):
            self.brief(document=doc(request="Trailer.", statements=[{"text": "x", "topic": "music", "strength": "must", "origin": "quoted",
                                                                  "quote": "Trailer", "span": {"start": 0, "end": 3}}]))
        with self.assertRaisesRegex(ToolError, "aspect_contradicts_size"):
            self.brief(document=doc(deliveries=[{"name": "a", "aspect": "16:9", "width": 1080, "height": 1920}]))
        self.assertEqual(self.journal(), before)

    def test_agent_ids_are_refused_and_the_server_assigns_item_ids(self):
        with self.assertRaises(ToolError):
            self.brief(document=doc(statements=[{"id": "mine", "text": "x", "topic": "music", "strength": "must", "origin": "quoted"}]))
        stored = self.brief(document=doc(statements=[{"text": "pas de musique", "topic": "music", "strength": "must", "origin": "quoted",
                                                     "forbids": True}]))
        got = self.bridge.call("cutbridge_direction", {"action": "get", "workspace": str(self.folder), "id": stored["id"]})
        self.assertEqual(got["document"]["statements"][0]["id"], f"{stored['id']}_t1")

    def test_a_draft_applies_no_default_but_a_genre_read_from_one_word_is_an_assumption(self):
        draft = self.bridge.call("cutbridge_brief", {"action": "draft", "workspace": str(self.folder), "request": {"text": "Un vlog sur ma semaine, pas trop long"}})
        self.assertEqual([(item["topic"], item["origin"], item["value"]) for item in draft["assumptions"]], [("genre", "assumption", "vlog")])
        self.assertIn("duration", draft["unknowns"])
        known = self.bridge.call("cutbridge_brief", {"action": "draft", "workspace": str(self.folder),
                                                     "request": {"text": "Un vlog sur ma semaine.", "genre": "vlog"}})
        self.assertEqual(known["assumptions"], [])

    def test_a_second_root_brief_is_refused_and_the_budget_stays(self):
        self.brief(document=doc(request="Vlog.", budget={"sketches": 1}))
        with self.assertRaisesRegex(ToolError, "still live"):
            self.brief(document=doc(request="Vlog.", budget={"sketches": 9}))
        self.assertEqual(self.brief("budget")["budgets"]["sketches"]["limit"], 1)

    def test_two_root_briefs_of_version_1_are_stored_as_1_4_did_and_a_version_2_brief_needs_to_name_them(self):
        put = lambda document: self.bridge.call("cutbridge_direction", {"action": "put", "workspace": str(self.folder), "document": document})
        for text in ("One.", "Two."):
            put({"cutbridge_doc": {"type": "brief", "version": 1}, "mode": "guided", "request": text})
        with self.assertRaisesRegex(ToolError, "still live"):
            self.brief(document=doc(request="Three."))

    def test_a_superseding_brief_replaces_the_budget_it_names(self):
        first = self.brief(document=doc(request="Vlog.", budget={"sketches": 1}))
        self.brief(document=doc(request="Vlog.", budget={"sketches": 9}, supersedes=first["id"]))
        self.assertEqual(self.brief("budget")["budgets"]["sketches"]["limit"], 9)

    def test_the_gates_action_keeps_export_with_the_person_in_every_mode(self):
        for mode in ("guided", "collaborative", "autonomous"):
            with self.subTest(mode=mode):
                folder = self.fresh_folder(mode)
                stored = self.brief(folder=folder, document=doc(request="Vlog.", mode=mode))
                reply = self.brief("gates", folder=folder, brief=stored["id"], decision="export")
                self.assertEqual((reply["allowed"], reply["needs"]), (False, ["user"]))

    def test_absent_fields_stay_absent_after_a_round_trip(self):
        draft, _ = brief.draft_brief("Je fais un vlog sympa")
        stored = self.brief(document=draft)
        got = self.bridge.call("cutbridge_direction", {"action": "get", "workspace": str(self.folder), "id": stored["id"]})["document"]
        self.assertEqual(got["genre"], "vlog")
        for absent in ("audience", "title", "deliveries", "series", "budget"):
            self.assertNotIn(absent, got)


class LedgerAndQuestionTests(Workbench):
    """B2 and B3: what is in force, what stays open, and the questions that change the next decision."""

    def stored(self, text=None, statements=(), **fields):
        draft, _ = brief.draft_brief(text) if text else (doc(request="Vlog."), [])
        draft.update(fields)
        draft["statements"] = draft.get("statements", []) + list(statements)
        if not draft["statements"]:
            del draft["statements"]
        return self.brief(document=draft)["id"]

    def ledger(self, brief_id, **request):
        return self.brief("ledger", brief=brief_id, **request)

    def test_mandatory_statements_that_disagree_stay_unresolved(self):
        brief_id = self.stored("Il faut la musique. Pas de musique.")
        reply = self.ledger(brief_id)
        self.assertEqual([item["topic"] for item in reply["conflicts"]], ["music"])
        entry = next(item for item in self.ledger(brief_id, limit=50)["entries"] if item["topic"] == "music")
        self.assertIsNone(entry["chosen"])
        self.assertTrue(entry["conflict"])

    def test_an_agent_suggestion_cannot_override_the_media_permission(self):
        brief_id = self.stored(statements=[{"text": "allow external", "topic": "media_permission", "strength": "must", "origin": "agent",
                                            "value": "external_allowed"}])
        reply = self.brief("ledger", brief=brief_id, limit=50)
        entry = next(item for item in reply["entries"] if item["topic"] == "media_permission")
        self.assertEqual(entry["chosen"], reply["media_transfer"])
        self.assertEqual(entry["priority"], 1)
        self.assertEqual(entry["lost"][0]["what"], "external_allowed")

    def test_a_mandatory_interview_longer_than_the_runtime_is_infeasible(self):
        brief_id = self.stored("Trailer de 45 s.", statements=[{"text": "keep the interview", "topic": "keep", "strength": "must",
                                                                 "origin": "quoted", "value": 600}])
        reply = self.ledger(brief_id)
        self.assertEqual([item["topic"] for item in reply["conflicts"]], ["feasibility"])
        self.assertIn("600", reply["conflicts"][0]["why"].replace(".0", ""))

    def test_an_older_standing_preference_loses_to_the_brief_and_says_why(self):
        folder = self.root / "memory"
        folder.mkdir(exist_ok=True)
        preferences.add(folder, {"cutbridge_doc": {"type": "case", "version": 2}, "user_words": "I like fast cuts", "kind": "preference",
                                 "parameter": "cut_rhythm", "value": "fast", "applies_to": "always"}, "case_fast")
        brief_id = self.stored(statements=[{"text": "slow cuts", "topic": "cut_rhythm", "strength": "must", "origin": "quoted", "value": "slow"}])
        reply = self.brief("ledger", brief=brief_id, limit=50)
        entry = next(item for item in reply["entries"] if item["topic"] == "cut_rhythm")
        self.assertEqual(entry["chosen"], "slow")
        self.assertIn("loses to tier 2", entry["lost"][0]["why"])

    def test_pages_hold_every_entry_once(self):
        brief_id = self.stored("Pas de spoilers. Il faut la musique.")
        seen, cursor = [], None
        while True:
            reply = self.brief("ledger", brief=brief_id, limit=1, **({"cursor": cursor} if cursor else {}))
            seen += [item["topic"] for item in reply["entries"]]
            cursor = reply["next_cursor"]
            if cursor is None:
                break
        self.assertEqual(seen, sorted(set(seen)))
        self.assertEqual(len(seen), reply["total"])

    def test_same_brief_asks_timing_only_when_no_duration_is_stated(self):
        without = self.brief("questions", brief=self.stored("Je fais un vlog sympa"))
        self.folder = self.fresh_folder("duration")   # one live brief per workspace
        with_duration = self.brief("questions", brief=self.stored("Vlog de 30 secondes"))
        topics = lambda reply: {item["topic"] for group in reply["questions"] for item in group["questions"]}
        self.assertIn("duration", topics(without))
        self.assertNotIn("duration", topics(with_duration))

    def test_references_and_music_rights_add_questions_that_an_answer_or_statement_closes(self):
        references = [{"text": "the reference cut"}]
        brief_id = self.stored(statements=[{"text": "musique", "topic": "music", "strength": "should", "origin": "quoted"}], references=references)
        topics = lambda reply: {item["topic"] for group in reply["questions"] for item in group["questions"]}
        open_now = topics(self.brief("questions", brief=brief_id))
        self.assertTrue({"reference_traits", "music_rights"} <= open_now)
        self.folder = self.fresh_folder("answered")   # one live brief per workspace
        answered = self.stored(statements=[{"text": "musique", "topic": "music", "strength": "should", "origin": "quoted"},
                                           {"text": "licensed", "topic": "music_rights", "strength": "must", "origin": "quoted"}],
                               references=references, answers=[{"question": "reference_traits", "text": "pacing only", "by": "user"}])
        self.assertNotIn("music_rights", topics(self.brief("questions", brief=answered)))
        self.assertNotIn("reference_traits", topics(self.brief("questions", brief=answered)))

    def test_an_answered_question_is_never_asked_again_and_silence_authorizes_nothing(self):
        first = self.stored("Vlog.", answers=[{"question": "audience", "text": "gamers", "by": "user"}])
        first_folder, self.folder = self.folder, self.fresh_folder("second")   # one live brief per workspace
        second = self.stored("Vlog.", answers=[{"question": "audience", "text": "gamers", "by": "user"}])
        self.assertNotIn("audience", {item["topic"] for group in self.brief("questions", brief=second)["questions"] for item in group["questions"]})
        self.folder = first_folder
        for group in self.brief("questions", brief=first)["questions"]:
            for item in group["questions"]:
                self.assertFalse(item["default"]["authorized"])
        self.folder = self.fresh_folder("rights")
        rights = self.stored(statements=[{"text": "musique", "topic": "music", "strength": "should", "origin": "quoted"}],
                             answers=[{"question": "music_rights", "text": "fine", "by": "agent"}])
        self.assertIn("music_rights", {item["topic"] for group in self.brief("questions", brief=rights)["questions"] for item in group["questions"]})

    def test_a_delivery_duration_beats_a_standing_exception_and_records_the_loss(self):
        memory = self.root / "memory"
        memory.mkdir(exist_ok=True)
        preferences.add(memory, {"cutbridge_doc": {"type": "case", "version": 2}, "user_words": "Soixante secondes pour alpha.", "kind": "exception",
                                 "parameter": "duration", "value": 60, "applies_to": "this_video", "subject": {"project": "alpha"}}, "case_alpha")
        brief_id = self.stored("Bande-annonce de 45 secondes en 16:9, pas de spoilers.")
        alpha = {"project": "alpha"}
        entries = self.ledger(brief_id, context=alpha, limit=50)["entries"]
        entry = next(item for item in entries if item["topic"] == "duration_at_16_9")
        self.assertEqual(entry["chosen"], 45)
        self.assertIn("exception", entry["lost"][0]["why"])
        self.assertEqual(self.ledger(brief_id, context=alpha)["conflicts"], [])
        self.assertTrue(self.brief("seal", id=brief_id, context=alpha)["sealed"])


class GateTests(unittest.TestCase):
    """B4: the same request yields different checkpoints per mode; export, overwrite, transfer and protected changes never weaken."""

    def test_six_choices_in_each_mode(self):
        for mode, expected in {"guided": False, "collaborative": True, "autonomous": False}.items():
            brief_doc = {"mode": mode, "media_transfer": "session_model"}
            with self.subTest(mode=mode):
                self.assertEqual(brief.gate(brief_doc, "selects")["allowed"], expected)
                for never in ("export", "overwrite", "transfer", "protected_change"):
                    reply = brief.gate(brief_doc, never)
                    self.assertEqual((reply["allowed"], reply["needs"]), (False, ["user"]))

    def test_a_user_delegation_lifts_autonomy_only_for_its_decision(self):
        delegated = {"mode": "autonomous", "media_transfer": "session_model", "delegations": [{"what": "selects", "by": "user", "text": "pick"}]}
        self.assertTrue(brief.gate(delegated, "selects")["allowed"])
        self.assertFalse(brief.gate(delegated, "repair")["allowed"])
        self.assertFalse(brief.gate({**delegated, "delegations": [{"what": "export", "by": "user", "text": "go"}]}, "export")["allowed"])
        agent_only = {**delegated, "delegations": [{"what": "selects", "by": "agent", "text": "pick"}]}
        self.assertFalse(brief.gate(agent_only, "selects")["allowed"])

    def test_a_refused_viewing_permission_blocks_only_viewing(self):
        for mode in ("guided", "collaborative", "autonomous"):
            with self.subTest(mode=mode):
                reply = brief.gate({"mode": mode, "media_transfer": "none"}, "view")
                self.assertFalse(reply["allowed"])
                self.assertIn("viewing permission is none", reply["why"])
                for never in ("export", "overwrite", "transfer", "protected_change"):
                    self.assertFalse(brief.gate({"mode": mode, "media_transfer": "none"}, never)["allowed"])

    def test_creative_decisions_from_measurements_are_allowed_and_say_so(self):
        reply = brief.gate({"mode": "collaborative", "media_transfer": "none"}, "selects")
        self.assertTrue(reply["allowed"])
        self.assertIn("from measurements, not viewed", reply["why"])
        delegated = {"mode": "autonomous", "media_transfer": "none", "delegations": [{"what": "structure", "by": "user", "text": "cut it"}]}
        self.assertTrue(brief.gate(delegated, "structure")["allowed"])
        self.assertFalse(brief.gate({**delegated, "delegations": []}, "structure")["allowed"])
        for decision in ("structure", "effects"):
            reply = brief.gate({"mode": "collaborative", "media_transfer": "none"}, decision)
            self.assertTrue(reply["allowed"])
            self.assertIn("from measurements, not viewed", reply["why"])
        self.assertFalse(brief.gate({"mode": "guided", "media_transfer": "none"}, "selects")["allowed"])

    def test_an_absent_mode_means_guided_and_says_so(self):
        reply = brief.gate({"media_transfer": "session_model"}, "structure")
        self.assertFalse(reply["allowed"])
        self.assertIn("mode not set", reply["why"])


class BudgetTests(Workbench):
    """B5: actual use is counted once per stable id; the last slot is taken once."""

    def call(self, action, **request):
        return editorial.Call(self.bridge, "cutbridge_brief", {"action": action, "workspace": str(self.folder), "request": request}, {"agent": "t"}, 0)

    def test_the_last_slot_is_taken_once_from_two_sessions(self):
        self.brief(document=doc(request="Vlog.", budget={"sketches": 1}))
        outcomes = []

        def spend(ref):
            try:
                outcomes.append(brief.spend(self.call("spend", kind="sketch", ref=ref), "sketch", ref)["spent"])
            except ToolError as error:
                outcomes.append(str(error))
        threads = [threading.Thread(target=spend, args=(ref,)) for ref in ("sketch_a", "sketch_b")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sorted(outcome is True for outcome in outcomes), [False, True])
        self.assertTrue(any("exhausted" in outcome for outcome in outcomes if isinstance(outcome, str)))
        counted = brief.budget(Workspace(self.folder, self.bridge.home))
        self.assertEqual((counted["budgets"]["sketches"]["used"], counted["budgets"]["sketches"]["exhausted"]), (1, True))

    def test_two_processes_take_the_last_slot_once(self):
        self.brief(document=doc(request="Vlog.", budget={"sketches": 1}))
        children = [subprocess.Popen([sys.executable, "-c", CHILD_SPEND, str(self.bridge.home), str(self.folder), ref], cwd=str(ROOT),
                                     env=dict(os.environ), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                    for ref in ("sketch_a", "sketch_b")]
        outcomes = []
        for child in children:
            out, err = child.communicate(timeout=120)
            self.assertEqual(child.returncode, 0, err)
            outcomes.append(json.loads(out.strip().splitlines()[-1]))
        self.assertEqual(sorted("spent" in item for item in outcomes), [False, True])
        self.assertTrue(any("exhausted" in item.get("refused", "") for item in outcomes), outcomes)
        counted = brief.budget(Workspace(self.folder, self.bridge.home))
        self.assertEqual((counted["budgets"]["sketches"]["used"], counted["budgets"]["sketches"]["exhausted"]), (1, True))

    def test_exhaustion_refuses_new_work_and_keeps_review_open_without_resetting_the_count(self):
        stored = self.brief(document=doc(request="Vlog.", budget={"sketches": 1}))
        self.assertTrue(brief.spend(self.call("spend"), "sketch", "sketch_a")["spent"])
        with self.assertRaises(ToolError) as refused:
            brief.spend(self.call("spend"), "sketch", "sketch_b")
        self.assertIn("Nothing was spent", str(refused.exception))
        self.assertIsInstance(self.brief("ledger", brief=stored["id"]), dict)   # review and reading stay open when the budget is used up
        counted = brief.budget(Workspace(self.folder, self.bridge.home))
        self.assertEqual((counted["budgets"]["sketches"]["used"], counted["budgets"]["sketches"]["exhausted"]), (1, True))
        self.assertIn("always available", counted["review"])

    def test_the_same_ref_counts_once_and_documents_count_by_stable_id(self):
        self.brief(document=doc(request="Vlog.", budget={"directions": 3, "alternatives": 3}))
        self.assertTrue(brief.spend(self.call("spend"), "iteration", "run_1")["spent"])
        again = brief.spend(self.call("spend"), "iteration", "run_1")
        self.assertEqual((again["spent"], again["already_counted"]), (False, True))
        self.bridge.call("cutbridge_direction", {"action": "put", "workspace": str(self.folder), "document": {
            "cutbridge_doc": {"type": "proposal", "version": 1}, "scope": "direction", "kind": "alternative", "starting_point": "a cold open"}})
        counted = brief.budget(Workspace(self.folder, self.bridge.home))["budgets"]
        self.assertEqual((counted["directions"]["used"], counted["alternatives"]["used"], counted["iterations"]["used"]), (1, 1, 1))

    def test_a_changed_brief_refuses_spending_instead_of_lifting_the_budget(self):
        stored = self.brief(document=doc(request="Vlog.", budget={"sketches": 1}))
        path = self.folder / "documents" / f"{stored['id']}.json"
        path.write_text(path.read_text("utf-8").replace("Vlog.", "Vlog!"), "utf-8")
        with self.assertRaisesRegex(ToolError, "changed outside CutBridge"):
            brief.spend(self.call("spend"), "sketch", "sketch_a")
        self.assertFalse(any('"spend"' in path.read_text("utf-8") for path in (self.folder / "journal").iterdir()))

    def test_a_changed_newest_brief_is_refused_and_no_older_brief_answers_for_it(self):
        first = self.brief(document=doc(request="Vlog.", budget={"sketches": 1}))
        second = self.brief(document=doc(request="Vlog.", budget={"sketches": 9}, supersedes=first["id"]))
        path = self.folder / "documents" / f"{second['id']}.json"
        path.write_text(path.read_text("utf-8").replace("Vlog.", "Vlog!"), "utf-8")
        with self.assertRaisesRegex(ToolError, "changed outside CutBridge"):
            self.brief("budget")

    def test_the_viewing_permission_is_the_one_in_force_now_not_the_one_at_writing(self):
        os.environ["CUTBRIDGE_MEDIA_TRANSFER"] = "session_model"
        stored = self.brief(document=doc(request="Vlog.", mode="collaborative"))
        self.assertEqual(self.brief("gates", brief=stored["id"], decision="selects")["allowed"], True)
        os.environ["CUTBRIDGE_MEDIA_TRANSFER"] = "none"
        reply = self.brief("gates", brief=stored["id"], decision="selects")
        self.assertIn("from measurements, not viewed", reply["why"])
        reply = self.brief("gates", brief=stored["id"], decision="view")
        self.assertEqual((reply["allowed"], reply["needs"]), (False, ["user"]))
        self.assertIn("viewing permission is none", reply["why"])
        self.assertEqual(self.brief("ledger", brief=stored["id"])["media_transfer"], "none")

    def test_review_stays_available_when_the_budget_is_exhausted(self):
        brief_id = self.stored_vlog(budget={"iterations": 0})
        with self.assertRaisesRegex(ToolError, "exhausted"):
            brief.spend(self.call("spend"), "iteration", "run_1")
        self.assertEqual(self.brief("questions", brief=brief_id)["brief"], brief_id)

    def stored_vlog(self, **fields):
        return self.brief(document=doc(request="Vlog.", **fields))["id"]

    def test_an_amend_without_budget_keeps_the_replaced_budget_and_says_so(self):
        first = self.brief(document=doc(request="Vlog.", budget={"sketches": 1}))
        self.brief("seal", id=first["id"])
        self.assertTrue(brief.spend(self.call("spend"), "sketch", "sketch_a")["spent"])
        amended = self.brief("amend", document=doc(request="Vlog two.", supersedes=first["id"]))
        self.assertEqual(amended["budget_kept_from"], first["id"])
        self.assertEqual(self.brief("budget")["budgets"]["sketches"]["limit"], 1)
        with self.assertRaisesRegex(ToolError, "exhausted"):
            brief.spend(self.call("spend"), "sketch", "sketch_b")

    def test_an_amend_that_names_a_budget_replaces_it(self):
        first = self.brief(document=doc(request="Vlog.", budget={"sketches": 1}))
        self.brief("seal", id=first["id"])
        amended = self.brief("amend", document=doc(request="Vlog two.", supersedes=first["id"], budget={"sketches": 4}))
        self.assertNotIn("budget_kept_from", amended)
        self.assertEqual(self.brief("budget")["budgets"]["sketches"]["limit"], 4)

    def test_a_lost_journal_entry_makes_the_limit_unknown_and_refuses_spend(self):
        self.brief(document=doc(request="Vlog.", budget={"sketches": 1}))
        self.assertTrue(brief.spend(self.call("spend"), "iteration", "run_1")["spent"])   # an entry after the brief shows the gap
        put = next(path for path in sorted((self.folder / "journal").iterdir())
                   if json.loads(path.read_text("utf-8")).get("kind") == "put")
        put.unlink()
        before = self.journal()
        reply = brief.budget(Workspace(self.folder, self.bridge.home))
        self.assertEqual(reply["journal_gap"], [2])
        self.assertEqual((reply["budgets"]["sketches"]["limit"], reply["budgets"]["sketches"]["limit_known"]), (None, False))
        self.assertEqual(reply["budgets"]["iterations"]["used"], 1)
        with self.assertRaisesRegex(ToolError, "limit is unknown"):
            brief.spend(self.call("spend"), "sketch", "sketch_a")
        self.assertEqual(self.journal(), before)   # nothing was appended past the gap

    def test_a_new_alternative_is_refused_once_the_limit_is_used_up_but_a_later_version_is_not(self):
        self.brief(document=doc(request="Vlog.", budget={"alternatives": 1}))

        def proposal(**fields):
            return self.bridge.call("cutbridge_direction", {"action": "put", "workspace": str(self.folder), "document": {
                "cutbridge_doc": {"type": "proposal", "version": 1}, "scope": "direction", "kind": "alternative", "starting_point": "Red.", **fields}})
        first = proposal()
        with self.assertRaisesRegex(ToolError, "exhausted or unknown"):
            proposal(starting_point="Blue.")
        proposal(starting_point="Red, warmer.", supersedes=first["id"])   # a version of the same alternative takes no new slot
        self.assertEqual(brief.budget(Workspace(self.folder, self.bridge.home))["budgets"]["alternatives"]["used"], 1)

    def test_a_new_alternative_under_another_proposals_id_is_still_a_new_slot_and_a_changed_file_keeps_its_slot(self):
        self.brief(document=doc(request="Vlog.", budget={"alternatives": 1}))
        put = lambda kind, scope, look, **more: self.bridge.call("cutbridge_direction", {"action": "put", "workspace": str(self.folder), "document": {
            "cutbridge_doc": {"type": "proposal", "version": 1}, "scope": scope, "kind": kind, "starting_point": look, **more}})
        used = lambda: brief.budget(Workspace(self.folder, self.bridge.home))["budgets"]["alternatives"]["used"]
        first = put("alternative", "edit", "Red.")["id"]
        structure = put("structure", "direction", "Cold open.")["id"]
        with self.assertRaisesRegex(ToolError, "exhausted or unknown"):
            put("alternative", "edit", "Blue.", supersedes=structure)          # a new alternative, whatever it says it replaces
        path = next((self.folder / "documents").glob(f"{first}*"))
        path.write_text(path.read_text("utf-8").replace("Red.", "Red!"), "utf-8")
        self.assertEqual(used(), 1)                                            # changed outside CutBridge: the slot stays used
        with self.assertRaisesRegex(ToolError, "exhausted or unknown"):
            put("alternative", "edit", "Green.")

    def test_a_new_length_of_a_delivery_reopens_what_depends_on_the_length(self):
        document = doc(request="Vlog.", deliveries=[{"name": "9_16", "aspect": "9:16", "duration_seconds": 45}])
        old, wide = {**document, "id": "x"}, {**document, "deliveries": [{**document["deliveries"][0], "width": 1080, "height": 1920}]}
        longer = {**document, "deliveries": [{**document["deliveries"][0], "duration_seconds": 60}]}
        self.assertEqual(brief._changed(old, longer), ["deliveries", "duration"])
        self.assertEqual(brief._changed(old, wide), ["deliveries", "resolution"])

    def test_the_budget_of_a_1_4_brief_is_reported_and_blocks_no_proposal(self):
        put = lambda document: self.bridge.call("cutbridge_direction", {"action": "put", "workspace": str(self.folder), "document": document})
        put({"cutbridge_doc": {"type": "brief", "version": 1}, "mode": "guided", "budget": {"directions": 1}})
        for look in ("Red.", "Blue."):   # 1.4 stored both, and a workspace begun with it goes on
            put({"cutbridge_doc": {"type": "proposal", "version": 1}, "scope": "direction", "kind": "structure", "starting_point": look})
        row = brief.budget(Workspace(self.folder, self.bridge.home))["budgets"]["directions"]
        self.assertEqual((row["used"], row["limit"], row["exhausted"]), (2, 1, True))

    def test_a_later_version_of_a_proposal_counts_once_under_its_chain_root(self):
        self.brief(document=doc(request="Vlog.", budget={"alternatives": 3}))
        first = self.bridge.call("cutbridge_direction", {"action": "put", "workspace": str(self.folder), "document": {
            "cutbridge_doc": {"type": "proposal", "version": 1}, "scope": "direction", "kind": "alternative", "starting_point": "Red."}})
        second = self.bridge.call("cutbridge_direction", {"action": "put", "workspace": str(self.folder), "document": {
            "cutbridge_doc": {"type": "proposal", "version": 1}, "scope": "direction", "kind": "alternative", "starting_point": "Blue.",
            "status": "adopted", "supersedes": first["id"]}})
        again = brief.spend(self.call("spend"), "alternative", second["id"])
        self.assertEqual((again["spent"], again["already_counted"]), (False, True))
        self.assertEqual(brief.budget(Workspace(self.folder, self.bridge.home))["budgets"]["alternatives"]["used"], 1)


class SealTests(Workbench):
    """B6: a sealed intent is amended with a visible trail; the old version stays readable."""

    def base(self, **fields):
        return doc(request="Trailer de 45 s.", genre="trailer", statements=[
            {"text": "45 s", "topic": "duration", "strength": "must", "origin": "quoted", "value": 45},
            {"text": "chaud", "topic": "color", "strength": "must", "origin": "quoted", "value": "warm"}], **fields)

    def test_seal_refuses_unresolved_conflicts_and_records_a_declared_revision_only_with_both_tokens(self):
        conflicted = self.brief(document=doc(request="Vlog.", statements=[{"text": "musique", "topic": "music", "strength": "must", "origin": "quoted"},
                                                                          {"text": "pas", "topic": "music", "strength": "must", "origin": "quoted", "forbids": True}]))
        with self.assertRaisesRegex(ToolError, "unresolved conflicts"):
            self.brief("seal", id=conflicted["id"])
        self.folder = self.fresh_folder("sealed")   # one live brief per workspace
        sealed = self.brief(document=self.base())
        with self.assertRaisesRegex(ToolError, "together"):
            self.brief("seal", id=sealed["id"], project_token="0" * 32)
        reply = self.brief("seal", id=sealed["id"])
        self.assertEqual((reply["sealed"], reply["revision"]["basis"], reply["revision"]["live_read"]), (True, "none", False))
        with self.assertRaisesRegex(ToolError, "already sealed"):
            self.brief("seal", id=sealed["id"])

    def test_amend_lists_the_changed_topic_only_and_keeps_the_old_version_readable(self):
        old = self.brief(document=self.base())
        self.brief("seal", id=old["id"], project_token="0123456789abcdef0123456789abcdef", expected_revision="0123456789abcdef")
        amended = self.brief("amend", document=doc(request="Trailer de 45 s.", genre="trailer", supersedes=old["id"], statements=[
            {"text": "60 s", "topic": "duration", "strength": "must", "origin": "quoted", "value": 60},
            {"text": "chaud", "topic": "color", "strength": "must", "origin": "quoted", "value": "warm"}]))
        self.assertEqual(amended["changed"], ["duration"])
        self.assertEqual(amended["old_brief"], {"id": old["id"], "readable": True, "superseded_by": amended["id"]})
        got = self.bridge.call("cutbridge_direction", {"action": "get", "workspace": str(self.folder), "id": old["id"]})
        self.assertEqual(got["superseded_by"], amended["id"])
        self.assertEqual(next(item["value"] for item in got["document"]["statements"] if item["topic"] == "duration"), 45)
        self.assertNotIn("sealed", self.bridge.call("cutbridge_direction", {"action": "get", "workspace": str(self.folder), "id": amended["id"]}))
        with self.assertRaisesRegex(ToolError, "Nothing differs"):
            self.brief("amend", document=doc(request="Trailer de 45 s.", genre="trailer", supersedes=amended["id"], statements=[
                {"text": "60 s", "topic": "duration", "strength": "must", "origin": "quoted", "value": 60},
                {"text": "chaud", "topic": "color", "strength": "must", "origin": "quoted", "value": "warm"}]))

    def test_amend_needs_a_sealed_brief_and_only_the_newest_version_is_sealed(self):
        old = self.brief(document=self.base())
        changed = [{"text": "60 s", "topic": "duration", "strength": "must", "origin": "quoted", "value": 60}]
        with self.assertRaisesRegex(ToolError, "not sealed"):
            self.brief("amend", document=doc(request="Trailer de 45 s.", supersedes=old["id"], statements=changed))
        self.brief("seal", id=old["id"])
        amended = self.brief("amend", document=doc(request="Trailer de 45 s.", supersedes=old["id"], statements=changed))
        with self.assertRaisesRegex(ToolError, "superseded"):
            self.brief("seal", id=old["id"])
        self.assertEqual(self.brief("seal", id=amended["id"])["sealed"], True)

    def test_amend_leaves_every_stored_document_byte_for_byte(self):
        old = self.brief(document=self.base())
        self.brief("seal", id=old["id"])
        before = {path.name: path.read_bytes() for path in (self.folder / "documents").rglob("*") if path.is_file()}
        self.brief("amend", document=doc(request="Trailer de 45 s.", genre="trailer", supersedes=old["id"], statements=[
            {"text": "60 s", "topic": "duration", "strength": "must", "origin": "quoted", "value": 60}]))
        after = {path.name: path.read_bytes() for path in (self.folder / "documents").rglob("*") if path.is_file()}
        self.assertEqual({name: after[name] for name in before}, before)
        self.assertGreater(len(after), len(before))

    def test_amending_a_duration_reopens_only_the_intention_that_depends_on_it(self):
        old = self.brief(document=self.base())
        self.brief("seal", id=old["id"])
        intentions = {}
        for name, topics in (("timing", ["duration"]), ("colour", ["color"])):
            stored = self.bridge.call("cutbridge_direction", {"action": "put", "workspace": str(self.folder), "document": {
                "cutbridge_doc": {"type": "intention", "version": 1}, "stance": f"{name} choices.",
                "inputs": {"brief": old["id"], "topics": topics}}})
            self.bridge.call("cutbridge_direction", {"action": "seal", "workspace": str(self.folder), "id": stored["id"]})
            intentions[name] = stored["id"]
        before = {path.name: path.read_bytes() for path in (self.folder / "documents").iterdir()}
        amended = self.brief("amend", document=doc(request="Trailer de 45 s.", genre="trailer", supersedes=old["id"], statements=[
            {"text": "60 s", "topic": "duration", "strength": "must", "origin": "quoted", "value": 60},
            {"text": "chaud", "topic": "color", "strength": "must", "origin": "quoted", "value": "warm"}]))
        self.assertEqual(amended["changed"], ["duration"])
        self.assertEqual([item["id"] for item in amended["stale"]], [intentions["timing"]])
        seals = {json.loads(path.read_text("utf-8"))["refs"][0]: json.loads(path.read_text("utf-8"))["seq"]
                 for path in (self.folder / "journal").iterdir() if json.loads(path.read_text("utf-8")).get("kind") == "seal"}
        self.assertEqual((amended["stale"][0]["basis"], amended["stale"][0]["sealed_seq"]), ("declared topic list", seals[intentions["timing"]]))
        after = {name: (self.folder / "documents" / name).read_bytes() for name in before}
        self.assertEqual(after, before)   # the sealed intentions and the replaced brief stay byte for byte

    def test_a_dependent_document_is_stale_only_for_a_changed_topic_it_names(self):
        class Fake:
            def read(self, doc_id, info):
                return documents[doc_id], False
        documents = {"plan_a": {"inputs": {"brief": "old", "topics": ["duration"]}}, "plan_b": {"inputs": {"brief": "old", "topics": ["color"]}},
                     "plan_c": {"brief": "old"}, "other": {"inputs": {"brief": "elsewhere"}}}
        infos = {key: {"type": "plan"} for key in documents}
        stale = brief._dependents(Fake(), infos, "old", "new", ["duration"])
        self.assertEqual({item["id"]: item["basis"] for item in stale},
                         {"plan_a": "declared topic list", "plan_c": "no topic list: every changed topic counts"})

    def test_a_dropped_unknown_is_not_a_changed_topic(self):
        old = self.brief(document=self.base(unknowns=[{"topic": "audience", "question": "Who?", "why": "Pacing depends on it."}]))
        self.brief("seal", id=old["id"])
        amended = self.brief("amend", document=doc(request="Trailer de 45 s.", genre="trailer", supersedes=old["id"], statements=[
            {"text": "60 s", "topic": "duration", "strength": "must", "origin": "quoted", "value": 60},
            {"text": "chaud", "topic": "color", "strength": "must", "origin": "quoted", "value": "warm"}]))
        self.assertEqual(amended["changed"], ["duration"])

    def test_a_brief_cannot_be_superseded_by_a_plain_put_once_sealed(self):
        sealed = self.brief(document=self.base())
        self.brief("seal", id=sealed["id"])
        with self.assertRaisesRegex(ToolError, "use action amend"):
            self.bridge.call("cutbridge_direction", {"action": "put", "workspace": str(self.folder), "document": self.base(supersedes=sealed["id"])})


class SchemaTests(unittest.TestCase):
    def test_version_two_keeps_every_field_of_version_one(self):
        for key in FIELDS["brief"][0]:
            with self.subTest(field=key):
                self.assertIn(key, direction.schema("brief", 2)["properties"])

    def test_the_request_schema_refuses_unknown_fields(self):
        with self.assertRaises(ToolError):
            validate({"document": doc(unexpected=1)}, brief.STORE, "request")


class FirstUseClauseTests(unittest.TestCase):
    """Clause-level reading, French rights negations, and a music wish raising the rights question (audit memory-brief-context B1, B3)."""

    def test_a_rights_clause_beside_a_format_is_a_statement_and_raises_the_question(self):
        for text in ("Montage 60 fps en 4:5, musique non libre", "Montage 60 fps en 4:5, la musique n'est pas libre de droits"):
            doc_, _ = brief.draft_brief(text)
            music = [item for item in doc_["statements"] if item["topic"] == "music"]
            self.assertEqual(len(music), 1, text)
            self.assertTrue(music[0]["forbids"])
            self.assertIn("music_rights", [item["topic"] for item in doc_["unknowns"]])
            self.assertEqual(brief._unread(text, doc_), [], text)

    def test_a_music_wish_that_gives_no_statement_is_named_and_raises_the_rights_question(self):
        text = "Trailer 45 secondes, musique douce, ton drôle"
        doc_, _ = brief.draft_brief(text)
        self.assertIn("musique douce", brief._unread(text, doc_))
        self.assertIn("ton drôle", brief._unread(text, doc_))
        self.assertIn("music_rights", [item["topic"] for item in doc_["unknowns"]])

    def test_the_ledger_entry_of_a_forbidden_item_shows_its_text(self):
        row = {"topic": "music", "chosen": "forbidden", "tier": 1, "origin": "quoted", "scope": "brief", "source": "s1", "text": "musique non libre"}
        entries, conflicts = brief._resolve_rows([row])
        self.assertEqual((entries[0]["chosen"], entries[0]["text"], conflicts), ("forbidden", "musique non libre", []))

    def test_a_plain_no_music_does_not_raise_the_rights_question(self):
        doc_, _ = brief.draft_brief("Vlog 30 secondes, sans musique")
        self.assertNotIn("music_rights", [item["topic"] for item in doc_.get("unknowns", [])])


class FakeWorkspace:
    """Only what _counted reads: spend entries, the index and the documents."""
    def __init__(self, entries, docs):
        self._entries, self._docs = entries, docs

    def entries(self):
        return self._entries

    def index(self):
        return self._docs

    def read(self, doc_id, info):
        return {}, False


class SketchCountTests(unittest.TestCase):
    def test_a_stored_sketch_document_and_its_spend_are_one_slot(self):
        ws = FakeWorkspace([{"kind": "spend", "spend": "sketch", "ref": "sketch:cut"}], {"sketch_00001": {"type": "sketch"}})
        self.assertEqual(brief._counted(ws)["sketch"], {"sketch:cut"})


if __name__ == "__main__":
    unittest.main()
