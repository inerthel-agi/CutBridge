"""Offline tests of scripts/*.ps1 on a temporary copy, with fake MCP client CLIs.

Nothing here touches the real VEGAS install, the real Documents folder or real client
configs: the scripts run from a copy under a temp folder whose name contains accents,
with a PATH that only holds the fake shims, Python and the Windows system folders.
These are simulated script tests, not tests performed in VEGAS.
"""

import contextlib
import ctypes
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from cutbridge.bridge import EXPECTED_CONNECTOR
from cutbridge.schemas import ToolError

ROOT = Path(__file__).resolve().parent.parent
POWERSHELL = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
WINDOWS = sys.platform == "win32" and POWERSHELL.exists()

FAKE_CLI = r'''
import json, os, sys
from pathlib import Path

client, args = sys.argv[1], sys.argv[2:]
state = Path(os.environ["FAKE_CLI_STATE"])
with open(state / "calls.log", "a", encoding="utf-8") as log:
    log.write(json.dumps([client] + args, ensure_ascii=False) + "\n")


def write(path, command, command_args):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"mcpServers": {"cutbridge": {"command": command, "args": command_args}}}, ensure_ascii=False), encoding="utf-8")


if client == "codex" and args[:2] == ["mcp", "get"]:
    stored = state / "codex.json"
    if not stored.exists():
        sys.stderr.write("Error: No MCP server named 'cutbridge' found.\n")
        raise SystemExit(1)
    sys.stdout.buffer.write(stored.read_bytes() + b"\n")
elif client == "codex" and args[:2] == ["mcp", "add"]:
    command = args[args.index("--") + 1:]
    (state / "codex.json").write_text(json.dumps({"name": "cutbridge", "transport": {"type": "stdio", "command": command[0], "args": command[1:]}}, ensure_ascii=False), encoding="utf-8")
elif client == "claude" and args[:2] == ["mcp", "add"]:
    command = args[args.index("--") + 1:]
    write(Path(".mcp.json"), command[0], command[1:])
elif client == "gemini" and args[:2] == ["mcp", "add"]:
    command = args[args.index("cutbridge") + 1:]
    write(Path(".gemini") / "settings.json", command[0], command[1:])
elif client == "agy" and args[:2] == ["mcp", "add"]:
    # Like the real agy: add or update one entry of the user's global config, keeping the others.
    command = args[args.index("--") + 1:]
    path = Path(os.environ["USERPROFILE"]) / ".gemini" / "config" / "mcp_config.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    data.setdefault("mcpServers", {})["cutbridge"] = {"command": command[0], "args": command[1:]}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
else:
    raise SystemExit(3)
'''

COPY_DIRS = ("scripts", "cutbridge", "vegas", "assets")


def ignore(directory, names):
    return {name for name in names if name in ("__pycache__", "work", "bin") or name.endswith((".exe", ".dll"))}


