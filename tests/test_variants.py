"""Creative variants (lot H1-H8). Simulated: temporary workspaces, a parent built through the real story actions, FFmpeg-made media
(the sketch and review tests are skipped without FFmpeg on PATH). No VEGAS, no mailbox.

Expected values are worked by hand in the comments (moment shares, discordant pairs, cut rates, fade frames, sketch frames), never
read back from the code.
"""

import hashlib
import json
import os
import shutil
import sys
from fractions import Fraction
from html.parser import HTMLParser
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from cutbridge import brief as briefs, clocks, edit_plan, editorial, media, variants
from cutbridge.bridge import Bridge
from cutbridge.direction import Workspace, digest, put_server
from cutbridge.schemas import ToolError
from cutbridge.server import MCPServer

ROOT = Path(__file__).resolve().parents[1]
FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
DIMS = ("intensity", "readability", "quality", "relevance", "novelty", "emotion", "music_fit", "narrative")
SRC_A, SRC_B = "src_aaaaaaaaaaaa", "src_bbbbbbbbbbbb"
STRUCTURE = [{"id": "hook", "role": "hook", "preferred": 2.0}, {"id": "development", "role": "development", "preferred": 2.0},
             {"id": "climax", "role": "climax", "preferred": 2.0}, {"id": "ending", "role": "ending", "preferred": 2.0}]
MEDIA_SECONDS = 20


def cid(number):
    return f"cand_{number:012x}"


def moment(number, source, start, end):
    values = {name: {"value": 0.9, "confidence": 0.9, "why": "test"} for name in DIMS}
    return {"id": cid(number), "source": source, "start": start, "end": end, "anchor": round((start + end) / 2, 3), "setup": None, "payoff": None,
            "dimensions": values, "score": 0.5, "coverage": 1.0, "energy_db": None, "reasons": ["test"], "observations": ["obs_1"], "flags": []}


def item(start, frames, sequence, name, speed=None):
    return {"id": name, "start": start, "frames": frames, "sequence": sequence, "candidate": name, "source": SRC_A, "in": "0",
            **({"speed": speed} if speed else {})}


def make_media(path, source):
    subprocess.run([media._tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-n", "-f", "lavfi", "-i",
                    f"{source}=size=320x180:rate=30:duration={MEDIA_SECONDS}", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)],
                   check=True, timeout=120)


class VariantMath(unittest.TestCase):
    """Pure measures and fade patterns, against values worked by hand."""

    def test_measure_matches_hand_worked_values(self):
        # Parent at 30 fps: m1 at 0, m2 at 30, m3 at 60, m4 at 90, each 30 frames. Child: m2, m1, m3, m5 at 0, 30, 60, 90.
        parent = [item(0, 30, "s", "m1"), item(30, 30, "s", "m2"), item(60, 30, "s", "m3"), item(90, 30, "s", "m4")]
        child = [item(0, 30, "s", "m2"), item(30, 30, "s", "m1"), item(60, 30, "s", "m3"), item(90, 30, "s", "m5")]
        found = variants.measure(parent, child, 30)
        self.assertEqual(found["moments"], {"parent": 4, "child": 4, "shared": 3, "new": 1})
        # Shared in child order m2, m1, m3: 3 pairs; only (m2, m1) is reversed against the parent (30 > 0).
        self.assertEqual(found["order"], {"pairs": 3, "discordant": 1})
        self.assertEqual(found["cut_frames_shared"], 4)                  # starts 0, 30, 60, 90 all occur in the parent
        self.assertEqual(found["cuts_per_minute"], {"parent": 45.0, "child": 45.0})   # 3 cuts over 120 frames = 4 s: 3 x 60 / 4
        self.assertTrue(found["different"])

    def test_renamed_or_recoloured_versions_have_the_same_content(self):
        parent = [item(0, 30, "s", "m1"), item(30, 30, "s", "m2")]
        renamed = [{**row, "id": f"x{number}", "why": "renamed"} for number, row in enumerate(parent)]
        self.assertFalse(variants.measure(parent, renamed, 30)["different"])
        self.assertEqual(variants.direction.digest(variants._content(parent)), variants.direction.digest(variants._content(renamed)))
        shifted = [parent[0], {**parent[1], "start": 31}]
        self.assertTrue(variants.measure(parent, shifted, 30)["different"])

    def test_fades_follow_the_direction_pattern(self):
        # s1: a (30 frames) then b (20); s2: c (40); s3: d (30). Fade = min(12, frames // 2) on a sequence's first and last clip.
        def row(name, start, frames, sequence):
            return {"id": name, "start": start, "frames": frames, "sequence": sequence}
        sequences = [{"id": "s1", "role": "hook"}, {"id": "s2", "role": "climax"}, {"id": "s3", "role": "ending"}]

        def fresh():
            return [row("a", 0, 30, "s1"), row("b", 30, 20, "s1"), row("c", 50, 40, "s2"), row("d", 90, 30, "s3")]
        items = fresh()
        variants._fades(items, sequences, "sequence_edges")
        got = {r["id"]: (r.get("fade_in", {}).get("frames"), r.get("fade_out", {}).get("frames")) for r in items}
        # a: fade in 12 (min(12, 15)); b: fade out 10 (min(12, 10)); c is alone in s2: 12 and 12; d: 12 in, 12 out.
        self.assertEqual(got, {"a": (12, None), "b": (None, 10), "c": (12, 12), "d": (12, 12)})
        items = fresh()
        variants._fades(items, sequences, "climax")
        self.assertEqual({r["id"] for r in items if "fade_in" in r or "fade_out" in r}, {"c"})
        items = fresh()
        variants._fades(items, sequences, "act_edges")
        self.assertEqual({r["id"] for r in items if "fade_in" in r or "fade_out" in r}, {"a", "b", "d"})
        items = fresh()
        variants._fades(items, sequences, "none")
        self.assertFalse(any("fade_in" in r or "fade_out" in r for r in items))


@unittest.skipUnless(FFMPEG, "FFmpeg is not on PATH")
class Fixture(unittest.TestCase):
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
        self.edit = self.root / "edit"
        self.edit.mkdir()
        self.ws = self.edit / "direction"
        self.ws.mkdir()
        self.bridge.call("cutbridge_direction", {"action": "init", "workspace": str(self.ws)})
        self.media_a, self.media_b = self.edit / "a.mp4", self.edit / "b.mp4"
        make_media(self.media_a, "testsrc")
        make_media(self.media_b, "smptehdbars")

    # helpers

    def ws_obj(self):
        return Workspace(self.ws, self.bridge.home)

    def put(self, doc_type, fields):
        return put_server(self.ws_obj(), doc_type, fields, {"agent": "test"})["id"]

    def doc(self, doc_id):
        ws = self.ws_obj()
        info = ws.index()[doc_id]
        document, modified = ws.read(doc_id, info)
        self.assertFalse(modified)
        return document

    def act(self, action, **request):
        return self.bridge.call("cutbridge_variants", {"action": action, "workspace": str(self.ws), "request": request})

    def budget(self, kind):
        return briefs.budget(self.ws_obj())["budgets"][kind]["used"]

    def seal_brief(self, budget):
        ws = self.ws_obj()
        brief_id = put_server(ws, "brief", {"request": "test request", "genre": "trailer", "deliveries": [], "statements": [],
                                            "budget": budget}, {"agent": "test"})["id"]
        with ws.lock():
            ws.append({"kind": "seal", "refs": [brief_id], "ledger": {"digest": "0" * 64, "entries": 0}, "revision": "0" * 16}, {"agent": "test"})
        return brief_id

    def source_record(self, key, path):
        stat = path.stat()
        return {"key": key, "path": str(path), "bytes": stat.st_size, "modified_ns": str(stat.st_mtime_ns), "duration": str(MEDIA_SECONDS),
                "has_video": True, "has_audio": False, "width": 320, "height": 180, "rate": "30/1", "variable": False, "video_start": "0"}

    def make_parent(self, budget=None, moments=None):
        """A sealed brief, a selection, a story stored by the real story action, and the plan drafted from that story."""
        brief = self.seal_brief(budget or {"directions": 2, "sketches": 2})
        if moments is None:
            moments = [moment(n, SRC_A, float(n - 1) * 4, float(n - 1) * 4 + 2) for n in range(1, 6)] + \
                      [moment(n, SRC_B, float(n - 6) * 4, float(n - 6) * 4 + 2) for n in range(6, 11)]
        selection = self.put("selection", {"generation": "g1", "recipe": "vertical@1", "weights": {name: 0.125 for name in DIMS},
                                           "sources": [SRC_A, SRC_B], "candidates": moments, "decisions": [], "groups": [], "relations": [],
                                           "pool": {}, "normalisation": "test", "brief": brief})
        reply = self.bridge.call("cutbridge_story", {"action": "store", "workspace": str(self.ws),
                                                     "request": {"brief": brief, "selection": selection, "structure": STRUCTURE, "seconds": 8, "rate": "30"}})
        story_doc = self.doc(reply["id"])
        body = {"title": "Parent", "purpose": "build", "timeline": {"rate": "30/1", "length": story_doc["timeline"]["length"], "width": 320,
                                                                    "height": 180, "origin": 0},
                "sources": [self.source_record(SRC_A, self.media_a), self.source_record(SRC_B, self.media_b)],
                "tracks": [{"key": "picture", "type": "video", "order": 0, "role": "picture"}],
                "items": [{"id": f"s{number:03d}", "kind": "clip", "track": "picture", "source": entry["source"], "in": entry["in"],
                           "start": entry["start"], "frames": entry["frames"], "candidate": entry["candidate"], "sequence": entry["sequence"],
                           "why": entry["why"]} for number, entry in enumerate(story_doc["order"], 1)],
                "sequences": [{key: seq[key] for key in ("id", "start", "end", "role", "purpose")} for seq in story_doc["sequences"]],
                "inputs": {"brief": brief, "story": reply["id"], "selection": selection}}
        report = edit_plan.validate_plan(body, self.ws_obj())
        self.assertTrue(report["ok"], report["problems"])
        return self.put("edit_plan", body), reply["id"]


