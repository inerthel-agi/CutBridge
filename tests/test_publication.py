import importlib.util
from pathlib import Path
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "check-publication.py"
PROFILE = "C:" + chr(92) + "Users" + chr(92) + "someone"  # assembled at run time, so this file itself stays clean


def load():
    spec = importlib.util.spec_from_file_location("check_publication", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class PublicationCheckTests(unittest.TestCase):
    def test_worktree_pointer_is_skipped_but_neighbouring_files_are_scanned(self):
        with tempfile.TemporaryDirectory() as temp:
            check = load()
            check.ROOT = Path(temp)
            (check.ROOT / ".git").write_text(f"gitdir: {PROFILE}/repo/.git/worktrees/review\n", encoding="utf-8")
            (check.ROOT / "leak.md").write_text(f"see {PROFILE}\n", encoding="utf-8")
            self.assertEqual([finding[0] for finding in check.scan()], ["leak.md"])

    def test_a_folder_that_ignores_itself_is_not_scanned(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            check = load()
            check.ROOT = root
            (root / ".venv").mkdir()
            (root / ".venv" / "pyvenv.cfg").write_text(f"home = {PROFILE}{chr(92)}Python\n", encoding="utf-8")
            (root / "notes.md").write_text("nothing personal\n", encoding="utf-8")
            self.assertEqual(len(check.scan()), 1, "without its own .gitignore the folder is scanned")
            (root / ".venv" / ".gitignore").write_text("*\n", encoding="utf-8")
            self.assertEqual(check.scan(), [])
            (root / "leak.md").write_text(f"see {PROFILE}{chr(92)}Desktop\n", encoding="utf-8")
            self.assertEqual([finding[0] for finding in check.scan()], ["leak.md"])
            (root / "kept").mkdir()  # ignores itself but is no virtual environment: still scanned
            (root / "kept" / ".gitignore").write_text("*\n", encoding="utf-8")
            (root / "kept" / "forced.md").write_text(f"see {PROFILE}\n", encoding="utf-8")
            self.assertEqual(sorted(finding[0] for finding in check.scan()), ["kept/forced.md", "leak.md"])


if __name__ == "__main__":
    unittest.main()
