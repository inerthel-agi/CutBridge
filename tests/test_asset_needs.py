"""Creative needs, the local asset inventory, declared rights and decisions (lot P). Synthetic media made with FFmpeg in temporary folders;
no network, no VEGAS, nothing outside the folders a test names."""

import builtins
import hashlib
import io
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from cutbridge import asset_needs, direction
from cutbridge.bridge import Bridge
from cutbridge.schemas import ToolError
from cutbridge.server import MCPServer

ROOT = Path(__file__).resolve().parents[1]
FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
NEEDS_FFMPEG = unittest.skipUnless(FFMPEG, "FFmpeg and ffprobe are not on PATH")
PLAN = {"title": "test plan", "purpose": "build", "timeline": {"rate": "30/1", "length": 300, "width": 320, "height": 180},
        "sources": [], "tracks": [], "items": [], "inputs": {}}


def sine(path, seconds, amplitude):
    """A mono WAV of a 440 Hz tone with a peak of `amplitude` (volumedetect reads 20*log10(amplitude) dB)."""
    subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    f"aevalsrc={amplitude}*sin(2*PI*440*t):d={seconds}:s=44100", "-ac", "1", str(path)], check=True, capture_output=True)


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def sfnt(family, style):
    """A minimal TrueType file whose name table holds a Windows family and style: data for the scanner, never installed."""
    names = [(3, 1, 0x409, 1, family), (3, 1, 0x409, 2, style)]
    storage, records = b"", b""
    for platform, encoding, language, name_id, text in names:
        raw = text.encode("utf-16-be")
        records += struct.pack(">HHHHHH", platform, encoding, language, name_id, len(raw), len(storage))
        storage += raw
    table = struct.pack(">HHH", 0, len(names), 6 + 12 * len(names)) + records + storage
    return struct.pack(">IHHHH", 0x00010000, 1, 0, 0, 0) + struct.pack(">4sIII", b"name", 0, 28, len(table)) + table


def cube(path, size, lines):
    """A .cube file with a LUT_3D_SIZE and the given number of data lines (valid when lines == size ** 3)."""
    values = [f"{r} {g} {b}" for r in (0, 1) for g in (0, 1) for b in (0, 1)][:lines] if size == 2 else [f"0 0 {i}" for i in range(lines)]
    Path(path).write_text(f"TITLE test\nLUT_3D_SIZE {size}\n" + "\n".join(values) + "\n", encoding="utf-8")


