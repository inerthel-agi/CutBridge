import json
import os
from pathlib import Path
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
            f".{HEX}.cutbridge-fx.hook", f".sheet.{HEX}.cutbridge-sheet.jpg", ".song.mp3.cutbridge-partial", ".cutbridge-ab12cd34.tmp")]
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


if __name__ == "__main__":
    unittest.main()