class VariantActions(Fixture):
    def test_directions_differ_and_the_budget_of_two_explains_the_two_not_made(self):
        self.seal_brief({"directions": 2, "sketches": 2})
        found = self.act("directions", count=4)
        self.assertEqual(found["available"], ["cinematic", "dynamic"])
        self.assertEqual([row["direction"] for row in found["not_made"]], ["narrative", "experimental"])
        self.assertIn("0 used of 2", found["not_made"][0]["why"])   # the brief declares two; nothing is spent by reading
        differs = [tuple(sorted(found["directions"][name]["intended"].items())) for name in variants.DIRECTIONS]
        self.assertEqual(len(set(differs)), 4)
        for name in variants.DIRECTIONS:
            self.assertTrue(found["directions"][name]["may_vary"])
        self.assertEqual(self.budget("directions"), 0)   # reading spends nothing

    def test_fork_leaves_parent_untouched_and_refuses_an_identical_version_before_spending(self):
        plan, _ = self.make_parent()
        parent_hash = self.ws_obj().index()[plan]["hash"]
        child = self.act("fork", plan=plan, direction="cinematic")
        self.assertEqual(self.ws_obj().index()[plan]["hash"], parent_hash)
        self.assertEqual(self.doc(child["plan"])["inputs"]["parent"], plan)
        self.assertNotEqual(child["plan"], plan)
        self.assertEqual(self.budget("directions"), 1)
        # dynamic sets no fades; the parent has none, so this version is identical to the parent
        with self.assertRaisesRegex(ToolError, "identical"):
            self.act("fork", plan=plan, direction="dynamic")
        self.assertEqual(self.budget("directions"), 1)

    def test_a_clips_own_sound_follows_its_picture_and_is_never_a_moment(self):
        plan, story_id = self.make_parent(budget={"directions": 4, "sketches": 2, "iterations": 5})
        silent = edit_plan._body(self.doc(plan))
        for source in silent["sources"]:
            source.update(has_audio=True, audio_start="0")
        body = {**silent, "tracks": [*silent["tracks"], edit_plan.SOUND],
                "items": edit_plan.ride(silent["items"], {source["key"]: source for source in silent["sources"]})}
        self.assertEqual(variants._content(body["items"]), variants._content(silent["items"]))      # the same version, with its sound
        parent = self.put("edit_plan", body)
        self.assertTrue(edit_plan.validate_plan(body, self.ws_obj())["ok"])
        made = self.act("generate", plan=parent)["made"]
        self.assertTrue(made)
        for child in [self.doc(row["plan"]) for row in made] + [self.doc(self.act("fork", plan=parent, direction="cinematic")["plan"])]:
            pictures = {item["group"]: item for item in child["items"] if item["track"] == "picture"}
            sounds = [item for item in child["items"] if item["track"] == "sound"]
            self.assertEqual(len(sounds), len(pictures))
            for sound in sounds:
                for key in ("source", "in", "start", "frames", "fade_in", "fade_out"):
                    self.assertEqual(sound.get(key), pictures[sound["group"]].get(key), key)
        branch, plan_doc = made[0], self.doc(made[0]["plan"])
        first = next(item for item in plan_doc["items"] if item["track"] == "picture")
        with self.assertRaisesRegex(ToolError, "is the sound of"):
            self.act("trim", variant=branch["variant"], drop=[f"{first['id']}_sound"], reason="test")
        trimmed = self.doc(self.act("trim", variant=branch["variant"], shorten=[{"id": first["id"], "frames": first["frames"] - 10}], reason="test")["plan"])
        pair = [item for item in trimmed["items"] if item.get("group") == first["group"]]
        self.assertEqual([item["frames"] for item in pair], [first["frames"] - 10] * 2)
        self.assertEqual(trimmed["timeline"]["length"], plan_doc["timeline"]["length"] - 10)

    def test_the_third_fork_is_refused_by_the_budget_of_two_and_nothing_is_written(self):
        plan, _ = self.make_parent(budget={"directions": 2, "sketches": 2})
        self.act("fork", plan=plan, direction="cinematic")
        self.act("fork", plan=plan, direction="narrative")
        before = len(self.ws_obj().index())
        with self.assertRaisesRegex(ToolError, "exhausted"):
            self.act("fork", plan=plan, direction="experimental")
        self.assertEqual(len(self.ws_obj().index()), before)
        self.assertEqual(self.budget("directions"), 2)

    def test_generated_alternatives_are_structural_distinct_and_the_parent_is_unchanged(self):
        plan, story_id = self.make_parent(budget={"directions": 2, "sketches": 2, "iterations": 5})
        parent_hash = self.ws_obj().index()[plan]["hash"]
        found = self.act("generate", plan=plan)
        parent = self.doc(plan)
        self.assertEqual(self.ws_obj().index()[plan]["hash"], parent_hash)
        self.assertEqual(len(found["made"]) + len(found["refused"]), 4)
        digests = {variants.direction.digest(variants._content(parent["items"]))}
        for row in found["made"]:
            child = self.doc(row["plan"])
            self.assertTrue(row["distance"]["different"])
            self.assertIn("not capped", row["budget"])   # this brief declares no alternatives limit
            self.assertTrue(variants._structural(row["distance"]), row["direction"])
            self.assertEqual(child["inputs"]["parent"], plan)
            digests.add(variants.direction.digest(variants._content(child["items"])))
        self.assertEqual(len(digests), 1 + len(found["made"]))   # every made version is distinct from the parent and from each other
        for row in found["refused"]:
            self.assertTrue(row["why"])
        self.assertEqual(found["variety"], "full" if len(found["made"]) == 4 else "limited")

    def test_experimental_replaces_only_the_climax_clip_with_hand_worked_measures(self):
        # Parent: four 60-frame clips back to back at 30 fps (240 frames, 3 cuts). Experimental excludes the parent's climax moment.
        plan, _ = self.make_parent(budget={"directions": 2, "sketches": 2, "iterations": 5})
        parent = self.doc(plan)
        climax = next(row for row in parent["items"] if row["sequence"] == "climax")
        found = self.act("generate", plan=plan)
        self.assertEqual([row["direction"] for row in found["made"]], ["experimental"])
        refused = {row["direction"]: row["why"] for row in found["refused"]}
        self.assertIn("effects only", refused["cinematic"])
        self.assertIn("effects only", refused["narrative"])
        self.assertIn("identical", refused["dynamic"])
        child = self.doc(found["made"][0]["plan"])
        self.assertNotIn(climax["candidate"], [row["candidate"] for row in child["items"]])
        distance = found["made"][0]["distance"]
        self.assertEqual(distance["moments"], {"parent": 4, "child": 4, "shared": 3, "new": 1})
        self.assertEqual(distance["order"], {"pairs": 3, "discordant": 0})            # the three shared moments keep their order
        self.assertEqual(distance["cut_frames_shared"], 4)                             # every cut stays where the parent had it
        self.assertEqual(distance["cuts_per_minute"], {"parent": 22.5, "child": 22.5})  # 3 cuts x 60 x 30 / 240 frames
        self.assertEqual({row["sequence"]: (row.get("fade_in", {}).get("frames"), row.get("fade_out", {}).get("frames")) for row in child["items"]},
                         {"hook": (None, None), "development": (None, None), "climax": (12, 12), "ending": (None, None)})   # min(12, 60 // 2)

    def test_sparse_sources_are_disclosed_and_no_version_is_invented(self):
        # One moment per sequence and nothing else: no direction can add a moment, reorder or move a cut.
        moments = [moment(n, SRC_A, float(n - 1) * 4, float(n - 1) * 4 + 2) for n in range(1, 5)]
        plan, _ = self.make_parent(moments=moments)
        found = self.act("generate", plan=plan)
        self.assertEqual(found["made"], [])
        self.assertEqual(found["variety"], "limited")
        self.assertEqual(len(found["refused"]), 4)
        self.assertIn("0 of 4", found["disclosure"])
        self.assertEqual(self.budget("alternatives"), 0)

    def test_listing_resumes_by_cursor_and_costs_no_budget(self):
        plan, _ = self.make_parent(budget={"directions": 3, "sketches": 2})
        for name in ("cinematic", "narrative", "experimental"):
            self.act("fork", plan=plan, direction=name)
        spent = self.budget("directions")
        first = self.bridge.call("cutbridge_variants", {"action": "list", "workspace": str(self.ws), "request": {}, "limit": 2})
        self.assertEqual(len(first["variants"]), 2)
        self.assertIsNotNone(first["next_cursor"])
        second = self.bridge.call("cutbridge_variants", {"action": "list", "workspace": str(self.ws), "request": {}, "limit": 2,
                                                         "cursor": first["next_cursor"]})
        self.assertEqual(len(second["variants"]), 1)
        self.assertEqual(second["total"], 3)
        self.assertEqual(first["variants"][0]["sketches"], 0)   # readback shows no sketch and no decision yet
        self.assertIsNone(first["variants"][0]["decision"])
        self.assertTrue(first["variants"][0]["compliant"])
        self.assertEqual(self.budget("directions"), spent)

    def test_compare_separates_hard_compliance_from_preference_and_names_no_winner_without_one(self):
        plan, _ = self.make_parent()
        cinematic = self.act("fork", plan=plan, direction="cinematic")["variant"]
        experimental = self.act("fork", plan=plan, direction="experimental")["variant"]
        silent = self.act("compare", variants=[cinematic, experimental])
        self.assertIsNone(silent["winner"])
        self.assertIn("no human answer", silent["basis"])
        self.assertEqual(sorted(silent["compliant"]), sorted([cinematic, experimental]))
        chosen = self.act("compare", variants=[cinematic, experimental], preference={"variant": experimental, "words": "the climax fades"})
        self.assertEqual(chosen["winner"], experimental)
        self.assertEqual(chosen["basis"], {"user_words": "the climax fades"})
        with self.assertRaisesRegex(ToolError, "not compared"):
            self.act("compare", variants=[cinematic, experimental], preference={"variant": plan, "words": "x"})

    def test_a_hard_failure_ranks_last_and_cannot_win_even_when_preferred(self):
        plan, _ = self.make_parent()
        cinematic = self.act("fork", plan=plan, direction="cinematic")["variant"]
        experimental = self.act("fork", plan=plan, direction="experimental")["variant"]
        stale_plan = self.doc(self.doc(experimental)["plan"])["title"]   # the experimental plan's title, a stable identity here
        real_stale = edit_plan.stale

        def stale(ws, plan_body):
            return [{"input": "src_x", "why": "changed on disk"}] if plan_body["title"] == stale_plan else real_stale(ws, plan_body)
        with patch.object(edit_plan, "stale", side_effect=stale):
            found = self.act("compare", variants=[experimental, cinematic],
                             preference={"variant": experimental, "words": "the climax fades"})
        self.assertEqual(found["rows"][0]["variant"], cinematic)                  # compliance orders the rows, not a preference
        self.assertFalse(next(row for row in found["rows"] if row["variant"] == experimental)["hard"]["ok"])
        self.assertEqual(found["compliant"], [cinematic])
        self.assertIsNone(found["winner"])
        self.assertIn("fails hard compliance", found["basis"])

    def test_adopt_records_words_and_sequences_and_keeps_every_plan_and_sketch(self):
        plan, _ = self.make_parent()
        cinematic = self.act("fork", plan=plan, direction="cinematic")["variant"]
        adopted = self.act("adopt", variant=cinematic, words="Use the cinematic opening.", sequences=["hook"])
        self.assertEqual(adopted["sequences"], ["hook"])
        self.assertEqual(self.doc(adopted["adoption"])["by"], "user")
        with self.assertRaisesRegex(ToolError, "no sequence"):
            self.act("adopt", variant=cinematic, words="x", sequences=["nowhere"])

    def test_combine_builds_a_contiguous_child_and_refuses_an_unknown_sequence(self):
        plan, _ = self.make_parent()
        cinematic = self.act("fork", plan=plan, direction="cinematic")["variant"]
        experimental = self.act("fork", plan=plan, direction="experimental")["variant"]
        before = len(self.ws_obj().index())
        with self.assertRaisesRegex(ToolError, "no sequence"):
            self.act("combine", parts=[{"variant": cinematic, "sequences": ["hook"]}, {"variant": experimental, "sequences": ["ghost"]}])
        self.assertEqual(len(self.ws_obj().index()), before)
        parent_items = self.doc(plan)["items"]
        first_part = [row for row in parent_items if row["sequence"] in ("hook", "development")]
        span = max(row["start"] + row["frames"] for row in first_part) - min(row["start"] for row in first_part)
        made = self.act("combine", parts=[{"variant": cinematic, "sequences": ["hook", "development"]},
                                          {"variant": experimental, "sequences": ["ending"]}])
        child = self.doc(made["plan"])
        # The second part starts where the first one ends (no gap): its own span is measured from the parent's clips, not assumed.
        self.assertEqual(made["junctions"], [{"at": span, "from": 1, "to": 2, "gap": 0}])
        second_part = [row for row in child["items"] if row["id"].startswith("p2_")]
        self.assertEqual(min(row["start"] for row in second_part), span)
        self.assertEqual(made["phase"], "unverified")   # no music_start recorded in the parts
        self.assertEqual(self.doc(made["variant"])["status"], "needs_preview")


