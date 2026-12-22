import contextlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from cutbridge import storage
from cutbridge.bridge import Bridge
from cutbridge.schemas import ToolError

ROOT = Path(__file__).resolve().parents[1]
HEX = "0123456789abcdef" * 2


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        self.base = Path(self.temp.name)
        self.cache, self.out, self.home = self.base / "cache", self.base / "exports", self.base / "bridge"
        self.out.mkdir()
        os.environ["CUTBRIDGE_CACHE_DIR"] = str(self.cache)
        for key in ("CUTBRIDGE_OUTPUT_ROOT", "CUTBRIDGE_CACHE_DAYS", "CUTBRIDGE_HOME"):
            os.environ.pop(key, None)

    def write(self, path, size=10, days=0.0):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)
        at = time.time() - days * 86400
        os.utime(path, (at, at))
        return path

    def test_the_report_changes_nothing_and_needs_no_mailbox_or_cache(self):
        report = storage.storage(Bridge(self.home, create=False))
        self.assertEqual((report["cache"]["files"], report["cache"]["bytes"], report["cache"]["max_unused_days"]), (0, 0, 30))
        self.assertFalse(self.home.exists() or self.cache.exists())
        old = self.write(self.cache / ("a" * 24 + ".png"), 100, days=90)
        previous = self.write(self.base / "media-cache" / "snapshot-0123456789ab-00.png", 50, days=90)
        leftover = self.write(self.out / f".a.{HEX}.cutbridge-master.mp4", 30, days=2)
        report = storage.storage(Bridge(self.home, create=False), [str(self.out)])
        self.assertEqual((report["cache"]["bytes"], report["previous_cache"]["bytes"]), (100, 50))
        self.assertEqual([(item["path"], item["bytes"], item["removable"]) for item in report["leftovers"]], [(str(leftover), 30, True)])
        self.assertNotIn("removed", report)
        self.assertTrue(old.exists() and previous.exists() and leftover.exists())

    def test_clean_deletes_old_staging_files_and_expired_cache_files_only(self):
        expired, used = self.write(self.cache / ("a" * 24 + ".png"), 100, days=90), self.write(self.cache / ("b" * 24 + ".png"), 7)
        previous = self.write(self.base / "media-cache" / "snapshot-0123456789ab-00.png", days=90)
        gone = [self.write(self.out / name, days=2) for name in (
            f".a.{HEX}.cutbridge-master.mp4", f".a.b.{HEX}.cutbridge-interpolation.mp4", f".s.fx-0123456789ab.{HEX}.cutbridge-fx.mp4",
            f".{HEX}.cutbridge-fx.hook", f".1.{HEX}.cutbridge-fx.cube", f".sheet.{HEX}.cutbridge-sheet.jpg", ".song.mp3.cutbridge-partial", ".cutbridge-ab12cd34.tmp")]
        work = self.out / f".a.{HEX}.cutbridge-interpolation"
        self.write(work / "b000" / "in" / "00000001.png", days=2)
        self.write(work / "chunk000.mp4", days=2)
        running, stranger = self.out / f".b.{HEX}.cutbridge-interpolation", self.out / f".c.{HEX}.cutbridge-interpolation"
        self.write(running / "b000" / "out" / "00000001.png")   # just written: a job may be running
        self.write(stranger / "my-notes.txt", days=2)           # not what an interpolation writes
        for folder in (work, running, stranger):
            os.utime(folder, (1000, 1000))
        kept = [self.write(self.out / name, days=90) for name in (
            "edit.veg", "edit.mp4", "s.fx-0123456789ab.mp4", "s.fx-0123456789ab.json", f"edit.cutbridge-{HEX}.partial.mp4", "song.mp3.cutbridge.json",
            ".hidden.mp4")] + [self.write(self.out / f".fresh.{HEX}.cutbridge-master.mp4"),
                               self.write(self.out / "nested" / f".a.{HEX}.cutbridge-master.mp4", days=2)]
        report = storage.storage(Bridge(self.home, create=False), [str(self.out)], clean=True)
        self.assertEqual([path.name for path in [*gone, work, expired] if path.exists()], [])
        self.assertEqual([path.name for path in [*kept, running, stranger, used, previous] if not path.exists()], [])
        self.assertEqual({key: report["removed"][key] for key in ("cache_files", "cache_bytes")}, {"cache_files": 1, "cache_bytes": 100})
        self.assertEqual(len(report["removed"]["leftovers"]), len(gone) + 1)
        self.assertEqual({Path(item["path"]).name: item["removable"] for item in report["leftovers"]},
                         {f"edit.cutbridge-{HEX}.partial.mp4": False, f".fresh.{HEX}.cutbridge-master.mp4": False, running.name: False, stranger.name: False})

    def test_archive_root_lists_only_partial_copies_without_expanding_cleanup(self):
        workspace = self.out / HEX[:16]
        report = workspace / "reports" / f".{HEX}.cutbridge-partial"
        image = self.write(report / "images" / "frame.png", 30, days=2)
        sketch = self.write(workspace / "sketches" / f".{HEX}.cutbridge-partial", 40, days=2)
        other = self.write(workspace / "sketches" / f".{HEX}.cutbridge-master.mp4", days=2)
        self.write(workspace / "unrelated" / sketch.name, days=2)
        self.write(workspace / "reports" / "0001" / sketch.name, days=2)
        os.utime(report, (1000, 1000))
        for folders in ([self.out], [self.out, sketch.parent, report.parent]):
            result = storage.storage(Bridge(self.home, create=False), list(map(str, folders)), clean=len(folders) == 1)
            self.assertEqual(len(result["leftovers"]), 2 if len(folders) == 1 else 3)
            partials = {Path(item["path"]): (item["bytes"], item["removable"]) for item in result["leftovers"] if item["path"].endswith(".cutbridge-partial")}
            self.assertEqual(partials, {report: (30, False), sketch: (40, False)})
        self.assertTrue(image.exists() and sketch.exists() and other.exists())

    def test_an_interrupted_download_in_a_project_folder_is_still_cleaned(self):
        download = self.write(self.out / "short_x" / "sketches" / ".clip.mp4.cutbridge-partial", days=2)
        self.assertEqual(storage.storage(Bridge(self.home, create=False), [str(self.out)])["leftovers"], [])   # not an archive
        storage.storage(Bridge(self.home, create=False), [str(download.parent)], clean=True)
        self.assertFalse(download.exists())

    def test_a_linked_folder_is_refused_and_a_linked_leftover_is_left_alone(self):
        outside = self.write(self.base / "outside" / "b000" / "keep.png", days=9).parent.parent
        os.utime(outside, (1000, 1000))
        links = (self.base / "exports-link", self.out / f".a.{HEX}.cutbridge-interpolation")
        for link in links:
            try:
                if os.name == "nt":
                    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], check=True, capture_output=True)
                else:
                    os.symlink(outside, link)
            except (OSError, subprocess.CalledProcessError):
                self.skipTest("cannot create a link or junction here")
        with self.assertRaisesRegex(ToolError, "link or junction"):
            storage.storage(Bridge(self.home, create=False), [str(links[0])], clean=True)
        self.assertEqual(storage.storage(Bridge(self.home, create=False), [str(self.out)], clean=True)["leftovers"], [])
        self.assertTrue((outside / "b000" / "keep.png").is_file())

    def test_a_locked_leftover_is_reported_and_stops_nothing(self):
        first, second = (self.write(self.out / f".{name}.{HEX}.cutbridge-master.mp4", days=2) for name in "ab")
        real = Path.unlink

        def unlink(path, *arguments, **options):
            if path == first:
                raise PermissionError(13, "in use")
            real(path, *arguments, **options)

        with patch.object(Path, "unlink", unlink):
            report = storage.storage(Bridge(self.home, create=False), [str(self.out)], clean=True)
        self.assertEqual([(item["path"], item["error"]) for item in report["leftovers"]], [(str(first), "PermissionError")])
        self.assertFalse(second.exists())

    def test_command_line(self):
        def run(*arguments):
            return subprocess.run([sys.executable, "-m", "cutbridge", "--home", str(self.home), *arguments], capture_output=True, timeout=60,
                                  cwd=self.temp.name, env={**os.environ, "PYTHONPATH": str(ROOT)})
        done = run("--storage", "--folder", str(self.out))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout)["cache"]["path"], str(self.cache))
        self.assertFalse(self.home.exists(), "no mailbox is created")
        for arguments in (["--clean"], ["--status", "--folder", str(self.out)]):
            refused = run(*arguments)
            self.assertEqual((refused.returncode, b"need --storage" in refused.stderr), (2, True))
        self.assertEqual(run("--storage", "--folder", str(self.base / "missing")).returncode, 1)

    def test_reports_folder_is_measured_and_never_deleted(self):
        project = self.base / "edit"
        html = self.write(project / "direction" / "reports" / "0001" / "report.html", 120, days=90)
        clip = self.write(project / "direction" / "reports" / "0001" / "01.mp4", 400, days=90)
        report = storage.storage(Bridge(self.home, create=False), [str(project)], clean=True)
        self.assertEqual(report["reports"], [{"path": str(project / "direction" / "reports"), "files": 2, "bytes": 520}])
        self.assertTrue(html.exists() and clip.exists())

    def test_a_junction_inside_a_leftover_is_not_followed(self):   # F7: the cleanup removes the folder, never what a junction points to
        outside = self.write(self.base / "outside" / "keep.png", 50, days=9).parent
        work = self.out / f".a.{HEX}.cutbridge-interpolation"
        work.mkdir()
        try:
            subprocess.run(["cmd", "/c", "mklink", "/J", str(work / "b000"), str(outside)], check=True, capture_output=True)
        except (OSError, subprocess.CalledProcessError):
            self.skipTest("cannot create a junction here")
        os.utime(work, (1000, 1000))
        storage.storage(Bridge(self.home, create=False), [str(self.out)], clean=True)
        self.assertTrue((outside / "keep.png").is_file())
        self.assertFalse(work.exists())