@unittest.skipUnless(WINDOWS, "Windows PowerShell 5.1 required")
class ScriptHarness(unittest.TestCase):
    def setUp(self):
        self.temp = Path(tempfile.mkdtemp(prefix="cutbridge-scripts-"))
        self.addCleanup(shutil.rmtree, self.temp, True)
        self.project = self.temp / "H\u00e9l\u00e8ne" / "CutBridge"  # accented, like a French user profile
        for name in COPY_DIRS:
            shutil.copytree(ROOT / name, self.project / name, ignore=ignore)
        self.shims = self.temp / "shims"
        self.shims.mkdir()
        self.state = self.temp / "state"
        self.state.mkdir()
        (self.shims / "fakecli.py").write_text(FAKE_CLI, encoding="utf-8")
        self.documents = self.temp / "extensions"

    def shim(self, *clients):
        for client in clients:
            (self.shims / f"{client}.cmd").write_text(
                f'@"{sys.executable}" "%~dp0fakecli.py" {client} %*\r\n', encoding="ascii")

    def env(self, path_parts=None):
        system = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
        parts = [self.shims, Path(sys.executable).parent, system, system / "WindowsPowerShell" / "v1.0"]
        env = {key: value for key, value in os.environ.items() if key.upper() not in ("PATH", "CUTBRIDGE_VEGAS_APP", "CUTBRIDGE_HOME")}
        env["PATH"] = os.pathsep.join(str(part) for part in (path_parts or parts))
        env["FAKE_CLI_STATE"] = str(self.state)
        return env

    def ps(self, script, *args, env=None, timeout=240):
        done = subprocess.run([str(POWERSHELL), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(self.project / "scripts" / script), *args],
                              capture_output=True, env=env or self.env(), timeout=timeout, cwd=str(self.temp))
        done.text = (done.stdout + b"\n" + done.stderr).decode("utf-8", "replace")
        return done

    def ps_command(self, command, env=None):
        done = subprocess.run([str(POWERSHELL), "-NoProfile", "-Command", command], capture_output=True, env=env or self.env(), timeout=120)
        done.text = (done.stdout + b"\n" + done.stderr).decode("utf-8", "replace")
        return done

    def calls(self):
        log = self.state / "calls.log"
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []

    def registrations(self):
        return [call for call in self.calls() if call[1:3] == ["mcp", "add"]]

    # --- Connect-Agents.ps1 (INST-04, 05, 06, 07) ---

    def test_one_client_present_registers_once(self):
        self.shim("claude")
        done = self.ps("Connect-Agents.ps1", "-Apply")
        self.assertEqual(done.returncode, 0, done.text)
        self.assertEqual([call[0] for call in self.registrations()], ["claude"])
        self.assertTrue((self.project / ".mcp.json").is_file())
        self.assertIn("codex CLI not found", done.text)

    def test_second_run_is_already_registered_with_accented_path(self):
        self.shim("claude", "gemini")
        first = self.ps("Connect-Agents.ps1", "-Apply")
        self.assertEqual(first.returncode, 0, first.text)
        second = self.ps("Connect-Agents.ps1", "-Apply")
        self.assertEqual(second.returncode, 0, second.text)
        self.assertEqual(second.text.count("already registered"), 2, second.text)
        self.assertEqual(len(self.registrations()), 2)

    def test_codex_missing_server_does_not_stop_the_other_clients(self):
        # The fake "mcp get" writes to stderr and exits 1, as the real Codex does for an unknown server.
        self.shim("codex", "claude", "gemini")
        first = self.ps("Connect-Agents.ps1", "-Apply")
        self.assertEqual(first.returncode, 0, first.text)
        self.assertEqual(sorted(call[0] for call in self.registrations()), ["claude", "codex", "gemini"])
        second = self.ps("Connect-Agents.ps1", "-Apply")
        self.assertEqual(second.returncode, 0, second.text)
        self.assertEqual(second.text.count("already registered"), 3, second.text)
        self.assertEqual(len(self.registrations()), 3)

    def antigravity_env(self):
        # A temporary profile: the real ~/.gemini/config/mcp_config.json is never read or written.
        profile = self.temp / "profile"
        env = self.env()
        env["USERPROFILE"] = str(profile)
        return env, profile / ".gemini" / "config" / "mcp_config.json"

    def test_antigravity_registers_through_agy_and_keeps_other_servers(self):
        self.shim("agy")
        env, config = self.antigravity_env()
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps({"mcpServers": {"other": {"command": "other.exe"}}}), encoding="utf-8")
        first = self.ps("Connect-Agents.ps1", "-Apply", "-Agents", "antigravity", env=env)
        self.assertEqual(first.returncode, 0, first.text)
        self.assertEqual([call[0] for call in self.registrations()], ["agy"])
        servers = json.loads(config.read_text(encoding="utf-8"))["mcpServers"]
        self.assertEqual(set(servers), {"other", "cutbridge"})
        args = servers["cutbridge"]["args"]
        self.assertEqual(len(args), 1)
        # PowerShell can expand the Windows runner's short (8.3) temp path.
        self.assertTrue(Path(args[0]).samefile(self.project / "cutbridge" / "__main__.py"), args)
        second = self.ps("Connect-Agents.ps1", "-Apply", "-Agents", "antigravity", env=env)
        self.assertEqual(second.returncode, 0, second.text)
        self.assertIn("antigravity already registered", second.text)
        self.assertEqual(len(self.registrations()), 1)

    def test_antigravity_refuses_a_different_cutbridge_entry(self):
        self.shim("agy")
        env, config = self.antigravity_env()
        config.parent.mkdir(parents=True)
        stored = json.dumps({"mcpServers": {"cutbridge": {"command": "python.exe", "args": [r"C:\elsewhere\__main__.py"]}}})
        config.write_text(stored, encoding="utf-8")
        done = self.ps("Connect-Agents.ps1", "-Apply", "-Agents", "antigravity", env=env)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("different server named cutbridge", done.text)
        self.assertEqual(self.registrations(), [])
        self.assertEqual(config.read_text(encoding="utf-8"), stored)

    def test_no_client_found_names_the_clis(self):
        done = self.ps("Connect-Agents.ps1")
        self.assertNotEqual(done.returncode, 0)
        for name in ("codex", "claude", "gemini", "antigravity"):
            self.assertIn(name, done.text)
        self.assertEqual(self.calls(), [])

    def test_explicit_agent_that_is_missing_fails(self):
        self.shim("claude")
        done = self.ps("Connect-Agents.ps1", "-Agents", "gemini")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("gemini", done.text)

    def test_dry_run_prints_commands_and_registers_nothing(self):
        self.shim("claude")
        done = self.ps("Connect-Agents.ps1")
        self.assertEqual(done.returncode, 0, done.text)
        self.assertIn("claude 'mcp' 'add'", done.text)
        self.assertEqual(self.calls(), [])
        self.assertFalse((self.project / ".mcp.json").exists())

    def test_windowsapps_python_alias_is_refused(self):
        alias = self.temp / "Microsoft" / "WindowsApps" / "python.exe"
        alias.parent.mkdir(parents=True)
        alias.write_bytes(b"")
        self.shim("claude")
        done = self.ps("Connect-Agents.ps1", "-Apply", "-PythonPath", str(alias))
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("WindowsApps", done.text)
        self.assertEqual(self.calls(), [])

    def test_python_older_than_3_10_is_refused(self):
        old = self.temp / "oldpython" / "python.cmd"
        old.parent.mkdir()
        old.write_text("@exit /b 1\r\n", encoding="ascii")
        self.shim("claude")
        done = self.ps("Connect-Agents.ps1", "-Apply", "-PythonPath", str(old))
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("3.10", done.text)
        self.assertEqual(self.calls(), [])

    # --- VegasPath.ps1 (INST-03) ---

    def test_resolve_uses_environment_and_reports_explicit_mistakes(self):
        app = self.temp / "My VEGAS" / "App"
        app.mkdir(parents=True)
        (app / "ScriptPortal.Vegas.dll").write_bytes(b"x")
        helper = self.project / "scripts" / "VegasPath.ps1"
        env = self.env()
        env["CUTBRIDGE_VEGAS_APP"] = str(app)
        found = self.ps_command(f". '{helper}'; Resolve-VegasAppPath", env=env)
        self.assertEqual(found.stdout.decode().strip(), str(app), found.text)
        bad = self.ps_command(f". '{helper}'; Resolve-VegasAppPath -Requested '{self.temp}'", env=env)
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("-VegasAppPath", bad.text)

    def test_steam_libraries_are_read_from_libraryfolders_vdf(self):
        steam = self.temp / "Steam"
        (steam / "steamapps").mkdir(parents=True)
        (steam / "steamapps" / "libraryfolders.vdf").write_text(
            '"libraryfolders"\n{\n\t"0"\n\t{\n\t\t"path"\t\t"Z:\\\\Games\\\\Steam"\n\t}\n\t"1"\n\t{\n\t\t"path"\t\t"Y:\\\\Lib"\n\t}\n}\n', encoding="utf-8")
        helper = self.project / "scripts" / "VegasPath.ps1"
        done = self.ps_command(f". '{helper}'; Get-SteamLibraryPaths -SteamRoot '{steam}'")
        lines = done.stdout.decode().split()
        self.assertEqual(lines, [str(steam), r"Z:\Games\Steam", r"Y:\Lib"], done.text)

    # --- Install-Vegas.ps1 (INST-08, INST-09) ---

    def prepare_build(self, content=b"connector-1", digest="digest-1"):
        (self.project / "bin").mkdir(exist_ok=True)
        (self.project / "bin" / "CutBridge.Vegas.dll").write_bytes(content)
        (self.project / "bin" / "CutBridge.Vegas.sources.sha256").write_text(digest, encoding="ascii")

    def install(self, *extra):
        return self.ps("Install-Vegas.ps1", "-SkipBuild", "-ExtensionDirectory", str(self.documents), *extra)

    def backups(self):
        return sorted((self.project / "work").glob("connector-backup-*.dll"))

    def test_install_twice_is_idempotent_and_does_not_back_up(self):
        self.prepare_build()
        first = self.install()
        self.assertEqual(first.returncode, 0, first.text)
        self.assertEqual((self.documents / "CutBridge.Vegas.dll").read_bytes(), b"connector-1")
        # The runner's temp folder is an 8.3 short path (RUNNER~1); the script writes the long one. Compare resolved paths.
        written = (self.documents / "CutBridge.home").read_text(encoding="utf-8")
        self.assertEqual(os.path.normcase(os.path.realpath(written)), os.path.normcase(os.path.realpath(str(self.project / "work" / "bridge"))))
        second = self.install()
        self.assertEqual(second.returncode, 0, second.text)
        self.assertIn("Already installed", second.text)  # also proves the accented mailbox path compares equal
        self.assertEqual(self.backups(), [])
        self.assertEqual(list(self.documents.glob("*.tmp")), [])

    def test_changed_build_is_backed_up_then_replaced(self):
        self.prepare_build()
        self.assertEqual(self.install().returncode, 0)
        self.prepare_build(b"connector-2", "digest-2")
        old = [self.project / "work" / f"connector-backup-{letter * 32}.dll" for letter in "3458b"]   # early versions named them at random
        for path in old:
            path.write_bytes(b"older")
        done = self.install()
        self.assertEqual(done.returncode, 0, done.text)
        self.assertEqual((self.documents / "CutBridge.Vegas.dll").read_bytes(), b"connector-2")
        kept = self.backups()
        self.assertEqual((len(kept), old[0].exists()), (5, False), "the oldest name goes, never the backup just made")
        backups = [path for path in kept if path not in old]
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), b"connector-1")
        self.assertRegex(backups[0].name, r"^connector-backup-\d{8}T\d{9}Z\.dll$")

    def test_connector_in_use_fails_before_any_backup(self):
        self.prepare_build()
        self.assertEqual(self.install().returncode, 0)
        self.prepare_build(b"connector-2", "digest-2")
        target = str(self.documents / "CutBridge.Vegas.dll")
        kernel32 = ctypes.windll.kernel32
        kernel32.CreateFileW.restype = ctypes.c_void_p
        handle = kernel32.CreateFileW(target, 0x80000000 | 0x40000000, 0, None, 3, 0x80, None)  # read/write, share none, OPEN_EXISTING
        self.assertNotEqual(handle, ctypes.c_void_p(-1).value)
        try:
            done = self.install()
        finally:
            kernel32.CloseHandle(ctypes.c_void_p(handle))
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("in use", done.text)
        self.assertEqual(self.backups(), [])
        self.assertEqual((self.documents / "CutBridge.Vegas.dll").read_bytes(), b"connector-1")

    def test_uninstall_dry_run_then_real_removal_keeps_the_rest(self):
        self.prepare_build()
        self.assertEqual(self.install().returncode, 0)
        dry = self.install("-Uninstall", "-WhatIf")
        self.assertEqual(dry.returncode, 0, dry.text)
        self.assertTrue((self.documents / "CutBridge.Vegas.dll").exists())
        self.assertTrue((self.documents / "CutBridge.home").exists())
        stranger = self.documents / "Other.dll"
        stranger.write_bytes(b"not ours")
        real = self.install("-Uninstall")
        self.assertEqual(real.returncode, 0, real.text)
        self.assertEqual(sorted(path.name for path in self.documents.iterdir()), ["Other.dll"])
        self.assertTrue((self.project / "bin" / "CutBridge.Vegas.dll").exists())

    def test_uninstall_refuses_an_extension_that_belongs_to_another_clone(self):
        self.prepare_build()
        self.assertEqual(self.install().returncode, 0)
        other_home = self.temp / "other" / "work" / "bridge"
        other_home.mkdir(parents=True)
        (self.documents / "CutBridge.home").write_text(str(other_home), encoding="utf-8")
        done = self.install("-Uninstall")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("-Force", done.text)
        self.assertTrue((self.documents / "CutBridge.Vegas.dll").exists())
        forced = self.install("-Uninstall", "-Force")
        self.assertEqual(forced.returncode, 0, forced.text)
        self.assertFalse((self.documents / "CutBridge.Vegas.dll").exists())
        self.assertFalse((self.documents / "CutBridge.home").exists())

    def test_uninstall_removes_extension_when_previous_clone_no_longer_exists(self):
        self.prepare_build()
        self.assertEqual(self.install().returncode, 0)
        (self.documents / "CutBridge.home").write_text(str(self.temp / "renamed-away" / "work" / "bridge"), encoding="utf-8")
        done = self.install("-Uninstall")
        self.assertEqual(done.returncode, 0, done.text)
        self.assertIn("no longer exists", done.text)
        self.assertFalse((self.documents / "CutBridge.Vegas.dll").exists())
        self.assertFalse((self.documents / "CutBridge.home").exists())

    def test_install_refuses_another_existing_clone_unless_forced_and_updates_a_missing_one(self):
        self.prepare_build()
        self.assertEqual(self.install().returncode, 0)
        other_home = self.temp / "other-clone" / "work" / "bridge"
        other_home.mkdir(parents=True)
        (self.documents / "CutBridge.home").write_text(str(other_home), encoding="utf-8")
        self.prepare_build(b"connector-2", "digest-2")
        refused = self.install()
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("-Force", refused.text)
        self.assertEqual((self.documents / "CutBridge.Vegas.dll").read_bytes(), b"connector-1")
        self.assertEqual((self.documents / "CutBridge.home").read_text(encoding="utf-8"), str(other_home))
        self.assertEqual(self.backups(), [])
        forced = self.install("-Force")
        self.assertEqual(forced.returncode, 0, forced.text)
        self.assertEqual((self.documents / "CutBridge.Vegas.dll").read_bytes(), b"connector-2")
        written = (self.documents / "CutBridge.home").read_text(encoding="utf-8")
        self.assertEqual(os.path.normcase(os.path.realpath(written)), os.path.normcase(os.path.realpath(str(self.project / "work" / "bridge"))))
        # A moved/renamed previous folder that no longer exists updates cleanly without -Force.
        (self.documents / "CutBridge.home").write_text(str(self.temp / "gone-clone" / "work" / "bridge"), encoding="utf-8")
        self.prepare_build(b"connector-3", "digest-3")
        updated = self.install()
        self.assertEqual(updated.returncode, 0, updated.text)
        self.assertIn("no longer exists", updated.text)
        self.assertEqual((self.documents / "CutBridge.Vegas.dll").read_bytes(), b"connector-3")
        written = (self.documents / "CutBridge.home").read_text(encoding="utf-8")
        self.assertEqual(os.path.normcase(os.path.realpath(written)), os.path.normcase(os.path.realpath(str(self.project / "work" / "bridge"))))

    def test_install_replaces_corrupted_dll_and_recreates_missing_mailbox(self):
        # S11: the "Already installed" early return must verify the installed DLL hash and ensure work\bridge exists,
        # while still treating an unchanged sources digest with a fresh non-deterministic build as already installed.
        self.prepare_build(b"connector-1", "digest-1")
        self.assertEqual(self.install().returncode, 0)
        mailbox = self.project / "work" / "bridge"
        self.assertTrue(mailbox.is_dir())

        # Non-deterministic rebuild (same sources digest, new bin DLL bytes) while installed DLL is intact stays idempotent.
        self.prepare_build(b"connector-1-rebuilt", "digest-1")
        shutil.rmtree(mailbox)
        self.assertFalse(mailbox.exists())
        already = self.install()
        self.assertEqual(already.returncode, 0, already.text)
        self.assertIn("Already installed", already.text)
        self.assertTrue(mailbox.is_dir(), "Already installed early return must recreate a missing mailbox folder")
        self.assertEqual((self.documents / "CutBridge.Vegas.dll").read_bytes(), b"connector-1")
        self.assertEqual(self.backups(), [])

        # Corrupted or hand-replaced installed DLL with untouched digest and sidecar must be replaced.
        (self.documents / "CutBridge.Vegas.dll").write_bytes(b"corrupted-dll")
        repaired = self.install()
        self.assertEqual(repaired.returncode, 0, repaired.text)
        self.assertNotIn("Already installed", repaired.text)
        self.assertEqual((self.documents / "CutBridge.Vegas.dll").read_bytes(), b"connector-1-rebuilt")
        self.assertEqual(len(self.backups()), 1)
        self.assertEqual(self.backups()[0].read_bytes(), b"corrupted-dll")

    # --- Start-Vegas.ps1 (S6) ---

    @unittest.skipUnless(Path(os.environ.get("WINDIR", r"C:\Windows"), "Microsoft.NET", "Framework64", "v4.0.30319", "csc.exe").exists(), "csc.exe required")
    def test_start_vegas_exits_nonzero_when_vegas_process_never_appears(self):
        running = self.ps_command("if (Get-Process -Name 'vegas230' -ErrorAction SilentlyContinue) { 'yes' }")
        if running.stdout.decode().strip() == "yes":
            self.skipTest("VEGAS is currently running on this machine")
        fake_vegas = self.temp / "fake-vegas"
        fake_vegas.mkdir()
        (fake_vegas / "ScriptPortal.Vegas.dll").write_bytes(b"stub")
        noop_cs = self.temp / "noop.cs"
        noop_cs.write_text("class P { static void Main() {} }\n", encoding="ascii")
        csc = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Microsoft.NET" / "Framework64" / "v4.0.30319" / "csc.exe"
        built = subprocess.run([str(csc), "/nologo", "/target:winexe", f"/out:{fake_vegas / 'launch_vegas230.exe'}", str(noop_cs)],
                               capture_output=True, timeout=60)
        self.assertEqual(built.returncode, 0, built.stdout.decode("utf-8", "replace"))
        done = self.ps("Start-Vegas.ps1", "-VegasAppPath", str(fake_vegas), "-WaitSeconds", "1")
        self.assertNotEqual(done.returncode, 0, done.text)
        self.assertIn("No vegas230 process seen", done.text)

    # --- Test-Vegas.ps1 (TEST-01, S7) ---

    def _find_vegas_app_dir(self):
        helper = self.project / "scripts" / "VegasPath.ps1"
        done = self.ps_command(f". '{helper}'; Resolve-VegasAppPath -Optional")
        path = done.stdout.decode("utf-8", "replace").strip()
        return path if done.returncode == 0 and path and (Path(path) / "ScriptPortal.Vegas.dll").is_file() else None

    def _make_windowsapps_python_alias(self):
        alias_dir = self.temp / "Microsoft" / "WindowsApps"
        alias_dir.mkdir(parents=True, exist_ok=True)
        stub_cs = self.temp / "store_python.cs"
        stub_cs.write_text(
            'class P { static int Main() { System.Console.Error.WriteLine("Python was not found"); return 9009; } }\n',
            encoding="ascii")
        csc = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Microsoft.NET" / "Framework64" / "v4.0.30319" / "csc.exe"
        alias_exe = alias_dir / "python.exe"
        built = subprocess.run([str(csc), "/nologo", "/target:exe", f"/out:{alias_exe}", str(stub_cs)],
                               capture_output=True, timeout=60)
        self.assertEqual(built.returncode, 0, built.stdout.decode("utf-8", "replace"))
        return alias_dir

    @unittest.skipUnless(Path(os.environ.get("WINDIR", r"C:\Windows"), "Microsoft.NET", "Framework64", "v4.0.30319", "csc.exe").exists(), "csc.exe required")
    def test_offline_only_runs_protocol_and_session_and_skips_mailbox(self):
        done = self.ps("Test-Vegas.ps1", "-OfflineOnly", timeout=600)
        self.assertEqual(done.returncode, 0, done.text)
        self.assertIn("SKIPPED: mailbox checks", done.text)
        self.assertRegex(done.text, r"RESULT: Protocol PASS, Session PASS, Rules PASS, Forecast PASS, Protection PASS, Mailbox SKIPPED")

    @unittest.skipUnless(Path(os.environ.get("WINDIR", r"C:\Windows"), "Microsoft.NET", "Framework64", "v4.0.30319", "csc.exe").exists(), "csc.exe required")
    def test_test_vegas_skips_windowsapps_python_alias_and_fails_without_usable_python(self):
        # S7: skip the Store alias when a real Python follows on PATH; fail (not Mailbox PASS) when no usable Python exists.
        vegas_dir = self._find_vegas_app_dir()
        if not vegas_dir:
            self.skipTest("ScriptPortal.Vegas.dll not installed")
        alias_dir = self._make_windowsapps_python_alias()
        system = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
        base_sys = [system, system / "WindowsPowerShell" / "v1.0"]

        # Case 1: WindowsApps alias precedes real Python -> alias skipped, fixture generated, Mailbox PASS.
        with_real = self.env(path_parts=[alias_dir, Path(sys.executable).parent, *base_sys])
        passed = self.ps("Test-Vegas.ps1", "-VegasAppPath", vegas_dir, env=with_real, timeout=600)
        self.assertEqual(passed.returncode, 0, passed.text)
        self.assertNotIn("Python fixture not generated", passed.text)
        self.assertIn("Mailbox PASS", passed.text)

        # Case 2: Only WindowsApps alias (no usable Python) -> must not report Mailbox PASS and must exit non-zero.
        only_alias = self.env(path_parts=[alias_dir, *base_sys])
        failed = self.ps("Test-Vegas.ps1", "-VegasAppPath", vegas_dir, env=only_alias, timeout=600)
        self.assertNotEqual(failed.returncode, 0, failed.text)
        self.assertNotIn("Mailbox PASS", failed.text)
        self.assertIn("Mailbox INCOMPLETE", failed.text)