@unittest.skipUnless(FFMPEG, "FFmpeg is not on PATH")
class SketchAndReview(Fixture):
    def test_sketch_matches_planned_frames_and_time_remaps_a_speed_change(self):
        # Two clips: 60 frames each capped to 45 (1.5 s at 30 fps); the second at speed 2 reads 3.0 s of source and plays 1.5 s.
        body = {"title": "Speed", "purpose": "build", "timeline": {"rate": "30/1", "length": 90, "width": 320, "height": 180, "origin": 0},
                "sources": [self.source_record(SRC_A, self.media_a)], "tracks": [{"key": "picture", "type": "video", "order": 0, "role": "picture"}],
                "items": [{"id": "s1", "kind": "clip", "track": "picture", "source": SRC_A, "in": "2", "start": 0, "frames": 60},
                          {"id": "s2", "kind": "clip", "track": "picture", "source": SRC_A, "in": "5", "start": 60, "frames": 60, "speed": 2}],
                "inputs": {}}
        plan = self.put("edit_plan", body)
        variant = self.put("variant", {"kind": "fork", "parent": plan, "plan": plan, "digest": "0" * 64, "status": "unreviewed"})
        out = self.edit / "sketch.mp4"
        reply = self.act("sketch", variant=variant, file=str(out), width=160)
        self.assertEqual(reply["frames"], 90)
        self.assertEqual(reply["render"], False)
        self.assertLessEqual(abs(reply["seconds"] - 3.0), 1.5 / 30)
        self.assertTrue(out.exists())
        stored = self.doc(reply["sketch"])
        self.assertEqual([row["start"] for row in stored["spans"]], [0, 45])
        self.assertEqual(stored["spans"][1]["speed"], 2.0)
        self.assertEqual(stored["file"]["sha256"], hashlib.sha256(out.read_bytes()).hexdigest())
        with self.assertRaisesRegex(ToolError, "exists"):
            self.act("sketch", variant=variant, file=str(out), width=160)
        self.assertEqual(self.budget("sketches"), 1)   # counted once for the variant
        second = self.edit / "sketch2.mp4"
        self.act("sketch", variant=variant, file=str(second), width=160)
        self.assertEqual(self.budget("sketches"), 1)

    def test_a_failed_encode_leaves_no_file_and_the_spent_slot_stays_spent(self):
        plan, _ = self.make_parent(budget={"directions": 2, "sketches": 2})
        cinematic = self.act("fork", plan=plan, direction="cinematic")["variant"]
        out = self.edit / "failed.mp4"
        with patch.object(media, "_run", side_effect=ToolError("ffmpeg failed: simulated")):
            with self.assertRaisesRegex(ToolError, "simulated"):
                self.act("sketch", variant=cinematic, file=str(out), width=160)
        self.assertFalse(out.exists())
        self.assertEqual(self.budget("sketches"), 1)   # a failed attempt is not refunded

    def test_a_source_changed_on_disk_refuses_the_sketch_before_spending(self):
        plan, _ = self.make_parent(budget={"directions": 2, "sketches": 2})
        cinematic = self.act("fork", plan=plan, direction="cinematic")["variant"]
        with self.media_a.open("ab") as handle:
            handle.write(b"x")
        with self.assertRaisesRegex(ToolError, "differs from the size and time"):
            self.act("sketch", variant=cinematic, file=str(self.edit / "moved.mp4"), width=160)
        self.assertEqual(self.budget("sketches"), 0)

    def test_sketch_and_review_work_in_an_accented_folder(self):
        plan, _ = self.make_parent(budget={"directions": 3, "sketches": 4})
        cinematic = self.act("fork", plan=plan, direction="cinematic")["variant"]
        experimental = self.act("fork", plan=plan, direction="experimental")["variant"]
        accented = self.edit / "Élan café"
        accented.mkdir()
        first = self.act("sketch", variant=cinematic, file=str(accented / "côté.mp4"), width=160)["sketch"]
        second = self.act("sketch", variant=experimental, file=str(accented / "été.mp4"), width=160)["sketch"]
        folder = self.edit / "Révision ünïcode"
        folder.mkdir()
        review = self.act("review", sketches=[first, second], folder=str(folder), reviewer_context="names")
        self.assertTrue((folder / "index.html").exists())
        self.assertFalse(review["blind"])
        self.assertIn("The reviewer knew the variant names.", (folder / "index.html").read_text("utf-8"))

    def test_combine_marks_a_music_phase_mismatch_between_parts(self):
        plan, _ = self.make_parent()
        cinematic = self.act("fork", plan=plan, direction="cinematic")["variant"]
        # A second plan with the same tracks and clips, recorded with another music phase.
        body = {key: value for key, value in self.doc(plan).items() if key not in variants.STRIP}
        body["inputs"] = {**body["inputs"], "music_start": "1/2"}
        other = self.put("edit_plan", body)
        other_variant = self.put("variant", {"kind": "fork", "parent": other, "plan": other, "digest": "0" * 64, "status": "unreviewed"})
        made = self.act("combine", parts=[{"variant": cinematic, "sequences": ["hook"]}, {"variant": other_variant, "sequences": ["ending"]}])
        self.assertEqual(made["phase"], "mismatch")
        self.assertTrue(any("music phase differs" in note for note in made["notes"]))
        self.assertEqual(self.doc(made["plan"])["inputs"]["parent"], self.doc(cinematic)["plan"])   # the first part's plan

    def test_review_is_blind_balanced_neutral_and_reveal_matches_the_hidden_order(self):
        plan, _ = self.make_parent(budget={"directions": 3, "sketches": 4})
        cinematic = self.act("fork", plan=plan, direction="cinematic")["variant"]
        experimental = self.act("fork", plan=plan, direction="experimental")["variant"]
        first = self.act("sketch", variant=cinematic, file=str(self.edit / "c.mp4"), width=160)["sketch"]
        second = self.act("sketch", variant=experimental, file=str(self.edit / "e.mp4"), width=160)["sketch"]
        folder = self.edit / "review1"
        folder.mkdir()
        review = self.act("review", sketches=[first, second], folder=str(folder), reviewer_context="none")
        self.assertTrue(review["blind"])
        page = (folder / "index.html").read_text("utf-8")
        for leak in (cinematic, experimental, first, second, plan, "cinematic", "experimental", SRC_A, SRC_B, "Parent", "direction"):
            self.assertNotIn(leak, page)
        self.assertIn("Blind excerpt review", page)
        self.assertIn('aria-label="Excerpt A"', page)
        self.assertIn('aria-label="Excerpt B"', page)
        self.assertEqual(hashlib.sha256((folder / "a.mp4").read_bytes()).hexdigest(), self.doc(first)["file"]["sha256"])
        stored = self.doc(review["review"])
        self.assertEqual(stored["order"], [first, second])   # the first review keeps the order given
        (self.edit / "review2").mkdir()
        again = self.act("review", sketches=[first, second], folder=str(self.edit / "review2"), reviewer_context="brief")
        self.assertEqual(self.doc(again["review"])["order"], [second, first])   # the second review of the pair is reversed
        self.assertFalse(self.doc(again["review"])["blind"])
        revealed = self.act("reveal", review=review["review"])
        self.assertEqual(revealed["revealed"], {"a": cinematic, "b": experimental})
        self.assertEqual(self.act("reveal", review=review["review"])["revealed"], revealed["revealed"])   # idempotent
        self.assertTrue(revealed["blind"])

    def test_a_reveal_without_the_answer_leaves_the_answer_open_for_the_reviewer(self):
        plan, _ = self.make_parent(budget={"directions": 3, "sketches": 4})
        cinematic = self.act("fork", plan=plan, direction="cinematic")["variant"]
        experimental = self.act("fork", plan=plan, direction="experimental")["variant"]
        first = self.act("sketch", variant=cinematic, file=str(self.edit / "c.mp4"), width=160)["sketch"]
        second = self.act("sketch", variant=experimental, file=str(self.edit / "e.mp4"), width=160)["sketch"]
        folder = self.edit / "review1"
        folder.mkdir()
        review = self.act("review", sketches=[first, second], folder=str(folder), reviewer_context="none")
        self.assertIsNone(self.act("reveal", review=review["review"])["answer"])
        answered = self.act("reveal", review=review["review"], choice="a", words="The first one is calmer.")
        self.assertEqual(answered["answer"]["words"], "The first one is calmer.")
        self.assertEqual((answered["revealed"], answered["answer"]["variant"]), ({"a": cinematic, "b": experimental}, cinematic))
        with self.assertRaisesRegex(ToolError, "already revealed"):
            self.act("reveal", review=review["review"], choice="b", words="Changed my mind.")

    def test_review_refuses_a_sketch_whose_file_changed_and_writes_nothing(self):
        plan, _ = self.make_parent(budget={"directions": 3, "sketches": 4})
        cinematic = self.act("fork", plan=plan, direction="cinematic")["variant"]
        experimental = self.act("fork", plan=plan, direction="experimental")["variant"]
        first = self.act("sketch", variant=cinematic, file=str(self.edit / "c.mp4"), width=160)["sketch"]
        second = self.act("sketch", variant=experimental, file=str(self.edit / "e.mp4"), width=160)["sketch"]
        (self.edit / "c.mp4").write_bytes(b"changed")
        folder = self.edit / "review3"
        folder.mkdir()
        with self.assertRaisesRegex(ToolError, "changed"):
            self.act("review", sketches=[first, second], folder=str(folder), reviewer_context="none")
        self.assertFalse((folder / "index.html").exists())
        self.assertFalse((folder / "a.mp4").exists())

    def test_sketches_survive_adoption_and_a_rejected_one(self):
        plan, _ = self.make_parent(budget={"directions": 2, "sketches": 2})
        cinematic = self.act("fork", plan=plan, direction="cinematic")["variant"]
        out = self.edit / "kept.mp4"
        sketch = self.act("sketch", variant=cinematic, file=str(out), width=160)["sketch"]
        self.act("adopt", variant=cinematic, words="Keep only the opening.", sequences=["hook"])
        self.assertTrue(out.exists())
        self.assertEqual(self.doc(sketch)["render"], False)


