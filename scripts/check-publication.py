"""Fail when a file that would be published holds personal data or a secret.

Run from anywhere:  python scripts/check-publication.py

The scan covers the whole working tree except the folders and files that
.gitignore keeps out of the repository (work/, bin/, notes/, ...) and Python
virtual environments (a folder with pyvenv.cfg and its own .gitignore of "*",
as venv writes it). It does not need git. Checks:

  * absolute user-profile paths such as C:\\Users\\<name>\\ or /home/<name>/
    (placeholders like <name>, %USERPROFILE%, $env:... are fine);
  * e-mail addresses other than the project's own placeholders;
  * private keys and common token shapes;
  * any term listed in .publication-denylist (one per line, case-insensitive,
    kept out of git so that your own name never appears in a published file);
  * files that must not be published (ScriptPortal.Vegas.dll, saved projects,
    media), by extension.

Exit code 0 = clean, 1 = findings. Standard library only.
"""
import fnmatch
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
SKIP_DIRS = {".git", "work", "bin", "notes", ".claude", ".gemini", "__pycache__", "build", "dist"}
SKIP_FILES = {".git", ".mcp.json", ".publication-denylist", "PUBLICATION-PLAN.md"}
BINARY_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".zip", ".pyc"}
FORBIDDEN_SUFFIXES = {".dll", ".exe", ".pdb", ".veg", ".bak", ".sfk", ".mp4", ".mov", ".wav"}
ALLOWED_FILES = {"assets/cutbridge-mark.png"}

PATTERNS = [
    ("user-profile path", re.compile(r"[A-Za-z]:(?:\\{1,2}|/)Users(?:\\{1,2}|/)(?![<%{$])[^\\/\s\"'<>|*?]+", re.I)),
    ("user-profile path", re.compile(r"/(?:home|Users)/(?![<%{$])[A-Za-z0-9._-]+/")),
    ("AppData path", re.compile(r"AppData(?:\\{1,2}|/)(?:Local|Roaming)", re.I)),
    ("e-mail address", re.compile(r"\b[A-Za-z0-9._%+-]+@(?!example\.|users\.noreply\.github\.com)[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
    ("private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("token", re.compile(r"\b(?:ghp_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}|sk-[A-Za-z0-9_-]{30,}|AKIA[0-9A-Z]{16}|xox[baprs]-[A-Za-z0-9-]{10,})\b")),
]
# Lines that show a pattern on purpose (this script, tests of it, docs about placeholders).
SELF = pathlib.Path(__file__).resolve()


def ignored_by_gitignore(rel, patterns):
    name = rel.rsplit("/", 1)[-1]
    for pat in patterns:
        negate = pat.startswith("!")
        raw = pat[1:] if negate else pat
        raw = raw.rstrip("/")
        hit = fnmatch.fnmatch(rel, raw) or fnmatch.fnmatch(name, raw) or rel.startswith(raw + "/")
        if hit and not negate:
            return not any(fnmatch.fnmatch(rel, p[1:]) for p in patterns if p.startswith("!"))
    return False


def load_gitignore():
    path = ROOT / ".gitignore"
    if not path.is_file():
        return []
    return [l.strip() for l in path.read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#")]


def self_ignored_dirs():
    """Python virtual environments: pyvenv.cfg next to a .gitignore of '*' (written by venv), so git never sees them."""
    found = set()
    for marker in ROOT.rglob(".gitignore"):
        try:
            if (marker.parent != ROOT and (marker.parent / "pyvenv.cfg").is_file()
                    and marker.read_text(encoding="utf-8").split() == ["*"]):
                found.add(marker.parent)
        except (UnicodeDecodeError, OSError):
            continue
    return found


def load_denylist():
    path = ROOT / ".publication-denylist"
    if not path.is_file():
        return []
    return [l.strip().lower() for l in path.read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#")]


def scan():
    findings = []
    gitignore = load_gitignore()
    deny = load_denylist()
    hidden = self_ignored_dirs()
    if not deny:
        print("note: no .publication-denylist found; only generic patterns are checked", file=sys.stderr)
    for path in sorted(ROOT.rglob("*")):
        if not path.is_file() or path == SELF:
            continue
        rel = path.relative_to(ROOT).as_posix()
        if any(part in SKIP_DIRS for part in path.relative_to(ROOT).parts[:-1]) or path.name in SKIP_FILES:
            continue
        if ignored_by_gitignore(rel, gitignore) and rel not in ALLOWED_FILES:
            continue
        if any(parent in hidden for parent in path.parents):
            continue
        suffix = path.suffix.lower()
        if suffix in FORBIDDEN_SUFFIXES and rel not in ALLOWED_FILES:
            findings.append((rel, 0, "forbidden file type", suffix))
            continue
        if suffix in BINARY_SUFFIXES:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            findings.append((rel, 0, "unreadable as UTF-8", "check by hand"))
            continue
        for number, line in enumerate(text.splitlines(), 1):
            low = line.lower()
            for label, rx in PATTERNS:
                m = rx.search(line)
                if m:
                    findings.append((rel, number, label, m.group(0)))
            for term in deny:
                if term in low:
                    findings.append((rel, number, "denylist term", term))
    return findings


def main():
    findings = scan()
    for rel, number, label, what in findings:
        print(f"{rel}:{number}: {label}: {what}")
    print(f"{len(findings)} finding(s)")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