class ScriptFiles(unittest.TestCase):
    def test_no_script_parameter_has_a_drive_letter_default(self):
        pattern = re.compile(r"""\$\w+\s*=\s*['"][A-Za-z]:\\""")
        for path in sorted((ROOT / "scripts").glob("*.ps1")):
            text = path.read_text(encoding="utf-8")
            block = text[text.index("param("):] if "param(" in text else ""
            block = block[:block.index("\n)")] if "\n)" in block else block
            self.assertIsNone(pattern.search(block), f"{path.name} has an absolute drive-letter parameter default")

    def test_scripts_are_ascii_only(self):
        # Windows PowerShell 5.1 reads a BOM-less script as ANSI; ASCII is the only safe content.
        for path in sorted((ROOT / "scripts").glob("*.ps1")):
            path.read_bytes().decode("ascii")

    @unittest.skipUnless(WINDOWS, "Windows PowerShell required")
    def test_every_script_parses(self):
        command = ("Get-ChildItem scripts\\*.ps1 | ForEach-Object { $e=$null; [void][System.Management.Automation.Language.Parser]"
                   "::ParseFile($_.FullName,[ref]$null,[ref]$e); if ($e) { $_.Name; $e } }")
        done = subprocess.run([str(POWERSHELL), "-NoProfile", "-Command", command], capture_output=True, cwd=str(ROOT), timeout=120)
        self.assertEqual(done.stdout.decode().strip(), "", done.stdout.decode())

    def test_agents_md_requires_full_vegas_test_suite(self):
        # T1: AGENTS.md must require running scripts/Test-Vegas.ps1 (without -OfflineOnly) so mailbox tests are not skipped.
        text = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        self.assertRegex(text, r"scripts/Test-Vegas\.ps1(?!\s+-OfflineOnly)")