class VariantsRound2(Fixture):
    """Ramps, excerpts, leaks, playback, delivery faults, combined spans and music alignment, each against a hand-worked value."""

    def test_a_cut_moves_onto_the_music_point_only_within_a_quarter_second(self):
        # 120 BPM from 0 s: a beat every 0.5 s, downbeats at 0, 2, 4 s. Music starts 0.1 s into the timeline (3 frames at 30 fps).
        doc = {"start": 0, "end": 20, "accents": [], "sections": [], "segments": [{"id": "s", "start": 0, "end": 20, "bpm": 120, "first_beat": 0,
                                                                                   "beats_per_bar": 4, "downbeat": 0, "confidence": "high",
                                                                                   "origin": "measured"}]}
        fps = Fraction(30)
        items = [item(0, 60, "s", "a"), item(60, 60, "s", "b"), item(120, 60, "s", "c")]
        # cut at 2.0 s is file 1.9 s: the nearest downbeat is 2.0 s on the timeline 2.1 s, 3 frames later; the same at 4 s and 6 s.
        self.assertEqual(variants._align(items, fps, doc, Fraction(1, 10), "downbeat"), 2)
        self.assertEqual([(row["start"], row["frames"]) for row in items], [(0, 63), (63, 60), (123, 57)])
        far = [item(0, 60, "s", "a"), item(60, 60, "s", "b"), item(120, 60, "s", "c")]
        # music at 0.6 s: the nearest downbeat is 0.6 s away from every cut, more than MAX_SHIFT: nothing moves
        self.assertEqual(variants._align(far, fps, doc, Fraction(3, 5), "downbeat"), 0)
        self.assertEqual([(row["start"], row["frames"]) for row in far], [(0, 60), (60, 60), (120, 60)])

    def test_a_ramp_sketch_reads_its_source_through_the_native_curve(self):
        # Speed 1 at 0 s rising linearly to 3 at 2 s: v(t) = 1 + t. The sketch shows 45 frames (1.5 s), which read
        # the integral of v from 0 to 1.5 = 1.5 + 1.125 = 2.625 s of source: an average speed of 1.75.
        body = {"title": "Ramp", "purpose": "build", "timeline": {"rate": "30/1", "length": 60, "width": 320, "height": 180, "origin": 0},
                "sources": [self.source_record(SRC_A, self.media_a)], "tracks": [{"key": "picture", "type": "video", "order": 0, "role": "picture"}],
                "items": [{"id": "s1", "kind": "clip", "track": "picture", "source": SRC_A, "in": "2", "start": 0, "frames": 60,
                           "ramp": [{"frame": 0, "speed": 1}, {"frame": 60, "speed": 3}], "fade_in": {"frames": 6}}],
                "inputs": {}}
        plan = self.put("edit_plan", body)
        variant = self.put("variant", {"kind": "fork", "parent": plan, "plan": plan, "digest": "0" * 64, "status": "unreviewed"})
        reply = self.act("sketch", variant=variant, file=str(self.edit / "ramp.mp4"), width=160)
        self.assertEqual(reply["frames"], 45)
        self.assertAlmostEqual(reply["seconds"], 1.5, delta=1.5 / 30)
        stored = self.doc(reply["sketch"])
        self.assertAlmostEqual(stored["spans"][0]["speed"], 1.75, places=3)
        self.assertTrue(any("average speed" in note for note in stored["approximation"]))
        self.assertTrue(any("s1: not drawn: fade_in" in note for note in stored["omitted"]))   # the fade is named, not silently dropped
        self.assertFalse(reply["render"])

    def test_a_ramp_that_reads_no_source_is_refused_before_spending(self):
        body = {"title": "Hold", "purpose": "build", "timeline": {"rate": "30/1", "length": 30, "width": 320, "height": 180, "origin": 0},
                "sources": [self.source_record(SRC_A, self.media_a)], "tracks": [{"key": "picture", "type": "video", "order": 0, "role": "picture"}],
                "items": [{"id": "s1", "kind": "clip", "track": "picture", "source": SRC_A, "in": "2", "start": 0, "frames": 30,
                           "ramp": [{"frame": 0, "speed": 0}, {"frame": 30, "speed": 0}]}], "inputs": {}}
        plan = self.put("edit_plan", body)
        variant = self.put("variant", {"kind": "fork", "parent": plan, "plan": plan, "digest": "0" * 64, "status": "unreviewed"})
        with self.assertRaisesRegex(ToolError, "reads no source"):
            self.act("sketch", variant=variant, file=str(self.edit / "hold.mp4"), width=160)
        self.assertEqual(self.budget("sketches"), 0)

    def test_an_excerpt_describes_the_render_and_a_refusal_starts_nothing(self):
        plan, _ = self.make_parent(budget={"directions": 2, "sketches": 2})
        cinematic = self.act("fork", plan=plan, direction="cinematic")["variant"]
        before = len(self.ws_obj().index())
        target = self.edit / "excerpt.mp4"
        reply = self.act("excerpt", variant=cinematic, file=str(target), renderer="R", template="T")   # default 10 s; the plan is 8 s
        self.assertEqual(reply["request"], {"action": "vegas_render", "arguments": {"path": str(target), "renderer": "R", "template": "T",
                                                                                     "start": 0, "duration": 8.0, "overwrite": False}})
        self.assertFalse(reply["submitted"])
        self.assertFalse(target.exists())                    # described, not rendered
        self.assertEqual(self.doc(reply["excerpt"])["submitted"], False)
        refused = self.act("refuse", excerpt=reply["excerpt"], words="Not this cut.")
        self.assertEqual(refused["decision"], "refused")
        self.assertEqual(self.doc(refused["revision"])["decision"], "refused")
        self.assertEqual(self.doc(refused["revision"])["words"], "Not this cut.")
        self.assertEqual(len(self.ws_obj().index()), before + 2)   # the excerpt and its refusal revision, nothing else
        self.assertFalse(target.exists())
        self.assertEqual(self.budget("sketches"), 0)
        target.write_bytes(b"x")   # a file already there: the request is refused rather than pointed at it
        with self.assertRaisesRegex(ToolError, "exists"):
            self.act("excerpt", variant=cinematic, file=str(target), renderer="R", template="T")

    def test_sketch_files_carry_no_title_of_their_source(self):
        tagged = self.edit / "tagged.mp4"
        subprocess.run([media._tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-n", "-f", "lavfi", "-i", "testsrc=size=320x180:rate=30:duration=4",
                        "-metadata", "title=Leakcheck-cinematic", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(tagged)], check=True, timeout=120)
        self.assertIn(b"Leakcheck", tagged.read_bytes())   # the source carries the title
        body = {"title": "Tagged", "purpose": "build", "timeline": {"rate": "30/1", "length": 30, "width": 320, "height": 180, "origin": 0},
                "sources": [self.source_record("src_cccccccccccc", tagged)], "tracks": [{"key": "picture", "type": "video", "order": 0, "role": "picture"}],
                "items": [{"id": "s1", "kind": "clip", "track": "picture", "source": "src_cccccccccccc", "in": "0", "start": 0, "frames": 30}], "inputs": {}}
        plan = self.put("edit_plan", body)
        variant = self.put("variant", {"kind": "fork", "parent": plan, "plan": plan, "digest": "0" * 64, "status": "unreviewed"})
        out = self.edit / "clean.mp4"
        self.act("sketch", variant=variant, file=str(out), width=160)
        self.assertNotIn(b"Leakcheck", out.read_bytes())

    def test_review_records_that_each_excerpt_decodes_and_how_long_it_is(self):
        plan, _ = self.make_parent(budget={"directions": 3, "sketches": 4})
        cinematic = self.act("fork", plan=plan, direction="cinematic")["variant"]
        experimental = self.act("fork", plan=plan, direction="experimental")["variant"]
        first = self.act("sketch", variant=cinematic, file=str(self.edit / "c2.mp4"), width=160)
        second = self.act("sketch", variant=experimental, file=str(self.edit / "e2.mp4"), width=160)
        folder = self.edit / "review-playback"
        folder.mkdir()
        review = self.act("review", sketches=[first["sketch"], second["sketch"]], folder=str(folder), reviewer_context="none")
        playback = self.doc(review["review"])["playback"]
        self.assertTrue(playback["a"]["decodes"] and playback["b"]["decodes"])
        self.assertAlmostEqual(playback["a"]["seconds"], first["seconds"], delta=0.05)
        self.assertAlmostEqual(playback["b"]["seconds"], second["seconds"], delta=0.05)
        self.assertIn("not verified", playback["viewing"])

    def test_a_broken_delivery_ranks_last_and_a_wrong_length_sketch_is_a_fault(self):
        plan, _ = self.make_parent(budget={"directions": 2, "sketches": 2})
        good = self.act("fork", plan=plan, direction="cinematic")["variant"]
        # 2 s planned from 19 s of a 20 s file: the plan itself reads past the end (refused by validation), and the sketch is one second long.
        body = {"title": "Broken", "purpose": "build", "timeline": {"rate": "30/1", "length": 60, "width": 320, "height": 180, "origin": 0},
                "sources": [self.source_record(SRC_A, self.media_a)], "tracks": [{"key": "picture", "type": "video", "order": 0, "role": "picture"}],
                "items": [{"id": "s1", "kind": "clip", "track": "picture", "source": SRC_A, "in": "19", "start": 0, "frames": 60}], "inputs": {}}
        broken_plan = self.put("edit_plan", body)
        broken = self.put("variant", {"kind": "fork", "parent": broken_plan, "plan": broken_plan, "digest": "0" * 64, "status": "unreviewed"})
        sketch = self.act("sketch", variant=broken, file=str(self.edit / "broken.mp4"), width=160)
        self.assertAlmostEqual(self.doc(sketch["sketch"])["measured_seconds"], 1.0, delta=0.1)
        found = self.act("compare", variants=[broken, good], preference={"variant": broken, "words": "the short one"})
        self.assertEqual(found["rows"][0]["variant"], good)
        broken_row = next(row for row in found["rows"] if row["variant"] == broken)
        self.assertFalse(broken_row["hard"]["ok"])
        self.assertEqual(broken_row["delivery"]["sketch_faults"], 1)
        self.assertGreaterEqual(broken_row["delivery"]["problems"], 2)
        self.assertEqual(found["winner"], None)
        self.assertIn("fails hard compliance", found["basis"])

    def test_combine_moves_kept_rows_with_their_span_and_lists_the_rest(self):
        plan, _ = self.make_parent(budget={"directions": 2, "sketches": 2})
        body = {key: value for key, value in self.doc(plan).items() if key not in variants.STRIP}
        body["tracks"] = [*body["tracks"], {"key": "music", "type": "audio", "order": 0, "role": "music"}]
        body["markers"] = [{"frame": 30, "label": "in hook"}, {"frame": 200, "label": "in ending"}]
        body["ducks"] = [{"track": "music", "speech": [{"start": 10, "end": 40}]}, {"track": "music", "speech": [{"start": 170, "end": 190}]}]
        body["envelopes"] = [{"track": "music", "points": [{"frame": 190, "volume_db": 0}, {"frame": 230, "volume_db": -6}]}]
        body["subtitles"] = {"cues": [{"start": 20, "end": 40, "text": "one"}, {"start": 190, "end": 210, "text": "two"}]}
        for item in body["items"]:
            if item["sequence"] == "ending":
                item["anchor"] = {"source": "0", "target": "6"}   # timeline seconds: the clip starts at 6 s
        annotated = self.put("edit_plan", body)
        one = self.put("variant", {"kind": "fork", "parent": plan, "plan": annotated, "digest": "0" * 64, "status": "unreviewed"})
        two = self.put("variant", {"kind": "fork", "parent": plan, "plan": annotated, "digest": "1" * 64, "status": "unreviewed"})
        made = self.act("combine", parts=[{"variant": one, "sequences": ["hook", "development"]}, {"variant": two, "sequences": ["ending"]}])
        child = self.doc(made["plan"])
        # Part one keeps 0 to 120 frames, part two 180 to 240 and moves 60 frames earlier: the ending starts at frame 120.
        self.assertEqual(sorted(row["frame"] for row in child["markers"]), [30, 140])
        self.assertEqual([row["speech"] for row in child["ducks"]], [[{"start": 10, "end": 40}]])
        self.assertEqual([point["frame"] for point in child["envelopes"][0]["points"]], [130, 170])
        self.assertEqual([(cue["start"], cue["end"]) for cue in child["subtitles"]["cues"]], [(20, 40), (130, 150)])
        ending = next(item for item in child["items"] if item["id"].startswith("p2_"))
        self.assertEqual(ending["start"], 120)
        self.assertEqual(ending["anchor"]["target"], "4")                    # 6 s moved 2 s earlier with its clip
        self.assertTrue(any(note.startswith("1 ducks not carried") for note in made["notes"]))
        self.assertTrue(any("place them again" in note for note in made["notes"]))

    def test_list_shows_sketch_status_and_unresolved_choices_without_spending(self):
        plan, story_id = self.make_parent(budget={"directions": 2, "sketches": 2})
        cinematic = self.act("fork", plan=plan, direction="cinematic")["variant"]
        spent = self.budget("sketches")
        row = self.act("list", plan=plan)["variants"][0]
        self.assertEqual(row["sketch_status"], "not sketched")
        self.assertEqual(row["unresolved"], len(self.doc(story_id)["unresolved"]))
        self.assertEqual(row["excerpts"], [])
        self.assertEqual(self.budget("sketches"), spent)
        self.assertEqual(row["variant"], cinematic)

    def test_generate_places_cuts_on_the_music_the_plan_names_and_says_when_it_cannot(self):
        # A 120 BPM music map with downbeats at 0, 2, 4 s and no accents or sections. The plan's music starts 0.1 s into the timeline.
        plan, _ = self.make_parent(budget={"directions": 2, "sketches": 2, "iterations": 5})
        stat = self.media_a.stat()
        music_id = self.put("music_map", {"target": {"path": str(self.media_a), "bytes": stat.st_size, "modified_ns": str(stat.st_mtime_ns),
                                                     "sha256": media.file_sha256(self.media_a)},
                                          "audio_stream": 0, "start": 0, "end": 20, "gaps": [], "recipe": {"name": "test"},
                                          "segments": [{"id": "seg1", "start": 0, "end": 20, "bpm": 120, "first_beat": 0, "beats_per_bar": 4,
                                                        "downbeat": 0, "confidence": "high", "origin": "measured"}]})
        body = {key: value for key, value in self.doc(plan).items() if key not in variants.STRIP}
        body["inputs"] = {**body["inputs"], "music_map": music_id, "music_start": "1/10"}
        timed = self.put("edit_plan", body)
        found = self.act("generate", plan=timed)
        refused = {row["direction"]: row["why"] for row in found["refused"]}
        # no accents or sections in the map: those directions have no point to land on, and say so before anything is spent
        self.assertIn("moves no cut onto the music's accent", refused["dynamic"])
        self.assertIn("moves no cut onto the music's section", refused["narrative"])
        self.assertIn("cuts moved onto the plan's music map", found["disclosure"])
        for row in found["made"]:
            if row["grid"]:
                self.assertGreaterEqual(row["cuts_on_music"], 1, row["direction"])
            else:
                self.assertEqual(row["cuts_on_music"], 0)          # experimental asks for off-beat cuts: nothing is moved
        self.assertEqual(self.budget("alternatives"), len(found["made"]))

    def test_the_alternatives_budget_stops_generate_and_says_so(self):
        plan, _ = self.make_parent(budget={"directions": 2, "sketches": 2, "alternatives": 1})
        found = self.act("generate", plan=plan)
        self.assertLessEqual(len(found["made"]), 1)
        self.assertLessEqual(self.budget("alternatives"), 1)
        self.assertEqual(len(found["made"]) + len(found["refused"]) + len(found["not_made"]), 4)
        self.assertTrue(all(row["why"] for row in found["refused"]))   # each refusal names its reason
        self.assertTrue(all(row["why"] for row in found["not_made"]))
        self.assertTrue(all("budget" not in row for row in found["made"]))   # a declared limit needs no note

    def test_a_fork_leaves_its_siblings_unchanged(self):
        plan, _ = self.make_parent(budget={"directions": 3, "sketches": 2})
        cinematic = self.act("fork", plan=plan, direction="cinematic")
        narrative = self.act("fork", plan=plan, direction="narrative")
        digests = {plan: self.ws_obj().index()[plan]["hash"], cinematic["plan"]: self.ws_obj().index()[cinematic["plan"]]["hash"]}
        self.act("fork", plan=plan, direction="experimental")
        for doc_id, digest in digests.items():
            self.assertEqual(self.ws_obj().index()[doc_id]["hash"], digest)
        self.assertEqual(self.doc(narrative["plan"])["inputs"]["parent"], plan)