class AssetTests(unittest.TestCase):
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
        self.media = self.root / "Media"
        self.library = self.media / "library"
        self.library.mkdir(parents=True)
        self.ws = self.media / "direction"
        self.bridge.call("cutbridge_direction", {"action": "init", "workspace": str(self.ws)})
        self.workspace = direction.Workspace(self.ws, self.bridge.home)
        self.plan = direction.put_server(self.workspace, "edit_plan", PLAN, {"agent": "test"})["id"]

    def call(self, action, request=None, **extra):
        return self.bridge.call("cutbridge_assets", {"action": action, "workspace": str(self.ws), "request": request or {}, **extra})

    def need(self, **changes):
        request = {"plan": self.plan, "kind": "sfx", "purpose": "impact on the punchline", "window": {"start": 0, "end": 60},
                   "context": "monetized_video", "fallback": "no sound: keep the cut silent", **changes}
        return self.call("need", request)

    def declare(self, path, by="user", contexts=("monetized_video",), **extra):
        if by == "user":
            extra.setdefault("words", "Use it for the monetized video.")   # a user's declaration needs their words quoted
        return self.call("declare", {"asset": str(path), "by": by, "allowed_contexts": list(contexts), **extra})

    def rights(self, path, context):
        return self.call("inspect", {"asset": str(path), "context": context})["rights"]["status"]

    def test_a_need_is_bound_to_its_timeline_and_refuses_unbound_or_negative_windows(self):
        made = self.need()
        self.assertEqual(made["window"]["seconds"], 2.0)
        self.assertEqual(made["bound"], {"document": self.plan, "type": "edit_plan"})
        self.assertIsInstance(made["next"], str)          # a suggestion names no folder the user did not allow
        self.assertEqual(self.need(kind="ambience", window={"start": 0, "end": 300})["kind"], "ambience")
        self.assertEqual(self.need(kind="font", purpose="subtitle font for the title card")["kind"], "font")
        refused = [({"window": {"start": 0, "end": 301}}, "past the edit_plan timeline"), ({"window": {"start": 60, "end": 60}}, "must be after"),
                   ({"window": {"start": -1, "end": 10}}, "window.start"), ({"plan": "missing_plan"}, "No edit_plan"),
                   ({"story": "story_1"}, "exactly one"), ({"kind": "explosion"}, "must be one of"), ({"purpose": ""}, "characters")]
        for changes, pattern in refused:
            with self.subTest(changes=changes), self.assertRaisesRegex(ToolError, pattern):
                self.need(**changes)
        with self.assertRaisesRegex(ToolError, "exactly one"):
            self.call("need", {"kind": "sfx", "purpose": "p", "window": {"start": 0, "end": 10}, "context": "monetized_video", "fallback": "f"})
        with self.assertRaisesRegex(ToolError, "fallback is required"):
            self.call("need", {"plan": self.plan, "kind": "sfx", "purpose": "p", "window": {"start": 0, "end": 10}, "context": "monetized_video"})
        self.assertEqual(self.call("list", {"of": "needs"})["total"], 3)

    @NEEDS_FFMPEG
    def test_a_scan_types_content_duplicates_renames_and_malformed_files_by_ground_truth(self):
        sine(self.library / "impact.wav", 1.0, 0.5)                  # 1.0 s, peak -6.02 dB
        shutil.copyfile(self.library / "impact.wav", self.library / "impact copy été.wav")
        sine(self.library / "bed.wav", 3.0, 0.25)                    # 3.0 s, peak -12.04 dB
        subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "color=c=red:s=320x180",
                        "-frames:v", "1", str(self.library / "card.png")], check=True, capture_output=True)
        cube(self.library / "good.cube", 2, 8)
        cube(self.library / "bad.cube", 2, 7)
        (self.library / "Test.ttf").write_bytes(sfnt("Test Family", "Bold"))
        (self.library / "notes.xyz").write_text("x", encoding="utf-8")
        (self.library / "readme.txt").write_text("x", encoding="utf-8")
        scan = self.call("scan", {"roots": [str(self.library)]})
        self.assertTrue(scan["complete"])
        self.assertEqual(scan["counts"]["items"], 7)
        self.assertEqual(scan["unknown_extensions"], {".txt": 1, ".xyz": 1})
        self.assertEqual(scan["counts"]["duplicate_groups"], 1)
        items = {Path(item["path"]).name: item for item in self.items()}
        self.assertAlmostEqual(items["impact.wav"]["duration"], 1.0, delta=0.05)
        self.assertAlmostEqual(items["bed.wav"]["duration"], 3.0, delta=0.05)
        self.assertAlmostEqual(items["impact.wav"]["peak_db"], -6.02, delta=0.2)
        self.assertEqual((items["card.png"]["width"], items["card.png"]["height"]), (320, 180))
        self.assertEqual(items["impact.wav"]["sha256"], sha(self.library / "impact.wav"))
        self.assertEqual(items["impact.wav"]["copies"], 2)
        self.assertEqual(items["impact copy été.wav"]["copies"], 2)
        self.assertEqual(items["good.cube"]["status"], "ok")
        self.assertEqual(items["good.cube"]["lut_size"], 2)
        self.assertEqual(items["bad.cube"]["status"], "malformed")
        self.assertTrue(items["bad.cube"]["reason"])
        self.assertEqual((items["Test.ttf"]["font"]["family"], items["Test.ttf"]["font"]["style"]), ("Test Family", "Bold"))
        self.assertEqual(scan["counts"]["statuses"]["malformed"], 1)
        os.replace(self.library / "impact copy été.wav", self.library / "impact renamed.wav")
        rescan = self.call("scan", {"roots": [str(self.library)]})
        renamed = {Path(item["path"]).name: item for item in self.items()}
        self.assertEqual(renamed["impact renamed.wav"]["renamed_from"], str(self.library / "impact copy été.wav"))
        self.assertNotIn("renamed_from", renamed["impact.wav"])
        self.assertEqual(rescan["counts"]["renamed"], 1)

    def items(self):
        return self.call("list", {"of": "assets"}, limit=200)["rows"]

    def test_fonts_and_luts_are_read_as_data_and_links_are_never_followed(self):
        outside = self.root / "Outside"
        outside.mkdir()
        cube(outside / "secret.cube", 2, 8)
        (self.library / "Test.ttf").write_bytes(sfnt("Test Family", "Bold"))
        cube(self.library / "good.cube", 2, 8)
        (self.library / "broken.ttf").write_bytes(struct.pack(">IHHHH", 0x00010000, 1, 0, 0, 0) + struct.pack(">4sIII", b"name", 0, 99999, 10))
        link = self.library / "linked"
        made = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], capture_output=True)
        link_made = made.returncode == 0 and link.exists()
        opened = []
        real_open, real_scandir, real_io_open = builtins.open, os.scandir, io.open

        def record(target, *args, **kwargs):
            opened.append(str(target))
            return real_open(target, *args, **kwargs)

        def record_scandir(target="."):
            opened.append(str(target))
            return real_scandir(target)

        with patch("builtins.open", record), patch("os.scandir", record_scandir), patch("io.open", record), \
                patch.object(socket.socket, "connect", side_effect=OSError("network is disabled for this test")):
            scan = self.call("scan", {"roots": [str(self.library)]})
        self.assertFalse([name for name in opened if name.lower().startswith(str(outside).lower())], "a folder outside the named root was opened")
        self.assertFalse([name for name in opened if "secret" in name or "linked" in name], "the linked folder was followed")
        names = {Path(item["path"]).name for item in self.items()}
        self.assertNotIn("secret.cube", names)
        self.assertEqual(self.items_by_name()["broken.ttf"]["status"], "malformed")
        self.assertEqual(self.items_by_name()["Test.ttf"]["font"]["style"], "Bold")
        if not link_made:
            self.skipTest(f"no junction could be made (mklink exit {made.returncode}): the link cases were not run")
        self.assertEqual(scan["skipped"].get("link"), 1)
        with self.assertRaisesRegex(ToolError, "is a link"):
            self.call("scan", {"roots": [str(link)]})

    def items_by_name(self):
        return {Path(item["path"]).name: item for item in self.items()}

    def test_a_catalogue_is_untrusted_metadata_joined_by_path_and_stale_entries_do_not_count(self):
        impact = self.library / "impact.wav"
        bed = self.library / "bed.wav"
        impact.write_bytes(b"RIFF" + b"\x00" * 8 + b"WAVE")
        bed.write_bytes(b"other bytes")
        catalogue = self.root / "catalogue.json"
        catalogue.write_text(json.dumps([
            {"path": str(impact), "bytes": impact.stat().st_size, "tags": ["impact", "hit"], "commercial_safe": True, "source": "example"},
            {"path": str(bed), "bytes": 1, "tags": ["ambience"]},
            {"path": str(self.root / "outside.wav"), "bytes": 5, "tags": []}]), encoding="utf-8")
        summary = self.call("scan", {"roots": [str(self.library)], "tags_from": str(catalogue)})["catalogue"]
        self.assertEqual(summary, {"path": str(catalogue), "entries": 3, "matched": 2, "stale": 1})
        items = self.items_by_name()
        self.assertEqual(items["impact.wav"]["claimed"]["tags"], ["impact", "hit"])
        self.assertFalse(items["impact.wav"]["claimed"]["stale"])
        self.assertTrue(items["bed.wav"]["claimed"]["stale"])
        catalogue.write_text(json.dumps({"unexpected": 1}), encoding="utf-8")
        with self.assertRaisesRegex(ToolError, "must be a JSON list"):
            self.call("scan", {"roots": [str(self.library)], "tags_from": str(catalogue)})

    def test_a_user_declaration_needs_quoted_words_and_is_marked_as_the_agents_report(self):
        clip = self.library / "quoted.wav"
        clip.write_bytes(b"synthetic clip for the quoted words")
        self.call("scan", {"roots": [str(self.library)]})   # declare opens only what a scan named
        with self.assertRaisesRegex(ToolError, "words quoted"):
            self.declare(clip, words="  ")
        self.assertEqual(self.declare(clip, words="Use it for the monetized video.")["reported_by"], "agent")
        self.assertNotIn("reported_by", self.declare(clip, by="agent", contexts=("private_preview",)))

    def test_inspect_and_declare_open_only_what_the_last_scan_listed_or_a_named_root(self):
        clip, outside = self.library / "impact.wav", self.media / "outside.wav"
        for path in (clip, outside):
            path.write_bytes(b"RIFF0000WAVEfmt ")
        with self.assertRaisesRegex(ToolError, "run scan"):   # no scan yet: nothing is opened
            self.call("inspect", {"asset": str(clip)})
        self.call("scan", {"roots": [str(self.library)]})
        self.assertEqual(self.call("inspect", {"asset": str(clip)})["state"], "same")
        with self.assertRaisesRegex(ToolError, "latest scan"):
            self.call("inspect", {"asset": str(outside)})
        with self.assertRaisesRegex(ToolError, "latest scan"):
            self.declare(outside)
        need = self.need()["id"]
        with patch.object(asset_needs, "_identity", side_effect=AssertionError("opened a file outside the scan")), \
                self.assertRaisesRegex(ToolError, "latest scan"):
            self.call("decide", {"need": need, "asset": str(outside), "decision": "reject", "by": "agent"})
        late = self.library / "later" / "stab.wav"   # under a named root, added after the scan: readable, not inventoried
        late.parent.mkdir()
        late.write_bytes(b"RIFF0000WAVEfmt ")
        self.assertEqual(self.call("inspect", {"asset": str(late)})["state"], "not_inventoried")
        self.assertEqual(self.declare(late)["asset"]["sha256"], sha(late))

    def test_rights_follow_the_content_the_sidecar_and_the_usage_named(self):
        clip = self.library / "clip.wav"
        clip.write_bytes(b"synthetic clip one")
        self.call("scan", {"roots": [str(self.library)]})   # declare opens only what a scan named
        self.declare(clip, license="CC0", attribution="none", author="example", source="example")
        self.assertEqual(self.rights(clip, "monetized_video"), "allowed")
        self.assertEqual(self.rights(clip, "private_preview"), "unresolved")          # nobody declared this use
        self.assertEqual(self.call("inspect", {"asset": str(clip)})["rights"]["status"], "unresolved")
        side = Path(str(clip) + ".cutbridge.json")
        side.write_text(json.dumps({"sha256": sha(clip), "license": "CC-BY-NC 4.0"}), encoding="utf-8")
        self.assertEqual(self.rights(clip, "monetized_video"), "contradictory")
        side.write_text(json.dumps({"sha256": "0" * 64, "license": "CC0"}), encoding="utf-8")
        other = self.call("inspect", {"asset": str(clip), "context": "monetized_video"})["rights"]
        self.assertEqual((other["status"], other["why"].startswith("the sidecar names other content")), ("contradictory", True))
        side.unlink()
        self.assertEqual(self.rights(clip, "monetized_video"), "allowed")
        bed = self.library / "bed.wav"
        bed.write_bytes(b"other bytes")
        self.declare(bed, by="agent")
        self.assertEqual(self.rights(bed, "monetized_video"), "agent_declared")
        first = self.declare(clip, contexts=("monetized_video", "private_preview"))
        second = self.declare(clip, contexts=("monetized_video",))
        self.assertEqual(second["superseded"], first["id"])
        self.assertEqual(self.rights(clip, "private_preview"), "unresolved")
        self.assertEqual(second["clearance"], "none")
        clip.write_bytes(b"synthetic clip two")
        inspected = self.call("inspect", {"asset": str(clip), "context": "monetized_video"})
        self.assertEqual((inspected["rights"]["status"], inspected["declarations"]), ("unresolved", []))

    def test_the_reply_keeps_the_persons_words_apart_from_the_sidecar_and_names_the_basis(self):
        clip = self.library / "basis.wav"
        clip.write_bytes(b"synthetic clip for the basis")
        self.call("scan", {"roots": [str(self.library)]})   # declare opens only what a scan named
        self.declare(clip, words="Use it for the monetized video.")
        side = Path(str(clip) + ".cutbridge.json")
        side.write_text(json.dumps({"sha256": sha(clip), "license": "CC0"}), encoding="utf-8")
        rights = self.call("inspect", {"asset": str(clip), "context": "monetized_video"})["rights"]
        self.assertEqual(rights["status"], "allowed")
        self.assertTrue(rights["basis"].startswith("the person's declaration"), rights["basis"])
        self.assertEqual(rights["person"][0]["words"], "Use it for the monetized video.")
        self.assertEqual((rights["person"][0]["reported_by"], rights["person"][0]["verified"]), ("agent", False))
        self.assertEqual(rights["file"], {"state": "bound", "verified": False, "license": "CC0"})   # what the file says, kept apart
        private = self.call("inspect", {"asset": str(clip), "context": "private_preview"})["rights"]
        self.assertEqual((private["status"], private["basis"]), ("unresolved", None))
        self.assertIn("no declaration names private_preview", private["why"])
        side.unlink()
        after = self.call("inspect", {"asset": str(clip), "context": "monetized_video"})["rights"]
        self.assertEqual((after["status"], after["file"]), ("allowed", {"state": "absent", "verified": False}))
        bed = self.library / "agent.wav"
        bed.write_bytes(b"clip declared by an agent only")
        self.declare(bed, by="agent")
        agent = self.call("inspect", {"asset": str(bed), "context": "monetized_video"})["rights"]
        self.assertEqual((agent["status"], agent["person"]), ("agent_declared", []))
        self.assertIn("not the person's words", agent["basis"])

    @NEEDS_FFMPEG
    def test_match_ranks_by_fit_tags_and_rights_and_excludes_with_reasons(self):
        sine(self.library / "impact.wav", 1.0, 0.5)
        sine(self.library / "long.wav", 4.0, 0.5)
        sine(self.library / "orphan.wav", 1.0, 0.4)                   # other bytes: a declaration binds to the content hash, not the name
        catalogue = self.root / "catalogue.json"
        catalogue.write_text(json.dumps([{"path": str(self.library / "impact.wav"), "bytes": (self.library / "impact.wav").stat().st_size,
                                          "tags": ["impact", "hit"]}]), encoding="utf-8")
        self.call("scan", {"roots": [str(self.library)], "tags_from": str(catalogue)})
        self.declare(self.library / "impact.wav")
        self.declare(self.library / "long.wav")
        need = self.need(constraints={"duration": {"max": 5}, "tags": ["impact"]})["id"]
        reply = self.call("match", {"need": need})
        rows = {Path(row["path"]).name: row for row in reply["candidates"]}
        self.assertEqual(reply["candidates"][0]["path"], rows["impact.wav"]["path"])
        self.assertTrue(rows["impact.wav"]["eligible"])
        self.assertAlmostEqual(rows["impact.wav"]["score"], 0.625, delta=0.01)   # 0.4*0.5 + 0.25*1 + 0.15*0.5 + 0.1*1
        self.assertFalse(rows["long.wav"]["eligible"])
        self.assertIn("too long for the window (4.00 s > 2.00 s)", rows["long.wav"]["reasons"][0])
        self.assertFalse(rows["orphan.wav"]["eligible"])
        self.assertIn("rights unresolved", rows["orphan.wav"]["reasons"][0])
        self.assertEqual((reply["outcome"], reply["plan"], reply["eligible"]), ("eligible", "unchanged", 1))
        orphan = self.library / "orphan.wav"
        with self.assertRaisesRegex(ToolError, "Only the user"):
            self.call("decide", {"need": need, "asset": str(orphan), "decision": "accept_unverified", "by": "agent"})
        self.call("decide", {"need": need, "asset": str(orphan), "decision": "accept_unverified", "by": "user", "words": "fine here"})
        after = {Path(row["path"]).name: row for row in self.call("match", {"need": need})["candidates"]}
        self.assertTrue(after["orphan.wav"]["eligible"])
        self.assertAlmostEqual(after["orphan.wav"]["score"], 0.275, delta=0.01)
        self.call("decide", {"need": need, "asset": str(self.library / "impact.wav"), "decision": "choose", "by": "user"})
        chosen = {Path(row["path"]).name: row for row in self.call("match", {"need": need})["candidates"]}
        self.assertEqual(chosen["impact.wav"]["history"]["decision"]["decision"], "choose")
        font = self.need(kind="font", purpose="subtitle face", constraints={"tags": ["bold"]})["id"]
        empty = self.call("match", {"need": font})
        self.assertEqual((empty["outcome"], empty["plan"], empty["eligible"]), ("no_eligible_asset", "unchanged", 0))
        self.assertEqual(empty["fallback"], "no sound: keep the cut silent")
        with patch.object(socket.socket, "connect", side_effect=OSError("network is disabled for this test")):
            self.assertEqual(self.call("match", {"need": need})["eligible"], 2)

    @NEEDS_FFMPEG
    def test_a_replaced_file_loses_its_approval_and_its_declaration(self):
        impact = self.library / "impact.wav"
        sine(impact, 1.0, 0.5)
        self.call("scan", {"roots": [str(self.library)]})
        self.declare(impact)
        need = self.need()["id"]
        self.call("decide", {"need": need, "asset": str(impact), "decision": "choose", "by": "user"})
        replacement = self.root / "replacement.wav"
        sine(replacement, 1.0, 0.3)
        os.replace(replacement, impact)
        with self.assertRaisesRegex(ToolError, "changed since the scan"):
            self.call("decide", {"need": need, "asset": str(impact), "decision": "choose", "by": "user"})
        self.assertEqual(self.call("inspect", {"asset": str(impact)})["state"], "changed")
        self.call("scan", {"roots": [str(self.library)]})
        reply = self.call("match", {"need": need})
        row = reply["candidates"][0]
        self.assertFalse(row["eligible"])
        self.assertIn("rights unresolved", row["reasons"][0])
        self.assertIsNone(row["history"]["decision"])
        self.assertEqual(len(reply["stale_decisions"]), 1)

    def test_a_rejected_file_is_excluded_for_that_need_only_and_a_stranger_cannot_accept_it(self):
        cube(self.library / "a.cube", 2, 8)
        cube(self.library / "b.cube", 3, 27)           # other bytes: a decision binds to the content, so identical copies share it
        (self.library / "broken.cube").write_text("LUT_3D_SIZE 2\n0 0 0\n", encoding="utf-8")
        self.call("scan", {"roots": [str(self.library)]})
        self.declare(self.library / "a.cube")
        self.declare(self.library / "b.cube")
        self.declare(self.library / "broken.cube")
        need = self.need(kind="lut", purpose="grade", context="monetized_video")["id"]
        other = self.need(kind="lut", purpose="grade two")["id"]
        self.call("decide", {"need": need, "asset": str(self.library / "a.cube"), "decision": "reject", "by": "agent"})
        rows = {Path(row["path"]).name: row for row in self.call("match", {"need": need})["candidates"]}
        self.assertFalse(rows["a.cube"]["eligible"])
        self.assertIn("rejected for this need", rows["a.cube"]["reasons"][0])
        self.assertTrue(rows["b.cube"]["eligible"])
        self.assertFalse(rows["broken.cube"]["eligible"])
        self.assertIn("file malformed", rows["broken.cube"]["reasons"][0])
        self.assertTrue({Path(row["path"]).name: row for row in self.call("match", {"need": other})["candidates"]}["a.cube"]["eligible"])
        with self.assertRaisesRegex(ToolError, "Not eligible for this need"):
            self.call("decide", {"need": need, "asset": str(self.library / "broken.cube"), "decision": "choose", "by": "user"})

    def test_an_inventory_and_its_decisions_survive_another_process(self):
        cube(self.library / "good.cube", 2, 8)
        self.call("scan", {"roots": [str(self.library)]})
        self.declare(self.library / "good.cube")
        need = self.need(kind="lut", purpose="the look of the cut", constraints={"tags": ["teal"]})["id"]
        self.call("decide", {"need": need, "asset": str(self.library / "good.cube"), "decision": "choose", "by": "user"})
        here = self.call("match", {"need": need})["candidates"][0]
        code = ("import json, sys; from pathlib import Path; from cutbridge.bridge import Bridge; "
                "bridge = Bridge(Path(sys.argv[1])); print(json.dumps(bridge.call('cutbridge_assets', {'action': 'match', 'workspace': sys.argv[2], "
                "'request': {'need': sys.argv[3]}})))")
        env = {**os.environ, "PYTHONPATH": str(ROOT)}
        done = subprocess.run([sys.executable, "-c", code, str(self.root / "bridge"), str(self.ws), need], capture_output=True, text=True, env=env,
                              timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        there = json.loads(done.stdout)["candidates"][0]
        self.assertEqual((there["path"], there["eligible"], there["score"]), (here["path"], True, here["score"]))
        self.assertEqual(there["history"]["decision"]["decision"], "choose")
        self.assertEqual(self.call("inspect", {"asset": str(self.library / "good.cube")})["state"], "same")

    def test_a_large_tree_is_paged_across_documents_and_capped_with_the_cap_reported(self):
        for number in range(85):
            cube(self.library / f"lut_{number:03d}.cube", 2, 8)
        scan = self.call("scan", {"roots": [str(self.library)]})
        self.assertEqual((len(scan["pages"]), scan["counts"]["items"], scan["complete"]), (3, 85, True))
        self.assertEqual(self.call("list", {"of": "assets"}, limit=200)["total"], 85)
        for number in range(716):                  # 801 files in all: the scan keeps 800 and says so
            cube(self.library / f"more_{number:04d}.cube", 2, 8)
        capped = self.call("scan", {"roots": [str(self.library)]})
        self.assertEqual((capped["counts"]["items"], capped["truncated"], capped["complete"], len(capped["pages"])), (800, ["items"], False, 20))
        self.assertEqual(self.call("list", {"of": "assets"}, limit=200)["total"], 800)

    def test_listings_page_with_a_cursor_that_belongs_to_one_query(self):
        for name in ("a", "b", "c"):
            cube(self.library / f"{name}.cube", 2, 8)
        self.call("scan", {"roots": [str(self.library)]})
        first = self.call("list", {"of": "assets"}, limit=2)
        self.assertEqual((first["total"], len(first["rows"]), first["offset"]), (3, 2, 0))
        second = self.call("list", {"of": "assets"}, cursor=first["next_cursor"], limit=2)
        self.assertEqual((len(second["rows"]), second["next_cursor"]), (1, None))
        with self.assertRaisesRegex(ToolError, "belongs to another query"):
            self.call("list", {"of": "needs"}, cursor=first["next_cursor"], limit=2)
        with self.assertRaisesRegex(ToolError, "must be one of"):
            self.call("list", {"of": "everything"})

    @NEEDS_FFMPEG
    def test_a_file_whose_content_changes_under_the_same_size_and_time_is_not_eligible_any_more(self):
        impact, other = self.library / "impact.wav", self.root / "other.wav"
        sine(impact, 1.0, 0.5)
        sine(other, 1.0, 0.3)
        self.call("scan", {"roots": [str(self.library)]})
        self.declare(impact, author="example author", source="example source")
        need = self.need(constraints={"tags": ["impact"]})["id"]
        before = self.call("match", {"need": need})["candidates"][0]
        self.assertTrue(before["eligible"])
        self.assertEqual(before["provenance"]["declared"][0]["author"], "example author")
        stamp = impact.stat()
        impact.write_bytes(other.read_bytes())
        self.assertEqual(impact.stat().st_size, stamp.st_size)
        os.utime(impact, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        after = self.call("match", {"need": need})["candidates"][0]
        self.assertFalse(after["eligible"])
        self.assertIn("content changed since the scan", after["reasons"][0])
        self.assertEqual(self.items_by_name()["impact.wav"]["state"], "stat_matches")   # a stat check; inspect hashes the file
        self.assertEqual(self.call("inspect", {"asset": str(impact)})["state"], "changed")
        impact.unlink()
        self.assertIn("changed since the scan", self.call("match", {"need": need})["candidates"][0]["reasons"][0])

    def test_a_sidecar_that_cannot_be_bound_or_read_leaves_the_rights_unresolved(self):
        clip = self.library / "clip.wav"
        clip.write_bytes(b"synthetic clip one")
        self.call("scan", {"roots": [str(self.library)]})   # declare opens only what a scan named
        self.declare(clip, license="CC0", attribution="none", author="example author")
        side = Path(str(clip) + ".cutbridge.json")
        side.write_text(json.dumps({"license": "CC-BY-NC 4.0"}), encoding="utf-8")
        unbound = self.call("inspect", {"asset": str(clip), "context": "monetized_video"})
        self.assertEqual((unbound["sidecar"], unbound["rights"]["status"]), ("unbound", "unresolved"))
        self.assertIn("cannot be bound", unbound["rights"]["why"])
        self.assertEqual(unbound["declarations"][0]["author"], "example author")
        side.write_text("not json", encoding="utf-8")
        self.assertEqual(self.rights(clip, "monetized_video"), "unresolved")
        side.write_text(json.dumps({"sha256": sha(clip), "license": "CC0"}), encoding="utf-8")
        self.assertEqual(self.rights(clip, "monetized_video"), "allowed")
        with patch.object(asset_needs.media, "is_link", return_value=True):
            linked = self.call("inspect", {"asset": str(clip), "context": "monetized_video"})
        self.assertEqual((linked["sidecar"], linked["rights"]["status"]), ("link_refused", "unresolved"))
        side.unlink()

    def test_a_file_dated_before_1970_is_inventoried_and_declared(self):
        old = self.library / "old.cube"
        cube(old, 2, 8)
        os.utime(old, ns=(-10**18, -10**18))
        scan = self.call("scan", {"roots": [str(self.library)]})
        self.assertEqual((scan["complete"], scan["counts"]["items"]), (True, 1))
        self.assertEqual(self.call("inspect", {"asset": str(old)})["state"], "same")
        self.assertEqual(self.declare(old)["by"], "user")

    @NEEDS_FFMPEG
    def test_audio_and_video_in_m4a_aac_and_avi_containers_are_recognised_by_their_headers(self):
        def ffmpeg(*args):
            subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", *args], check=True, capture_output=True)
        ffmpeg("-f", "lavfi", "-i", "sine=frequency=440:duration=1", "-c:a", "aac", str(self.library / "tone.m4a"))
        ffmpeg("-f", "lavfi", "-i", "sine=frequency=440:duration=1", "-c:a", "aac", "-f", "adts", str(self.library / "tone.aac"))
        ffmpeg("-f", "lavfi", "-i", "color=c=blue:s=160x90:d=1", "-c:v", "mpeg4", str(self.library / "clip.avi"))
        self.call("scan", {"roots": [str(self.library)]})
        items = self.items_by_name()
        self.assertEqual((items["tone.m4a"]["type"], items["tone.m4a"]["status"]), ("audio", "ok"))
        self.assertNotIn("extension_mismatch", items["tone.m4a"])
        self.assertEqual((items["tone.aac"]["type"], items["tone.aac"]["status"]), ("audio", "ok"))
        self.assertAlmostEqual(items["tone.aac"]["duration"], 1.0, delta=0.1)
        self.assertEqual((items["clip.avi"]["type"], items["clip.avi"]["status"]), ("video", "ok"))
        self.assertEqual((items["clip.avi"]["width"], items["clip.avi"]["height"]), (160, 90))

    def test_malformed_luts_and_fonts_are_reported_and_never_stop_the_scan(self):
        cube(self.library / "good.cube", 2, 8)
        (self.library / "garbage.cube").write_bytes(b"\xff\xfe\x00" * 700)
        (self.library / "huge.cube").write_bytes(b"TITLE x\nLUT_3D_SIZE 2\n" + b"0 0 0\n" * (5 * 2**20 // 6))
        names = struct.pack(">IHHHH", 0x00010000, 1, 0, 0, 0) + struct.pack(">4sIII", b"name", 0, 28, 20) + struct.pack(">HHH", 0, 65535, 0).ljust(20, b"\0")
        (self.library / "names.ttf").write_bytes(names)
        self.call("scan", {"roots": [str(self.library)]})
        items = self.items_by_name()
        self.assertEqual([items[name]["status"] for name in ("good.cube", "garbage.cube", "huge.cube", "names.ttf")],
                         ["ok", "malformed", "malformed", "malformed"])
        self.assertTrue(all(items[name]["reason"] for name in ("garbage.cube", "huge.cube", "names.ttf")))

    @NEEDS_FFMPEG
    def test_a_full_scale_peak_is_a_clipping_risk_and_dimensions_and_kind_decide_with_a_reason(self):
        sine(self.library / "hot.wav", 1.0, 1.0)                  # peak 0 dB: a clipping risk, not an event
        sine(self.library / "calm.wav", 1.0, 0.5)
        for name, size in (("card.png", "320x180"), ("small.png", "64x64")):
            subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"color=c=red:s={size}",
                            "-frames:v", "1", str(self.library / name)], check=True, capture_output=True)
        self.call("scan", {"roots": [str(self.library)]})
        for name in ("hot.wav", "calm.wav", "card.png", "small.png"):
            self.declare(self.library / name)
        sfx = {Path(row["path"]).name: row for row in self.call("match", {"need": self.need(constraints={"tags": []})["id"]})["candidates"]}
        self.assertAlmostEqual(sfx["calm.wav"]["score"] - sfx["hot.wav"]["score"], 0.1, delta=0.01)
        self.assertIn("peak at full scale: clipping risk", sfx["hot.wav"]["notes"])
        self.assertNotIn("peak at full scale: clipping risk", sfx["calm.wav"]["notes"])
        gfx = self.need(kind="gfx", purpose="title card", constraints={"dimensions": {"width": 320, "height": 180}})["id"]
        rows = {Path(row["path"]).name: row for row in self.call("match", {"need": gfx})["candidates"]}
        self.assertEqual((rows["card.png"]["eligible"], rows["card.png"]["terms"]["dimensions"]), (True, 1.0))
        self.assertIn("dimensions 64x64 differ from 320x180", rows["small.png"]["reasons"][0])
        self.assertIn("does not serve a gfx need", rows["calm.wav"]["reasons"][0])

    @NEEDS_FFMPEG
    def test_a_quarter_turn_swaps_the_display_size_the_match_compares(self):
        plain = self.library / "plain.mp4"
        subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "color=c=green:s=320x180:d=1",
                        "-c:v", "mpeg4", str(plain)], check=True, capture_output=True)
        subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-display_rotation:v:0", "90", "-i", str(plain),
                        "-c", "copy", str(self.library / "phone.mp4")], check=True, capture_output=True)
        plain.unlink()
        self.call("scan", {"roots": [str(self.library)]})
        self.declare(self.library / "phone.mp4")
        self.assertEqual((self.items_by_name()["phone.mp4"]["width"], self.items_by_name()["phone.mp4"]["height"]), (180, 320))
        upright = self.need(kind="gfx", purpose="vertical card", constraints={"dimensions": {"width": 180, "height": 320}})["id"]
        row = {Path(r["path"]).name: r for r in self.call("match", {"need": upright})["candidates"]}["phone.mp4"]
        self.assertEqual((row["eligible"], row["terms"]["dimensions"]), (True, 1.0))

    def test_a_match_opens_only_the_scanned_folder_the_workspace_and_the_memory_folder(self):
        cube(self.library / "good.cube", 2, 8)
        self.call("scan", {"roots": [str(self.library)]})
        self.declare(self.library / "good.cube")
        need = self.need(kind="lut", purpose="the look", constraints={"tags": ["teal"]})["id"]
        opened = []
        real_open = builtins.open

        def record(target, *args, **kwargs):
            opened.append(os.path.normcase(os.path.abspath(str(target))))
            return real_open(target, *args, **kwargs)

        with patch("builtins.open", record), patch("io.open", record):
            self.assertEqual(self.call("match", {"need": need})["eligible"], 1)
        allowed = [os.path.normcase(os.path.abspath(str(folder))) for folder in (self.library, self.ws, self.root / "memory")]
        outside = [name for name in opened if not any(name.startswith(folder) for folder in allowed)]
        self.assertTrue(opened, "the recorder saw no reads: the check proves nothing")
        self.assertEqual(outside, [], "match opened a file outside the named folder, the workspace and the memory folder")

    def test_an_empty_folder_is_a_complete_empty_inventory_and_the_fallback_stands(self):
        scan = self.call("scan", {"roots": [str(self.library)]})
        self.assertEqual((scan["complete"], scan["counts"]["items"], scan["pages"]), (True, 0, []))
        reply = self.call("match", {"need": self.need()["id"]})
        self.assertEqual((reply["outcome"], reply["eligible"], reply["plan"], reply["candidates"]), ("no_eligible_asset", 0, "unchanged", []))

    @NEEDS_FFMPEG
    def test_the_cli_and_mcp_recover_the_same_decision_with_the_network_refused(self):
        sine(self.library / "impact.wav", 1.0, 0.5)
        self.call("scan", {"roots": [str(self.library)]})
        self.declare(self.library / "impact.wav")
        need = self.need()["id"]
        self.call("decide", {"need": need, "asset": str(self.library / "impact.wav"), "decision": "choose", "by": "user"})
        expected = self.call("match", {"need": need})["candidates"][0]
        arguments = {"action": "match", "workspace": str(self.ws), "request": {"need": need}}
        request_file = self.root / "request.json"
        request_file.write_text(json.dumps(arguments), encoding="utf-8")
        refuse = ("import runpy, socket, sys\n"
                  "def refused(*args, **kwargs):\n    raise OSError('network is disabled for this test')\n"
                  "socket.socket.connect = refused\nsocket.create_connection = refused\n"
                  "sys.argv = ['cutbridge', *sys.argv[1:]]\nrunpy.run_module('cutbridge', run_name='__main__')\n")
        env = {**os.environ, "PYTHONPATH": str(ROOT), "CUTBRIDGE_MEMORY": str(self.root / "memory")}
        done = subprocess.run([sys.executable, "-c", refuse, "--home", str(self.root / "bridge"), "--call", "cutbridge_assets",
                               "--arguments-file", str(request_file)], capture_output=True, text=True, env=env, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        cli_row = json.loads(done.stdout)["candidates"][0]
        self.assertEqual((cli_row["path"], cli_row["eligible"], cli_row["score"]), (expected["path"], True, expected["score"]))
        server = MCPServer(self.bridge)
        server.initialized = True
        server.presence = SimpleNamespace(touch=lambda *args, **kwargs: None, data={"model": None, "model_source": None, "client_label": "test",
                                                                                     "client_name": "test"})
        with patch.object(socket.socket, "connect", side_effect=OSError("network is disabled for this test")):
            answer = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "cutbridge_assets", "arguments": arguments}})
        self.assertFalse(answer["result"]["isError"], answer)
        mcp_row = json.loads(answer["result"]["content"][0]["text"])["candidates"][0]
        self.assertEqual((mcp_row["path"], mcp_row["eligible"], mcp_row["score"]), (expected["path"], True, expected["score"]))


if __name__ == "__main__":
    unittest.main()