def _load_script(name):
    path = ROOT / "scripts" / name
    spec = importlib.util.spec_from_file_location(f"cutbridge_script_{path.stem.replace('-', '_')}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class LiveScriptApprovalTests(unittest.TestCase):
    """L1: live-check scripts must surface export_mode and awaiting_approval instead of silently timing out."""

    def test_verify_scripts_announce_and_wait_for_render_approval(self):
        for name in ("verify-render.py", "verify-targets.py", "verify-creative.py"):
            with self.subTest(script=name):
                mod = _load_script(name)
                now = [0.0]

                class FakeBridge:
                    def __init__(self, replies):
                        self._replies = list(replies)
                        self.polls = 0

                    def call(self, tool, params):
                        return {"job_id": "a" * 32, "state": "pending"}

                    def job_status(self, job_id):
                        idx = min(self.polls, len(self._replies) - 1)
                        self.polls += 1
                        return dict(self._replies[idx])

                # 1) Awaiting approval for 20 s (> timeout=10), then approved, then completed.
                holding = {"state": "running", "result": {"awaiting_approval": True,
                           "render": {"file_name": "out.mp4", "template": "Internet HD 1080p 29.97 fps"}}}
                replies = [holding, holding, holding, holding,
                           {"state": "running", "result": {"approved_utc": "2026-12-06T00:00:00Z"}},
                           {"state": "completed", "result": {"ok": True}}]
                fake = FakeBridge(replies)
                out = io.StringIO()

                def advance(_seconds):
                    now[0] += 5.0

                with mock.patch.object(mod, "bridge", fake), \
                     mock.patch.object(mod.time, "monotonic", side_effect=lambda: now[0]), \
                     mock.patch.object(mod.time, "sleep", side_effect=advance), \
                     contextlib.redirect_stdout(out):
                    reply = mod.run("vegas_render", {}, timeout=10)
                self.assertEqual(reply["state"], "completed")
                text = out.getvalue()
                self.assertIn("out.mp4", text)
                self.assertIn("Export", text)
                self.assertEqual(text.count("out.mp4"), 1, f"approval prompt repeated unexpectedly: {text!r}")

                # 2) Never approved -> timeout message explicitly states it is awaiting approval.
                now[0] = 0.0
                stuck = FakeBridge([holding])

                def advance_big(_seconds):
                    now[0] += 500.0

                with mock.patch.object(mod, "bridge", stuck), \
                     mock.patch.object(mod.time, "monotonic", side_effect=lambda: now[0]), \
                     mock.patch.object(mod.time, "sleep", side_effect=advance_big), \
                     contextlib.redirect_stdout(io.StringIO()):
                    with self.assertRaises(ToolError) as caught:
                        mod.run("vegas_render", {}, timeout=10)
                self.assertIn("approval", str(caught.exception).lower())

                # 3) Interrupted connector fails immediately instead of hanging until timeout.
                now[0] = 0.0
                dead = FakeBridge([{"state": "running", "connector_state": "interrupted", "detail": "connector stopped"}])
                with mock.patch.object(mod, "bridge", dead), \
                     mock.patch.object(mod.time, "monotonic", side_effect=lambda: now[0]), \
                     mock.patch.object(mod.time, "sleep", side_effect=advance), \
                     contextlib.redirect_stdout(io.StringIO()):
                    with self.assertRaises(ToolError) as caught:
                        mod.run("vegas_render", {}, timeout=10)
                self.assertIn("interrupted", str(caught.exception).lower())
                self.assertEqual(dead.polls, 1)

    def test_verify_scripts_announce_export_mode_at_startup(self):
        for name in ("verify-render.py", "verify-targets.py", "verify-creative.py"):
            with self.subTest(script=name):
                mod = _load_script(name)

                class StartupBridge:
                    def status(self):
                        return {"online": True, "state": "ready", "export_mode": "approval",
                                "connector": {"version": EXPECTED_CONNECTOR}, "server": {"restart_needed": False}}

                    def call(self, tool, params):
                        return {"job_id": "b" * 32, "state": "pending"}

                    def job_status(self, job_id):
                        return {"state": "completed", "result": {"path": "existing.veg", "tracks": [], "event_count": 1}}

                out = io.StringIO()
                with mock.patch.object(mod, "bridge", StartupBridge()), \
                     mock.patch.object(mod.shutil, "which", return_value="ffmpeg"), \
                     mock.patch.object(sys, "argv", [name]), \
                     contextlib.redirect_stdout(out):
                    with self.assertRaises((SystemExit, ToolError)):
                        mod.main()
                text = out.getvalue()
                self.assertIn("approval", text.lower(), f"{name} did not announce export_mode=approval at startup: {text!r}")
                self.assertIn("Export", text)

    def test_smoke_vegas_save_announces_and_waits_for_render_approval(self):
        mod = _load_script("smoke-vegas.py")
        tag = "testl1" + "0" * 26
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        scratch = Path(folder.name) / "checks" / f"smoke-{tag}"
        now = [0.0]

        class SmokeBridge:
            def __init__(self, _home=None):
                self.jobs = {}
                self.seq = 0
                self.project_state = "empty"
                self.mute = False

            def status(self):
                return {"online": True, "state": "ready", "home": str(scratch), "export_mode": "approval"}

            def call(self, tool, params):
                self.seq += 1
                jid = f"{self.seq:032x}"
                self.jobs[jid] = [tool, params, 0]
                return {"job_id": jid, "state": "pending"}

            def job_status(self, job_id):
                tool, params, polls = self.jobs[job_id]
                self.jobs[job_id][2] = polls + 1
                if tool == "vegas_get_project":
                    if self.project_state == "empty":
                        return {"state": "completed", "result": {"path": None, "tracks": [], "truncated": False, "project_token": "t" * 32}}
                    if self.project_state == "one":
                        return {"state": "completed", "result": {"tracks": [{"events": [{"event_id": "1", "duration": 1.5, "offset": 0.25, "mute": self.mute}]}]}}
                    return {"state": "completed", "result": {"tracks": [{"events": [{"event_id": "1", "duration": 0.75}, {"event_id": "2", "duration": 0.75}]}]}}
                if tool == "vegas_probe_media":
                    return {"state": "completed", "result": {"media": [{"has_audio": True}]}}
                if tool == "vegas_set_project":
                    return {"state": "completed", "result": {"width": 1920, "height": 1080, "fps": 30}}
                if tool == "vegas_add_clips":
                    self.project_state = "one"
                    return {"state": "completed", "result": {}}
                if tool == "vegas_edit_event":
                    self.mute = params["mute"]
                    return {"state": "completed", "result": {}}
                if tool == "vegas_split_event":
                    self.project_state = "two"
                    return {"state": "completed", "result": {"right_event_id": "2"}}
                if tool == "vegas_delete_event":
                    self.project_state = "one"
                    return {"state": "completed", "result": {}}
                if tool == "vegas_save_project":
                    Path(params["path"]).write_bytes(b"veg-stub")
                    return {"state": "completed", "result": {}}
                if tool == "vegas_list_renderers":
                    return {"state": "completed", "result": {"renderers": [{"name": "Wave", "extensions": ".wav", "templates": ["16-bit PCM"]}]}}
                if tool == "vegas_render":
                    if polls < 4:  # 80 s (> 60 s default timeout) awaiting approval
                        return {"state": "running", "result": {"awaiting_approval": True,
                                "render": {"file_name": "render.wav", "template": "16-bit PCM"}}}
                    if polls == 4:
                        return {"state": "running", "result": {"approved_utc": "2026-12-06T00:00:00Z"}}
                    Path(params["path"]).write_bytes(b"RIFF" + b"\0" * 60)
                    return {"state": "completed", "result": {"path": params["path"]}}
                raise AssertionError(f"unexpected tool {tool}")

        def advance(_seconds):
            now[0] += 20.0

        fake_uuid = mock.Mock(hex=tag)
        out = io.StringIO()
        with mock.patch.object(mod, "Bridge", SmokeBridge), mock.patch.object(mod, "user_folder", return_value=Path(folder.name)), \
             mock.patch.object(mod.uuid, "uuid4", return_value=fake_uuid), \
             mock.patch.object(mod.time, "monotonic", side_effect=lambda: now[0]), \
             mock.patch.object(mod.time, "sleep", side_effect=advance), \
             mock.patch.object(sys, "argv", ["smoke-vegas.py", "--edit-empty-project", "--save"]), \
             contextlib.redirect_stdout(out):
            mod.main()
        text = out.getvalue()
        self.assertIn("approval", text.lower())
        self.assertIn("render.wav", text)
        self.assertIn("Export", text)
        self.assertTrue((scratch / "smoke.veg").is_file())

    def test_live_scripts_never_write_in_the_cutbridge_folder(self):
        # Their saves and renders go through the bridge, which refuses that folder.
        for name in ("smoke-vegas.py", "verify-render.py", "verify-targets.py", "verify-creative.py", "make-live-fixtures.py"):
            with self.subTest(script=name):
                self.assertNotRegex((ROOT / "scripts" / name).read_text("utf-8"), r"""["']work["']""")


if __name__ == "__main__":
    unittest.main()