@unittest.skipUnless(FFMPEG, "FFmpeg is not on PATH")
class CombinedReadiness(Fixture):
    """H7: a combined version is ready only when recorded documents meet each need. A blocked forecast, an audit of another revision and a
    statement meet nothing. The facts are stored with the workspace's own schemas (VEGAS is not called)."""

    def preview(self, plan, verdict):
        return self.put("preview", {"plan": plan, "unit": 0, "units": 1, "steps_sha256": "0" * 64, "preview_id": "1" * 32,
                                    "project_token": "a" * 32, "revision": "b" * 16, "verdict": verdict, "steps": 1, "forecast": {}})

    def applied(self, plan, revision):
        self.put("execution", {"plan": plan, "unit": 0, "units": 1, "steps_sha256": "0" * 64, "project_token": "a" * 32,
                               "revision_before": "b" * 16, "revision_after": revision, "state": "completed"})

    def audit(self, revision):
        stat = self.media_a.stat()
        return self.put("audit", {"target": {"path": str(self.media_a), "bytes": stat.st_size, "modified_ns": str(stat.st_mtime_ns),
                                             "sha256": media.file_sha256(self.media_a)}, "audit_key": "e" * 24, "verdict": "review", "scope": "render",
                                  "counts": {}, "measures": {}, "recipe": {"check_version": 1},
                                  "links": {"render": {"job_id": "f" * 32, "status": "joined", "region": {"start": 0, "duration": 4},
                                                       "project_token": "a" * 32, "revision": revision}}, "coverage": [], "findings": []})

    def test_adopting_without_a_fresh_preview_says_needs_preview_and_apply_refuses_the_older_preview(self):
        plan, _ = self.make_parent(budget={"directions": 3, "sketches": 2})
        first = self.act("fork", plan=plan, direction="cinematic")["variant"]
        second = self.act("fork", plan=plan, direction="experimental")["variant"]
        made = self.act("combine", parts=[{"variant": first, "sequences": ["hook"]}, {"variant": second, "sequences": ["ending"]}])
        self.preview(plan, "ready")                                  # a preview of the parent, made before the combination: not of this plan
        adopted = self.act("adopt", variant=made["variant"], words="Keep this join.")
        self.assertEqual((adopted["ready"], adopted["state"]), (False, "needs_preview"))
        self.assertIn("nothing may be applied", adopted["apply"])
        stored = self.doc(adopted["adoption"])   # the stored decision says what the reply says, so a later reader sees it
        self.assertEqual((stored["state"], stored["apply"], stored["ready"]), ("needs_preview", adopted["apply"], False))
        call = editorial.Call(self.bridge, "cutbridge_edit_plan", {"action": "apply", "workspace": str(self.ws)}, {"agent": "test"}, 0)
        project = {"project_token": "a" * 32, "revision": "b" * 16, "project_path": str(self.media_a)}
        with patch.object(edit_plan, "_project", return_value=project):
            with self.assertRaisesRegex(ToolError, "No preview 1+ of unit 0"):   # the parent's preview is not this plan's
                edit_plan.apply_unit(call, made["plan"], 0, "1" * 32, "a" * 32, "b" * 16, {"by": "agent"})

    def test_readiness_flips_only_when_documents_meet_each_need(self):
        plan, _ = self.make_parent(budget={"directions": 3, "sketches": 2})
        first = self.act("fork", plan=plan, direction="cinematic")["variant"]
        second = self.act("fork", plan=plan, direction="experimental")["variant"]
        made = self.act("combine", parts=[{"variant": first, "sequences": ["hook"]}, {"variant": second, "sequences": ["ending"]}])

        def row():
            return next(item for item in self.act("list")["variants"] if item["variant"] == made["variant"])
        self.assertEqual((row()["ready"], row()["unmet"]), (False, variants.NEEDS))
        self.preview(made["plan"], "blocked")
        self.assertEqual(row()["unmet"], variants.NEEDS)            # a blocked forecast meets no need
        ready_preview = self.preview(made["plan"], "ready")
        self.assertEqual(row()["unmet"], [variants.NEEDS[1]])       # the forecast meets the first need only
        self.applied(made["plan"], "d" * 16)
        self.audit("c" * 16)                                        # an audit of another revision does not join this applied state
        self.assertEqual(row()["unmet"], [variants.NEEDS[1]])
        audit = self.audit("d" * 16)
        self.assertEqual((row()["ready"], row()["unmet"]), (True, []))
        adopted = self.act("adopt", variant=made["variant"], words="Keep this join.")
        self.assertIs(adopted["ready"], True)
        self.assertEqual([check["met_by"] for check in adopted["checks"]], [[ready_preview], [audit]])   # each need names what meets it
        self.assertIs(self.doc(adopted["adoption"])["ready"], True)