class WorkspaceAuditTests(unittest.TestCase):
    """Workspaces, side files, media outside the project, reports and the archive. A temp project, its own cache and mailbox."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        self.base = Path(self.temp.name)
        self.cache, self.home = self.base / "cache", self.base / "bridge"
        os.environ["CUTBRIDGE_CACHE_DIR"] = str(self.cache)
        for key in ("CUTBRIDGE_OUTPUT_ROOT", "CUTBRIDGE_HOME", "CUTBRIDGE_CACHE_DAYS"):
            os.environ.pop(key, None)
        self.project = self.base / "Montage d'été"   # an accent and an apostrophe in the project folder
        self.project.mkdir()
        self.dest = self.base / "archive"
        self.bridge = Bridge(self.home)
        self.workspace = self.make_workspace("art-notes")   # not called "direction": found through its journal
        self.processes = b"INFO: No tasks are running which match the specified criteria.\r\n"   # the person running the tests may have VEGAS open
        run = subprocess.run

        def listed(command, *arguments, **options):
            if Path(command[0]).name == "tasklist.exe":
                if isinstance(self.processes, Exception):
                    raise self.processes
                return subprocess.CompletedProcess(command, 0, self.processes, b"")
            return run(command, *arguments, **options)
        patcher = patch("cutbridge.storage.subprocess.run", side_effect=listed)
        patcher.start()
        self.addCleanup(patcher.stop)

    def make_workspace(self, name):
        folder = self.project / name
        folder.mkdir()
        self.bridge.call("cutbridge_direction", {"action": "init", "workspace": str(folder)})
        return folder

    def call(self, action, **arguments):
        return self.bridge.call("cutbridge_direction", {"action": action, "workspace": str(self.workspace), **arguments})

    def put(self, doc_type, **fields):
        return self.call("put", document={"cutbridge_doc": {"type": doc_type, "version": 1}, **fields})

    def write(self, path, size=10, days=0.0):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)
        at = time.time() - days * 86400
        os.utime(path, (at, at))
        return path

    def identity(self, path):
        metadata = path.stat()
        return {"path": str(path), "bytes": metadata.st_size, "modified_ns": str(metadata.st_mtime_ns)}

    def discarded_sketch(self, name, days=90):
        clip = self.write(self.project / "sketches" / name, 300, days=days)
        proposal = self.put("proposal", scope="direction", kind="alternative", starting_point=name, status="sketched")
        sketch = self.put("sketch", proposal=proposal["id"], output=self.identity(clip), kind="vegas_render")["id"]
        self.put("proposal", scope="direction", kind="alternative", starting_point="Same.", status="discarded", reason="Not kept.",
                 supersedes=proposal["id"])
        return sketch, clip

    def report(self, number, days):
        return self.write(self.workspace / "reports" / f"{number:04d}" / "report.html", 120, days=days).parent

    def audit(self, folders=None, clean=False, **options):
        return storage.storage(Bridge(self.home, create=False), [str(self.project)] if folders is None else folders, clean, **options)

    def test_a_workspace_is_found_by_its_journal_whatever_its_name_and_verified(self):
        self.report(1, days=90)
        report = self.audit()
        [found] = report["workspaces"]
        self.assertEqual((found["path"], found["verify_ok"]), (str(self.workspace), True))
        self.assertEqual([item["name"] for item in found["reports"]], ["0001"])

    def test_a_workspace_that_cannot_be_opened_is_listed_and_the_audit_goes_on(self):
        broken = self.project / "broken"
        broken.mkdir()
        self.write(broken / "journal" / "000001.json", 5)   # not a workspace's first entry
        report = self.audit()
        by_path = {found["path"]: found for found in report["workspaces"]}
        self.assertTrue(by_path[str(broken)]["error"] and by_path[str(self.workspace)]["verify_ok"])   # listed with its error; the audit goes on

    def test_an_unreadable_folder_is_listed_not_counted_as_empty(self):   # F1
        self.write(self.project / "reports" / "0001" / "big.mp4", 5000, days=90)
        real = os.scandir

        def denied(path="."):
            if str(path).endswith("0001"):
                raise PermissionError(13, "denied")
            return real(path)
        with patch("os.scandir", denied):
            report = self.audit()
        self.assertEqual([(item["path"].endswith("0001"), item["reason"]) for item in report["unreadable"]["listed"]], [(True, "PermissionError")])

    def test_a_file_vanishing_during_the_scan_is_skipped_not_fatal(self):   # F2
        out = self.project / "exports"
        out.mkdir()
        self.write(out / f".a.{HEX}.cutbridge-master.mp4", 30, days=2)
        real = os.scandir

        class Vanished:
            def __init__(self, entry):
                self.name, self.path, self._entry = entry.name, entry.path, entry

            def stat(self, follow_symlinks=True):
                raise FileNotFoundError(2, "gone")

            def is_dir(self, follow_symlinks=True):
                return self._entry.is_dir(follow_symlinks=follow_symlinks)

        class Listing:
            def __init__(self, items):
                self.items = items

            def __enter__(self):
                return iter(self.items)

            def __exit__(self, *arguments):
                return False

        def scandir(path="."):
            if str(path) == str(out):
                with real(path) as found:
                    return Listing([Vanished(entry) for entry in found])
            return real(path)
        with patch("os.scandir", scandir):
            report = self.audit(folders=[str(out)])
        self.assertEqual(report["leftovers"], [])

    def test_a_partial_clean_reports_the_bytes_still_on_disk(self):   # F3
        work = self.project / f".a.b.{HEX}.cutbridge-interpolation"
        kept = self.write(work / "b000" / "out" / "00000002.png", 300, days=2)
        self.write(work / "b000" / "in" / "00000001.png", 400, days=2)
        for path in (work / "b000" / "out", work / "b000" / "in", work / "b000", work):
            os.utime(path, (1000, 1000))
        real = os.unlink

        def unlink(path, *arguments, **options):
            if str(path).endswith("00000002.png"):
                raise PermissionError(13, "in use")
            return real(path, *arguments, **options)
        with patch("os.unlink", unlink):
            report = self.audit(folders=[str(self.project)], clean=True)
        [item] = report["leftovers"]
        self.assertEqual((item["error"], item["bytes"], kept.stat().st_size), ("PermissionError", 300, 300))

    def test_a_hard_link_from_the_cache_is_counted_once_and_frees_nothing(self):   # F4
        image = self.write(self.cache / ("c" * 24 + ".png"), 1000)
        os.link(image, self.report(1, days=90) / "01.png")
        self.report(2, days=1)
        report = self.audit()
        entry = report["workspaces"][0]["reports"][0]
        self.assertEqual((report["cache"]["bytes"], entry["bytes"], entry["shared_bytes"], entry["freed_bytes"]), (1000, 120, 1000, 120))

    def test_side_files_are_listed_by_name_and_media_outside_by_path(self):
        self.write(self.project / "Sequence 1.sfk", 5)
        self.write(self.project / "clip.mp4.sfvp0", 6)
        self.write(self.project / "Montage.veg.bak", 7)
        outside = self.write(self.base / "outside" / "music.wav", 9)
        receipt = self.project / "sketches" / "clip.fx-0123456789ab.json"
        receipt.parent.mkdir(parents=True, exist_ok=True)
        receipt.write_text(json.dumps({"source": {"path": str(outside)}}), "utf-8")
        network = self.project / "sketches" / "clip.fx-0123456789ac.json"
        network.write_text(json.dumps({"source": {"path": "\\\\nas-not-real\\share\\a.mp4"}}), "utf-8")
        report = self.audit()
        self.assertEqual((report["vegas_side_files"]["total"], "name only" in report["vegas_side_files"]["match"]), (3, True))
        listed = {item["path"]: item for item in report["media_outside_project"]["listed"]}
        self.assertEqual((report["media_outside_project"]["total"], listed[str(outside)]["bytes"]), (2, 9))
        self.assertIsNone(listed["\\\\nas-not-real\\share\\a.mp4"]["exists"])   # never opened
        self.assertIn("not read", report["not_read"][0])

    def test_dry_run_plans_the_move_and_changes_nothing(self):
        old = self.report(1, days=90)
        self.report(2, days=60)   # the newest is always kept, however old
        plan = self.audit(archive=str(self.dest))["archive"]
        self.assertEqual((plan["dry_run"], [(item["status"], item["copy_bytes"], item["freed_bytes"]) for item in plan["items"]]),
                         (True, [("would_archive", 0, 0), ("refused: the newest report of this workspace is always kept", 0, 0)]))
        self.assertTrue(old.is_dir() and not self.dest.exists())

    def test_apply_moves_an_old_report_with_a_manifest_and_verify_stays_ok(self):
        old = self.report(1, days=90)
        self.report(2, days=60)
        report = self.audit(archive=str(self.dest), apply=True)
        moved = self.dest / report["workspaces"][0]["id"] / "reports" / "0001"
        self.assertTrue(moved.is_dir() and not old.exists())
        manifest = json.loads(Path(report["archive"]["manifest"]).read_text("utf-8"))
        self.assertEqual([item["status"] for item in manifest["items"] if item["kind"] == "report"][:1], ["archived"])
        self.assertTrue(self.call("verify")["ok"])

    def test_a_cross_volume_archive_copies_verifies_and_then_removes_the_source(self):
        old = self.report(1, days=90)
        self.report(2, days=60)
        with patch("cutbridge.storage._same_volume", return_value=False):
            report = self.audit(archive=str(self.dest), apply=True)
        item = next(entry for entry in report["archive"]["items"] if entry["kind"] == "report" and entry["status"] == "archived")
        self.assertEqual((item["copy_bytes"], item["freed_bytes"], old.exists()), (item["bytes"], item["bytes"], False))
        self.assertEqual(list(self.dest.rglob("*.cutbridge-partial")), [])

    def test_archive_preserves_an_existing_partial_and_empty_directories(self):
        old = self.report(1, days=90)
        (old / "empty").mkdir()
        self.report(2, days=60)
        target = Path(self.audit(archive=str(self.dest))["archive"]["items"][0]["destination"])
        prior = self.write(target.with_name(target.name + ".cutbridge-partial") / "prior.txt")
        with patch("cutbridge.storage._same_volume", return_value=False):
            report = self.audit(archive=str(self.dest), apply=True)
        self.assertEqual(report["archive"]["items"][0]["status"], "archived")
        self.assertTrue((target / "empty").is_dir())
        self.assertEqual(prior.read_bytes(), b"x" * 10)

    def test_archive_aborts_on_a_transient_directory_read_error(self):
        old = self.report(1, days=90)
        image = self.write(old / "images" / "frame.png", days=90)
        self.report(2, days=60)
        scan = os.scandir

        def denied(path):
            partials = [] if isinstance(path, int) or Path(path) != image.parent else list(self.dest.rglob("*.cutbridge-partial"))
            if partials:
                self.assertTrue(storage.LEFTOVER.fullmatch(partials[0].name), partials)   # --storage can list it after a crash
                raise PermissionError("transient read failure")
            return scan(path)

        with patch("cutbridge.storage._same_volume", return_value=False), patch("os.scandir", denied):
            report = self.audit(archive=str(self.dest), apply=True)
        self.assertTrue(report["archive"]["items"][0]["status"].startswith("failed:"))
        self.assertEqual(image.read_bytes(), b"x" * 10)
        self.assertFalse(list(self.dest.rglob("*.cutbridge-partial")))

    def test_archive_rechecks_the_tree_before_removing_the_source(self):
        old = self.report(1, days=90)
        self.report(2, days=60)
        copy = storage._copy_file

        def changed(source, target):
            copy(source, target)
            self.write(old / "late.txt")

        with patch("cutbridge.storage._same_volume", return_value=False), patch("cutbridge.storage._copy_file", changed):
            report = self.audit(archive=str(self.dest), apply=True)
        self.assertTrue(report["archive"]["items"][0]["status"].startswith("failed:"))
        self.assertTrue((old / "late.txt").is_file() and (old / "report.html").is_file())

    def test_a_copy_to_another_volume_keeps_the_modified_time_a_sketch_is_known_by(self):
        _, clip = self.discarded_sketch("take.mp4")
        recorded = clip.stat().st_mtime_ns
        with patch("cutbridge.storage._same_volume", return_value=False):
            report = self.audit(archive=str(self.dest), sketches=True, apply=True)
        self.assertEqual((self.dest / report["workspaces"][0]["id"] / "sketches" / "take.mp4").stat().st_mtime_ns, recorded)

    def test_a_move_that_fails_half_way_is_put_back_or_says_what_could_not_be(self):
        _, clip = self.discarded_sketch("take.mp4")
        companion, rename = self.write(clip.with_name(clip.name + ".cutbridge.json"), 4, days=90), os.rename
        moved = self.dest / self.audit()["workspaces"][0]["id"] / "sketches" / "take.mp4"
        for refused, status in (((companion,), "failed: PermissionError; nothing was moved"),
                                ((companion, moved), f"failed: PermissionError; move back by hand: {moved}")):
            def held(source, target):
                if Path(source) in refused:
                    raise PermissionError(13, "in use")
                rename(source, target)

            with self.subTest(status=status), patch("cutbridge.storage.os.rename", side_effect=held):
                report = self.audit(archive=str(self.dest), sketches=True, apply=True)
                [item] = [entry for entry in report["archive"]["items"] if entry["kind"] == "sketch"]
                self.assertEqual((item["status"], clip.exists(), companion.exists()), (status, moved not in refused, True))

    def test_reports_of_a_workspace_keep_their_size_where_both_lists_show_them(self):
        self.workspace = self.make_workspace("direction")
        self.report(1, days=1)
        report = self.audit()
        [found] = [item for item in report["workspaces"] if item["path"] == str(self.workspace)]
        self.assertEqual((report["reports"][0]["bytes"], found["reports"][0]["bytes"], found["reports"][0]["freed_bytes"]), (120, 120, 120))

    def test_a_failed_copy_leaves_the_source_and_no_partial_folder(self):
        old = self.report(1, days=90)
        self.report(2, days=60)
        with patch("cutbridge.storage._same_volume", return_value=False), patch("cutbridge.storage._copy_file", side_effect=OSError(28, "disk full")):
            report = self.audit(archive=str(self.dest), apply=True)
        [item] = [entry for entry in report["archive"]["items"] if entry["kind"] == "report"][:1]
        self.assertTrue(item["status"].startswith("failed"), item["status"])
        self.assertEqual((old.is_dir(), [path for path in self.dest.rglob("*") if path.is_file()]), (True, [Path(report["archive"]["manifest"])]))

    def test_a_source_that_cannot_be_removed_is_kept_and_refused_next_run(self):
        old = self.report(1, days=90)
        self.report(2, days=60)
        with patch("cutbridge.storage._same_volume", return_value=False), patch("cutbridge.storage.shutil.rmtree", side_effect=PermissionError(13, "in use")):
            first = self.audit(archive=str(self.dest), apply=True)
        [item] = [entry for entry in first["archive"]["items"] if entry["kind"] == "report"][:1]
        self.assertTrue(item["status"].startswith("copied_source_kept") and "copy is complete" in item["status"], item["status"])
        self.assertTrue(old.is_dir())
        second = self.audit(archive=str(self.dest), apply=True)
        [again] = [entry for entry in second["archive"]["items"] if entry["kind"] == "report"][:1]
        self.assertIn("already archived", again["status"])

    def test_a_discarded_sketch_moves_with_its_companion_and_verify_then_reports_it_missing(self):
        sketch, clip = self.discarded_sketch("Prise d'été.mp4")
        companion = self.write(clip.with_name(clip.name + ".cutbridge.json"), 4, days=90)
        report = self.audit(archive=str(self.dest), sketches=True, apply=True)
        [item] = [entry for entry in report["archive"]["items"] if entry["kind"] == "sketch"]
        moved = self.dest / report["workspaces"][0]["id"] / "sketches"
        self.assertEqual((item["status"], (moved / "Prise d'été.mp4").is_file(), (moved / companion.name).is_file()), ("archived", True, True))
        after = self.call("verify")
        self.assertEqual((after["ok"], after["coherence"]["discarded_sketches"][0]["bytes"]), (True, None))

    def test_only_files_made_for_the_sketch_travel_with_it(self):
        _, clip = self.discarded_sketch("take.fx-0123456789ab.mp4")
        receipt = clip.with_suffix(".json")
        receipt.write_text(json.dumps({"kind": "fx_bake", "output": str(clip)}), "utf-8")
        peaks = self.write(clip.with_name(clip.name + ".sfk"), 4)
        mine = [self.write(clip.with_name(name), 4) for name in (clip.name + ".psd", clip.stem + ".txt", "take.json", clip.name + ".notes.json")]
        self.audit(archive=str(self.dest), sketches=True, apply=True)
        self.assertEqual([path.name for path in (clip, receipt, peaks) if path.exists()], [])
        self.assertEqual([path.name for path in mine if not path.exists()], [])
        _, other = self.discarded_sketch("b.fx-0123456789ab.mp4")
        foreign = other.with_suffix(".json")
        foreign.write_text(json.dumps({"output": str(clip)}), "utf-8")   # a receipt of another clip
        self.audit(archive=str(self.dest), sketches=True, apply=True)
        self.assertEqual((other.exists(), foreign.exists()), (False, True))

    def test_a_sketch_changed_since_it_was_recorded_is_refused(self):
        _, clip = self.discarded_sketch("changed.mp4")
        self.write(clip, 999, days=90)
        report = self.audit(archive=str(self.dest), sketches=True)
        [item] = [entry for entry in report["archive"]["items"] if entry["kind"] == "sketch"]
        self.assertTrue(item["status"].startswith("refused: it changed"), item["status"])

    def test_a_sketch_named_by_another_document_is_refused(self):
        _, clip = self.discarded_sketch("named.mp4")
        self.put("brief", mode="guided", references=[{"text": "the take", "source": self.identity(clip)}])
        report = self.audit(archive=str(self.dest), sketches=True)
        [item] = [entry for entry in report["archive"]["items"] if entry["kind"] == "sketch"]
        self.assertTrue(item["status"].startswith("refused: another document"), item["status"])

    def test_a_sketch_used_by_another_workspace_stays(self):
        _, clip = self.discarded_sketch("shared.mp4")
        first = self.workspace

        def sketch(apply=True):
            report = self.audit(archive=str(self.dest), sketches=True, apply=apply)
            [item] = [entry for entry in report["archive"]["items"] if entry["kind"] == "sketch"]
            return item["status"]

        elsewhere = self.base / "other edit" / "direction"   # known to the mailbox only: outside the audited folder
        elsewhere.parent.mkdir()
        for folder in (self.project / "second", elsewhere):
            with self.subTest(folder=folder.parent.name):
                folder.mkdir()
                self.bridge.call("cutbridge_direction", {"action": "init", "workspace": str(folder)})
                self.workspace = folder
                brief = self.put("brief", mode="guided", references=[{"text": "the take", "source": self.identity(clip)}])
                self.assertTrue(sketch().startswith("refused: another document names it"), folder)
                self.assertTrue(clip.is_file())
                path = folder / "documents" / f"{brief['id']}.json"
                path.write_bytes(b"{")   # unreadable: whether it names the sketch is unknown
                self.assertTrue(sketch().startswith("refused: a workspace or document cannot be read"), folder)
                self.assertTrue(clip.is_file())
                shutil.rmtree(folder)   # a registered workspace that was deleted blocks nothing
        self.workspace = first
        letter = next(f"{c}:\\" for c in "ZYXWVUTSRQPONMLKJIHGFED" if not os.path.exists(f"{c}:\\"))
        head = self.bridge.home / "direction" / "unplugged.json"
        head.write_text(json.dumps({"folder": letter + "edit"}), encoding="utf-8")
        self.assertTrue(sketch().startswith("refused: a workspace or document cannot be read"))
        head.unlink()
        self.assertEqual((sketch(), clip.exists()), ("archived", False))

    def test_a_sketch_moves_only_when_vegas_is_proven_closed(self):
        _, clip = self.discarded_sketch("open.mp4")

        def refused(because):
            report = self.audit(archive=str(self.dest), sketches=True, apply=True)
            [item] = [entry for entry in report["archive"]["items"] if entry["kind"] == "sketch"]
            self.assertTrue(item["status"].startswith("refused: VEGAS") and because in item["status"], item["status"])
            self.assertTrue(clip.is_file())

        # A render or a dialog stops the heartbeat: online is false while VEGAS is open.
        for state in ("ready", "busy", "rendering", "awaiting_approval", "uncertain", "interrupted"):
            with self.subTest(state=state), patch.object(Bridge, "status", return_value={"online": state in ("ready", "busy"), "state": state}):
                refused(state)
        nothing = self.processes
        self.processes = b'"vegas230.exe","13888","Console","1","2,665,056 K"\r\n'   # without the CutBridge window, or with another mailbox
        refused("VEGAS is running")
        self.processes = OSError("no tasklist")
        refused("could not be listed")
        self.processes = nothing
        self.audit(archive=str(self.dest), sketches=True, apply=True)
        self.assertFalse(clip.exists())

    def test_a_workspace_whose_verify_fails_moves_nothing(self):
        old = self.report(1, days=90)
        self.report(2, days=60)
        self.put("brief", mode="guided")
        next((self.workspace / "documents").iterdir()).unlink()   # a journaled document is missing
        report = self.audit(archive=str(self.dest), apply=True)
        [item] = report["archive"]["items"]
        self.assertTrue(item["status"].startswith("refused: verify reports problems") and old.is_dir(), item["status"])

    def test_a_busy_workspace_is_refused_during_apply(self):
        old = self.report(1, days=90)
        self.report(2, days=60)

        @contextlib.contextmanager
        def busy(path, timeout=0.0):
            raise TimeoutError("held")
            yield   # pragma: no cover
        with patch("cutbridge.direction.file_lock", busy):
            report = self.audit(archive=str(self.dest), apply=True)
        [item] = report["archive"]["items"]
        self.assertTrue(item["status"].startswith("refused: the workspace is busy") and old.is_dir())

    def test_the_archive_cannot_be_inside_a_project_folder_a_workspace_or_the_cache(self):
        for place in (self.project / "exports", self.workspace / "x", self.cache / "x"):
            with self.subTest(place=place.name), self.assertRaisesRegex(ToolError, "cannot be inside"):
                self.audit(archive=str(place))

    def test_archive_needs_a_folder(self):
        with self.assertRaisesRegex(ToolError, "needs --folder"):
            storage.storage(Bridge(self.home, create=False), [], False, str(self.dest))

    def test_command_line_archive_rules(self):
        def run(*arguments):
            return subprocess.run([sys.executable, "-m", "cutbridge", "--home", str(self.home), *arguments], capture_output=True, timeout=60,
                                  cwd=self.temp.name, env={**os.environ, "PYTHONPATH": str(ROOT)})
        for arguments, message in (
                (["--storage", "--archive", str(self.dest)], b"needs --storage and --folder"),
                (["--storage", "--folder", str(self.project), "--apply"], b"need --archive"),
                (["--storage", "--folder", str(self.project), "--older-than", "5"], b"need --archive"),
                (["--storage", "--folder", str(self.project), "--clean", "--archive", str(self.dest)], b"cannot be used together"),
                (["--storage", "--folder", str(self.project), "--archive", str(self.dest), "--older-than", "0"], b"between 1 and 3650")):
            with self.subTest(arguments=arguments):
                refused = run(*arguments)
                self.assertEqual((refused.returncode, message in refused.stderr), (2, True), refused.stderr)
        planned = run("--storage", "--folder", str(self.project), "--archive", str(self.dest))
        self.assertEqual((planned.returncode, json.loads(planned.stdout)["archive"]["dry_run"]), (0, True))
        self.assertFalse(self.dest.exists())


if __name__ == "__main__":
    unittest.main()