class _Page(HTMLParser):
    """The review page as a reader meets it: every tag with its attributes, visible text, accessible names and the code block."""
    VOID = {"meta", "link", "img", "input", "br", "source", "track"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tags, self.text, self.names, self.title, self.code, self._open = [], [], [], "", "", []

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))
        self.names += [value or "" for key, value in attrs if key in ("aria-label", "title", "alt")]
        if tag not in self.VOID:
            self._open.append(tag)

    def handle_endtag(self, tag):
        if self._open and self._open[-1] == tag:
            self._open.pop()

    def handle_data(self, data):
        if "style" in self._open or "script" in self._open:
            return
        self.text.append(data)
        self.title += data if "title" in self._open else ""
        self.code += data if "code" in self._open else ""

    def of(self, tag):
        return [attributes for name, attributes in self.tags if name == tag]


class VariantsRound3(Fixture):
    """Lot H work added in round 3: directions explained, trim, abandon, review page, peaks, combination records and the shortlist."""

    def test_asking_two_of_four_directions_explains_the_two_not_made_without_a_declared_limit(self):
        plan, _ = self.make_parent(budget={"directions": 2, "sketches": 2, "iterations": 5})   # no alternatives limit declared
        found = self.act("generate", plan=plan, directions=["experimental", "cinematic", "dynamic", "narrative"], count=1)
        self.assertEqual([row["direction"] for row in found["made"]], ["experimental"])
        self.assertEqual(found["asked"], 1)
        self.assertEqual([row["direction"] for row in found["not_made"]], ["cinematic", "dynamic", "narrative"])
        self.assertTrue(all("not tried: 1 asked and made" == row["why"] for row in found["not_made"]))
        self.assertEqual(found["refused"], [])
        self.assertIn("not capped", found["made"][0]["budget"])

    def test_asking_two_with_a_declared_limit_of_one_explains_the_budget(self):
        plan, _ = self.make_parent(budget={"directions": 2, "sketches": 2, "alternatives": 1})
        found = self.act("generate", plan=plan, directions=["experimental", "cinematic", "dynamic", "narrative"], count=2)
        self.assertEqual(len(found["made"]), 1)
        self.assertEqual(len(found["not_made"]), 3)
        self.assertEqual(found["not_made"][0]["why"], "alternatives budget: 1 used of 1; not tried, nothing spent")
        self.assertEqual(self.budget("alternatives"), 1)
        self.assertEqual(found["variety"], "limited")

    def test_trim_changes_one_branch_and_leaves_parent_and_siblings_byte_identical(self):
        plan, _ = self.make_parent(budget={"directions": 3, "sketches": 2, "iterations": 2})
        first = self.act("fork", plan=plan, direction="cinematic")["variant"]
        second = self.act("fork", plan=plan, direction="experimental")["variant"]
        branch = self.doc(first)["plan"]
        watched = [plan, first, second, branch, self.doc(second)["plan"]]
        before = {doc_id: self.ws_obj().index()[doc_id]["hash"] for doc_id in watched}
        a, b, c, d = sorted(self.doc(branch)["items"], key=lambda row: row["start"])
        for left, right in ((a, b), (b, c), (c, d)):
            self.assertEqual(right["start"], left["start"] + left["frames"])   # contiguous: the arithmetic below relies on it
        length = self.doc(branch)["timeline"]["length"]
        reply = self.act("trim", variant=first, shorten=[{"id": b["id"], "frames": b["frames"] - 10}], drop=[a["id"]], reason="The opening is slow.")
        child = self.doc(reply["plan"])
        kept = {row["id"]: row for row in child["items"]}
        self.assertNotIn(a["id"], kept)
        # b takes a's place and is 10 frames shorter; c and d move up by a's frames and the 10 cut frames
        self.assertEqual((kept[b["id"]]["start"], kept[b["id"]]["frames"]), (a["start"], b["frames"] - 10))
        self.assertEqual(kept[c["id"]]["start"], c["start"] - a["frames"] - 10)
        self.assertEqual(kept[d["id"]]["start"], d["start"] - a["frames"] - 10)
        self.assertEqual(child["timeline"]["length"], length - a["frames"] - 10)
        variant = self.doc(reply["variant"])
        self.assertEqual((variant["kind"], variant["replaces"], variant["parent"], variant["plan"]), ("trimmed", first, plan, reply["plan"]))
        self.assertEqual(reply["sequences_removed"], [a["sequence"]])
        self.assertTrue(reply["parent_unchanged"])
        self.assertEqual(self.budget("iterations"), 1)
        with self.assertRaisesRegex(ToolError, "identical"):   # the same copy again is a version already made: nothing spent
            self.act("trim", variant=first, shorten=[{"id": b["id"], "frames": b["frames"] - 10}], drop=[a["id"]], reason="again")
        self.assertEqual(self.budget("iterations"), 1)
        for doc_id, digest in before.items():
            self.assertEqual(self.ws_obj().index()[doc_id]["hash"], digest, doc_id)

    def test_trim_refuses_an_unnamed_clip_that_runs_across_the_cut_and_stores_nothing(self):
        plan, _ = self.make_parent(budget={"directions": 2, "sketches": 2, "iterations": 2})
        body = edit_plan._body(self.doc(plan))
        body["sources"][1]["has_audio"] = True
        body["tracks"].append({"key": "music", "type": "audio", "order": 1, "role": "music"})
        picture = sorted(body["items"], key=lambda row: row["start"])
        total = picture[-1]["start"] + picture[-1]["frames"]
        body["items"].append({"id": "m1", "kind": "clip", "track": "music", "source": SRC_B, "in": "0", "start": 0, "frames": total})
        music = self.put("edit_plan", body)
        fps = clocks.rate(body["timeline"]["rate"])
        variant = self.put("variant", {"kind": "fork", "direction": "cinematic", "parent": plan, "plan": music, "digest": digest(variants._content(body["items"])),
                                       "status": "unreviewed", "distance": variants.measure(body["items"], body["items"], fps),
                                       "may_vary": [], "must_keep": variants.MUST_KEEP})
        before = len(self.ws_obj().index())
        with self.assertRaisesRegex(ToolError, "m1 run across the removed frames"):   # m1 would keep its full length past the closed gap
            self.act("trim", variant=variant, shorten=[{"id": picture[1]["id"], "frames": picture[1]["frames"] - 10}], reason="x")
        self.assertEqual(len(self.ws_obj().index()), before)
        self.assertEqual(self.budget("iterations"), 0)

    def test_trim_refuses_what_is_not_a_change_and_stores_nothing(self):
        plan, _ = self.make_parent(budget={"directions": 2, "sketches": 2, "iterations": 2})
        first = self.act("fork", plan=plan, direction="cinematic")["variant"]
        a = min(self.doc(self.doc(first)["plan"])["items"], key=lambda row: row["start"])
        before = len(self.ws_obj().index())
        for request, message in (({"shorten": [], "drop": []}, "names no item"),
                                 ({"shorten": [{"id": a["id"], "frames": a["frames"]}]}, "not shorter"),
                                 ({"drop": ["nowhere"]}, "has no item")):
            with self.assertRaisesRegex(ToolError, message):
                self.act("trim", variant=first, reason="x", **request)
        self.assertEqual(len(self.ws_obj().index()), before)
        self.assertEqual(self.budget("iterations"), 0)

    def test_a_second_decision_is_refused_and_abandoning_keeps_every_source_and_sketch(self):
        plan, _ = self.make_parent(budget={"directions": 2, "sketches": 2})
        cinematic = self.act("fork", plan=plan, direction="cinematic")["variant"]
        out = self.edit / "abandoned.mp4"
        self.act("sketch", variant=cinematic, file=str(out), width=160)
        watched = [self.media_a, self.media_b, out]
        digests = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in watched}
        with self.assertRaisesRegex(ToolError, "no sequence"):
            self.act("adopt", variant=cinematic, decision="abandon", words="x", sequences=["hook"])
        decision = self.act("adopt", variant=cinematic, decision="abandon", words="Too slow for the reveal.", reason="pacing")
        self.assertEqual(decision["decision"], "abandoned")
        stored = self.doc(decision["adoption"])
        self.assertEqual((stored["decision"], stored["words"]), ("abandoned", "Too slow for the reveal."))
        with self.assertRaisesRegex(ToolError, "already has a decision"):
            self.act("adopt", variant=cinematic, words="Use it after all.", sequences=["hook"])
        for path, digest in digests.items():
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), digest, path.name)

    def test_the_review_page_is_complete_for_a_person_and_its_excerpts_play_from_its_folder(self):
        plan, _ = self.make_parent(budget={"directions": 3, "sketches": 4})
        cinematic = self.act("fork", plan=plan, direction="cinematic")["variant"]
        experimental = self.act("fork", plan=plan, direction="experimental")["variant"]
        first = self.act("sketch", variant=cinematic, file=str(self.edit / "p1.mp4"), width=160)["sketch"]
        second = self.act("sketch", variant=experimental, file=str(self.edit / "p2.mp4"), width=160)["sketch"]
        folder = self.edit / "page"
        folder.mkdir()
        review = self.act("review", sketches=[first, second], folder=str(folder), reviewer_context="none")
        text = (folder / "index.html").read_text("utf-8")
        page = _Page()
        page.feed(text)
        self.assertEqual(sorted(path.name for path in folder.iterdir()), ["a.mp4", "b.mp4", "index.html"])
        videos = page.of("video")
        self.assertEqual([video["src"] for video in videos], ["a.mp4", "b.mp4"])
        for video in videos:
            self.assertIn("controls", video)                                    # the native controls are keyboard reachable
            self.assertNotIn("tabindex", video)
            self.assertIn(video["aria-label"], ("Excerpt A", "Excerpt B"))
            self.assertTrue((folder / video["src"]).is_file())
        self.assertFalse([value for tag, attributes in page.tags for key, value in attributes.items()
                          if key in ("src", "href") and value and "://" in value], "the page names no network address")
        self.assertNotIn("script", {tag for tag, _ in page.tags})   # no script: nothing runs from the folder
        self.assertEqual([area["id"] for area in page.of("textarea")], ["note"])
        self.assertIn("note", [label.get("for") for label in page.of("label")])
        self.assertIn(f'"review": "{review["review"]}"', page.code)               # the exact request names this review
        self.assertIn('"action": "reveal"', page.code)
        visible = " ".join([page.title, *page.text, *page.names])
        for name in (cinematic, experimental, first, second, plan, "cinematic", "experimental", "Parent"):
            self.assertNotIn(name, visible)
            self.assertNotIn(name, text)
        self.assertEqual(page.title, "Blind excerpt review")
        with self.assertRaisesRegex(ToolError, "go together"):   # a choice without the reviewer's words is refused
            self.act("reveal", review=review["review"], choice="a")
        revealed = self.act("reveal", review=review["review"], choice="b", words="The second one lands.")
        self.assertEqual(revealed["answer"]["variant"], revealed["revealed"]["b"])
        with self.assertRaisesRegex(ToolError, "already revealed"):
            self.act("reveal", review=review["review"], choice="a", words="Changed my mind.")
        self.assertEqual(self.act("reveal", review=review["review"])["answer"]["choice"], "b")
        for path in sorted(folder.glob("*.mp4")):
            probed = subprocess.run([media._tool("ffprobe"), "-v", "error", "-show_entries", "format_tags:stream_tags", "-of", "json", str(path)],
                                    capture_output=True, text=True, timeout=60, check=True).stdout
            for name in (cinematic, experimental, "cinematic", "experimental", "Parent"):
                self.assertNotIn(name, probed, path.name)

    def test_pace_and_peaks_are_measured_on_the_plan(self):
        plan, _ = self.make_parent(budget={"directions": 2, "sketches": 2})
        cinematic = self.act("fork", plan=plan, direction="cinematic")["variant"]
        row = self.row(cinematic, self.act("fork", plan=plan, direction="experimental")["variant"])
        # four 60-frame clips back to back at 30 fps: 8 s, three cuts, holds of 2 s
        self.assertEqual(row["pace"], {"clips": 4, "seconds": 8.0, "cuts_per_10s": 3.75, "longest_hold_seconds": 2.0, "mean_hold_seconds": 2.0})
        # every candidate of the selection has intensity 0.9, above the 0.8 peak line: four peaks of four clips
        self.assertEqual((row["peaks"]["source"], row["peaks"]["high"], row["peaks"]["clips"], row["peaks"]["unknown"]), ("selection", 4, 4, 0))

    def test_a_selection_below_the_peak_line_counts_no_peak(self):
        moments = [moment(n, SRC_A, float(n - 1) * 4, float(n - 1) * 4 + 2) for n in range(1, 6)] + \
                  [moment(n, SRC_B, float(n - 6) * 4, float(n - 6) * 4 + 2) for n in range(6, 11)]
        for row in moments:
            row["dimensions"]["intensity"]["value"] = 0.2
        plan, _ = self.make_parent(moments=moments)
        row = self.row(self.act("fork", plan=plan, direction="cinematic")["variant"], self.act("fork", plan=plan, direction="experimental")["variant"])
        self.assertEqual((row["peaks"]["high"], row["peaks"]["clips"]), (0, 4))   # measured zero: the clips are known and none is a peak

    def test_peaks_come_from_the_music_map_when_the_plan_places_its_music(self):
        plan, _ = self.make_parent(budget={"directions": 2, "sketches": 2})
        stat = self.media_a.stat()
        segment = {"id": "seg1", "start": 0, "end": 20, "bpm": 120, "first_beat": 0, "beats_per_bar": 4, "downbeat": 0, "confidence": "high",
                   "origin": "measured"}
        music_id = self.put("music_map", {"target": {"path": str(self.media_a), "bytes": stat.st_size, "modified_ns": str(stat.st_mtime_ns),
                                                     "sha256": media.file_sha256(self.media_a)},
                                          "audio_stream": 0, "start": 0, "end": 20, "gaps": [], "recipe": {"name": "test"}, "segments": [segment],
                                          "accents": [{"time": 0.0, "strength": 0.9, "band": "low"}, {"time": 1.9, "strength": 0.9, "band": "low"},
                                                      {"time": 7.95, "strength": 0.9, "band": "low"}]})
        body = {key: value for key, value in self.doc(plan).items() if key not in variants.STRIP}
        body["inputs"] = {**body["inputs"], "music_map": music_id, "music_start": "1/10"}
        timed = self.put("edit_plan", body)
        row = self.row(self.act("fork", plan=timed, direction="cinematic")["variant"], self.act("fork", plan=timed, direction="experimental")["variant"])
        # accents at 0.1, 2.0 and 8.05 timeline seconds = frames 3, 60 and 242 (242 is past the 240-frame picture)
        self.assertEqual(row["peaks"], {"source": "music_map", "accents": 3, "on_picture": 2, "on_cut": 1, "on_picture_per_10s": 2.5})

    def test_combining_records_its_junctions_dropped_parts_and_the_needs_and_adopting_it_twice_is_refused(self):
        plan, _ = self.make_parent(budget={"directions": 3, "sketches": 2})
        first = self.act("fork", plan=plan, direction="cinematic")["variant"]
        second = self.act("fork", plan=plan, direction="experimental")["variant"]
        hook = next(row for row in self.doc(plan)["items"] if row["sequence"] == "hook")
        made = self.act("combine", parts=[{"variant": first, "sequences": ["hook"]}, {"variant": second, "sequences": ["ending"]}])
        stored = self.doc(made["variant"])
        self.assertEqual(stored["junctions"], [{"at": hook["frames"], "from": 1, "to": 2, "gap": 0}])
        self.assertEqual(stored["dropped"], [{"variant": first, "sequences": ["development", "climax", "ending"], "clips": 3},
                                             {"variant": second, "sequences": ["hook", "development", "climax"], "clips": 3}])
        self.assertEqual(stored["needs"], variants.NEEDS)
        self.assertEqual(made["needs"], variants.NEEDS)
        adopted = self.act("adopt", variant=made["variant"], words="Keep this join.")
        self.assertEqual((adopted["decision"], adopted["needs"], adopted["junctions"]), ("adopted", variants.NEEDS, stored["junctions"]))
        self.assertEqual(self.doc(adopted["adoption"])["needs"], variants.NEEDS)
        with self.assertRaisesRegex(ToolError, "already has a decision"):
            self.act("adopt", variant=made["variant"], words="Keep this join.")

    def test_a_repeated_generate_request_is_refused_before_the_story_search_and_spends_nothing(self):
        plan, _ = self.make_parent(budget={"directions": 2, "sketches": 2, "iterations": 5})
        first = self.act("generate", plan=plan, directions=["experimental"], count=1)   # the direction that moves a moment here
        self.assertEqual(len(first["made"]), 1)
        spent = self.budget("alternatives")
        with patch.object(variants.story, "_draft", wraps=variants.story._draft) as draft:
            again = self.act("generate", plan=plan, directions=["experimental"], count=1)
        self.assertEqual((again["made"], draft.call_count), ([], 0))             # no story search ran for the repeat
        self.assertIn("identical", again["refused"][0]["why"])
        self.assertEqual(self.budget("alternatives"), spent)

    def test_a_combined_version_is_not_ready_while_its_needs_are_unmet(self):
        plan, _ = self.make_parent(budget={"directions": 3, "sketches": 2})
        first = self.act("fork", plan=plan, direction="cinematic")["variant"]
        second = self.act("fork", plan=plan, direction="experimental")["variant"]
        made = self.act("combine", parts=[{"variant": first, "sequences": ["hook"]}, {"variant": second, "sequences": ["ending"]}])
        adopted = self.act("adopt", variant=made["variant"], words="Keep this join.")
        self.assertIs(adopted["ready"], False)
        self.assertEqual(adopted["unmet"], variants.NEEDS)
        stored = self.doc(adopted["adoption"])
        self.assertEqual((stored["ready"], stored["unmet"]), (False, variants.NEEDS))
        plain = self.act("adopt", variant=first, words="Keep it.")
        self.assertNotIn("ready", plain)   # only a combined version names its needs

    def test_a_fresh_cli_process_and_the_mcp_server_read_the_same_facts_and_each_spend_nothing_to_list(self):
        plan, _ = self.make_parent(budget={"directions": 3, "sketches": 4})
        cinematic = self.act("fork", plan=plan, direction="cinematic")["variant"]
        experimental = self.act("fork", plan=plan, direction="experimental")["variant"]
        first = self.act("sketch", variant=cinematic, file=str(self.edit / "r1.mp4"), width=160)["sketch"]
        second = self.act("sketch", variant=experimental, file=str(self.edit / "r2.mp4"), width=160)["sketch"]
        spent = [self.budget(kind) for kind in ("directions", "sketches", "iterations")]
        in_process = self.act("list", plan=plan)
        fresh = self.cli("list", {"plan": plan})
        served = self.mcp("list", {"plan": plan})
        self.assertEqual(fresh, in_process)
        self.assertEqual(served, in_process)
        self.assertEqual([self.budget(kind) for kind in ("directions", "sketches", "iterations")], spent)   # reading spent nothing
        folder = self.edit / "fresh-review"
        folder.mkdir()
        review = self.cli("review", {"sketches": [first, second], "folder": str(folder), "reviewer_context": "none"})
        self.assertEqual(review["blind"], True)
        excerpt = self.cli("excerpt", {"variant": cinematic, "file": str(self.edit / "x.mp4"), "renderer": "R", "template": "T", "seconds": 1})
        self.assertFalse(excerpt["submitted"])
        self.cli("refuse", {"excerpt": excerpt["excerpt"], "words": "Not this cut."})
        revealed = self.mcp("reveal", {"review": review["review"], "choice": "a", "words": "The first one is calmer."})
        self.assertEqual(revealed["answer"]["variant"], revealed["revealed"]["a"])
        adopted = self.cli("adopt", {"variant": cinematic, "words": "Use the cinematic opening.", "sequences": ["hook"]})
        self.assertEqual(adopted["decision"], "adopted")
        rows = {row["variant"]: row for row in self.mcp("list", {"plan": plan})["variants"]}
        self.assertEqual((rows[cinematic]["decision"], rows[cinematic]["excerpts"], rows[experimental]["decision"]), ("adopted", ["refused"], None))
        self.assertEqual((rows[cinematic]["sketch_status"], rows[experimental]["reviews"]), ("sketched", 1))
        again = self.mcp_error("adopt", {"variant": cinematic, "words": "Once more.", "sequences": ["hook"]})
        self.assertIn("already has a decision", again)
        self.assertEqual(self.budget("sketches"), spent[1])

    def row(self, variant, other):
        """The compare row of one variant, compared with another (compare needs two)."""
        return next(row for row in self.act("compare", variants=[variant, other])["rows"] if row["variant"] == variant)

    def cli(self, action, request):
        """A fresh process (python -m cutbridge --call), as a second client would run it."""
        self.calls = getattr(self, "calls", 0) + 1
        request_file = self.root / f"request{self.calls}.json"
        request_file.write_text(json.dumps({"action": action, "workspace": str(self.ws), "request": request}), encoding="utf-8")
        env = {key: value for key, value in os.environ.items() if not key.startswith("CUTBRIDGE_")}
        env["PYTHONPATH"] = str(ROOT)
        done = subprocess.run([sys.executable, "-m", "cutbridge", "--home", str(self.root / "bridge"), "--call", "cutbridge_variants",
                               "--arguments-file", str(request_file)], capture_output=True, text=True, env=env, timeout=120, cwd=str(self.root))
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def mcp_server(self):
        server = MCPServer(self.bridge)
        server.initialized = True
        server.presence = SimpleNamespace(touch=lambda *args, **kwargs: None, data={"model": None, "model_source": None, "client_label": "test",
                                                                                     "client_name": "test"})
        return server

    def mcp_answer(self, action, request):
        return self.mcp_server().handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                         "params": {"name": "cutbridge_variants", "arguments": {"action": action, "workspace": str(self.ws),
                                                                                              "request": request}}})

    def mcp(self, action, request):
        answer = self.mcp_answer(action, request)
        self.assertFalse(answer["result"]["isError"], answer)
        return json.loads(answer["result"]["content"][0]["text"])

    def mcp_error(self, action, request):
        answer = self.mcp_answer(action, request)
        self.assertTrue(answer["result"]["isError"], answer)
        return answer["result"]["content"][0]["text"]


if __name__ == "__main__":
    unittest.main()
