"""The edit plan through its adapters and across OS processes (lot E14): CLI and MCP parity on the 90 s reference edit, a fresh process that
resumes after a lost reply, read-only requests that cannot apply, and two processes that apply one unit at the same moment.

Every cutbridge process runs with the same patched entry point (no ffprobe on the synthetic media). The mailbox is answered by the
FakeVegas of test_edit_plan, in this process.
"""

import json
import os
import subprocess
import sys
import time
import unittest
import uuid
from pathlib import Path

from cutbridge.bridge import Bridge
from test_edit_plan import TOKEN, FakeVegas, PlanCase

ROOT = Path(__file__).resolve().parents[1]
PATCHED = ("import runpy, sys\n"
           "from unittest.mock import patch\n"
           "from cutbridge.bridge import Bridge\n"
           "patch.object(Bridge, 'format_problems', return_value=([], [])).start()\n"
           "patch.object(Bridge, '_media_facts', return_value=[]).start()\n"
           "sys.argv = ['cutbridge', *sys.argv[1:]]\n"
           "runpy.run_module('cutbridge', run_name='__main__')\n")
APPLY = ("import json, sys\n"
         "from pathlib import Path\n"
         "from unittest.mock import patch\n"
         "from cutbridge.bridge import Bridge\n"
         "patch.object(Bridge, 'format_problems', return_value=([], [])).start()\n"
         "patch.object(Bridge, '_media_facts', return_value=[]).start()\n"
         "bridge = Bridge(Path(sys.argv[1]))\n"
         "try:\n"
         "    print(json.dumps({'ok': bridge.call('cutbridge_edit_plan', json.loads(sys.argv[2]))}))\n"
         "except Exception as error:\n"
         "    print(json.dumps({'error': str(error)}))\n")
AUTH = {"by": "user", "text": "Approved in chat.", "partial_ok": True}


def child_env():
    return {**os.environ, "PYTHONPATH": str(ROOT)}


class Session:
    """One MCP server process: JSON-RPC lines in, one reply line each, until its input closes."""

    def __init__(self, home):
        self.process = subprocess.Popen([sys.executable, "-c", PATCHED, "--home", str(home), "--wait-default", "0"], stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=ROOT, env=child_env(), text=True, encoding="utf-8")
        self.count = 0
        self.send("initialize", {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "adapters", "version": "1"}})
        self.write({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def write(self, message):
        self.process.stdin.write(json.dumps(message) + "\n")
        self.process.stdin.flush()

    def send(self, method, params):
        self.count += 1
        self.write({"jsonrpc": "2.0", "id": self.count, "method": method, "params": params})
        return json.loads(self.process.stdout.readline())

    def tool(self, arguments):
        """(ok, text) of one cutbridge_edit_plan call."""
        result = self.send("tools/call", {"name": "cutbridge_edit_plan", "arguments": arguments})["result"]
        return (not result["isError"]), result["content"][0]["text"]

    def close(self):
        self.process.stdin.close()
        self.process.wait(timeout=60)
        errors = self.process.stderr.read()
        for pipe in (self.process.stdout, self.process.stderr):
            pipe.close()
        return errors


class Adapters(PlanCase):
    def setUp(self):
        super().setUp()
        self.sessions = []
        self.addCleanup(lambda: [session.close() for session in self.sessions if session.process.poll() is None])

    def cli(self, home, ws):
        """(ok, text) of one call through a fresh CLI process: the arguments travel in a file, the reply is stdout."""
        def tool(action, **request):
            path = self.root / f"arguments-{uuid.uuid4().hex[:8]}.json"
            path.write_text(json.dumps({"action": action, "workspace": ws, "request": request}, ensure_ascii=False), encoding="utf-8")
            done = subprocess.run([sys.executable, "-c", PATCHED, "--home", str(home), "--call", "cutbridge_edit_plan", "--arguments-file", str(path)],
                                  capture_output=True, text=True, encoding="utf-8", timeout=120, cwd=ROOT, env=child_env())
            return done.returncode == 0, done.stdout if done.returncode == 0 else done.stderr
        return tool

    def mcp(self, session, ws):
        def tool(action, **request):
            return session.tool({"action": action, "workspace": ws, "request": request})
        return tool

    def environment(self, name):
        """A second home with its own FakeVegas and direction workspace, for the second adapter of a comparison."""
        home = self.root / name
        Bridge(home).call("cutbridge_direction", {"action": "init", "workspace": str(self.edit / f"direction-{name}")})
        vegas = FakeVegas(home)
        self.addCleanup(vegas.stop)
        return home, str(self.edit / f"direction-{name}"), vegas

    def must(self, tool, action, **request):
        ok, text = tool(action, **request)
        self.assertTrue(ok, f"{action}: {text}")
        return json.loads(text)

    def settle(self, tool, receipt):
        """Reconciles an unfinished execution until its job ends; a receipt that ended is returned as it is."""
        for _ in range(200):
            if receipt["state"] in ("completed", "failed", "unknown", "refused"):
                return receipt
            time.sleep(0.05)
            receipt = self.must(tool, "reconcile", execution=receipt["execution"])
        self.fail(f"the job of {receipt['execution']} did not end: {receipt}")

    def reference(self):
        """The 90 s reference edit: 30 picture clips with fades, a crop, a speed ramp and a double-speed clip; six dialogue clips; music under
        a duck; three titles with a fade; two markers. Forty items, two units."""
        picture = []
        for number in range(30):
            item = {"id": f"p{number:02d}", "kind": "clip", "track": "picture", "source": "clip", "in": "0", "start": 90 * number, "frames": 90}
            if number % 4 == 1:
                item["fade_out"] = {"frames": 15, "curve": "smooth"}
            if number % 4 == 2:
                item["fade_in"] = {"frames": 9}
            if number == 5:
                item["crop"] = [{"frame": 0, "x": 0, "y": 0, "width": 640, "height": 360}, {"frame": 89, "x": 40, "y": 20, "width": 560, "height": 315}]
            if number == 6:
                item["ramp"] = [{"frame": 0, "speed": 1}, {"frame": 45, "speed": 0.5, "curve": "smooth"}, {"frame": 90, "speed": 1.5}]
            if number == 7:
                item["speed"] = 2
            picture.append(item)
        dialogue = [{"id": f"d{number}", "kind": "clip", "track": "dialogue", "source": "music", "in": "0", "start": 450 * number, "frames": 450}
                    for number in range(6)]
        music = [{"id": "m1", "kind": "clip", "track": "music", "source": "music", "in": "0", "start": 0, "frames": 2700}]
        titles = [{"id": f"t{number}", "kind": "title", "track": "titles", "start": 300 + 900 * number, "frames": 90, "text": f"Chapter {number + 1}",
                   "fade_in": {"frames": 10}} for number in range(3)]
        return {"title": "Reference 90 s", "purpose": "build", "timeline": {"rate": "30/1", "length": 2700, "width": 1920, "height": 1080, "origin": 0},
                "sources": [self.source(self.clip, "clip", "20"), self.source(self.music, "music", "120", has_video=False)], "tracks": self.tracks(),
                "items": picture + dialogue + music + titles,
                "ducks": [{"track": "music", "speech": [{"start": 450 * n, "end": 450 * n + 450} for n in range(6)], "depth_db": -12, "attack": 0.2,
                           "hold": 0.3, "release": 0.5}],
                "markers": [{"frame": 300, "label": "first title"}, {"frame": 600, "end": 900, "label": "beat region"}], "inputs": {}}

    def journey(self, tool, vegas, ws, body):
        """Store, validate, compile, preview and apply both units, reconcile each to its end: the calls an agent makes, whichever adapter sends them."""
        plan_id = self.must(tool, "store", plan=body)["id"]
        valid = self.must(tool, "validate", id=plan_id)["ok"]
        compiled = self.must(tool, "compile", id=plan_id)
        found = {"valid": valid, "units": [(row["steps"], row["provisional"]) for row in compiled["units"]], "verdicts": [], "states": [], "readback": []}
        for number in (0, 1):
            preview = self.must(tool, "preview", id=plan_id, unit=number)
            found["verdicts"].append(preview["verdict"])
            receipt = self.settle(tool, self.must(tool, "apply", id=plan_id, unit=number, preview_id=preview["preview_id"], project_token=TOKEN,
                                                  expected_revision=vegas.revision(), authorization=AUTH))
            found["states"].append(receipt["state"])
            document = self.bridge.call("cutbridge_direction", {"action": "get", "workspace": ws, "id": receipt["execution"]})["document"]
            found["readback"].append((document["readback"]["checked"], document["readback"]["mismatched_total"]))
        status = self.must(tool, "status", id=plan_id)
        found.update(status=[row["state"] for row in status["units"]], batches=vegas.sent.count("batch"), events=len(vegas.events),
                     markers=len(vegas.markers), tracks=[track["type"] for track in vegas.tracks])
        return found

    def test_the_reference_edit_gives_the_same_facts_through_the_cli_and_through_mcp(self):
        body = self.reference()
        cli_facts = self.journey(self.cli(self.bridge.home, self.ws), self.vegas, self.ws, body)
        home, ws, vegas = self.environment("mcp")
        session = Session(home)
        self.sessions.append(session)
        mcp_facts = self.journey(self.mcp(session, ws), vegas, ws, body)
        self.assertEqual(session.close(), "", "the MCP process wrote to its error stream")
        self.assertEqual(cli_facts, mcp_facts)
        # Unit 0 holds the clips, their edits, the ramp, crop, speed, titles and markers; unit 1 holds the track steps, which need the
        # track indices a fresh read gives after unit 0 (so compile alone leaves it provisional).
        self.assertEqual((cli_facts["valid"], cli_facts["units"], cli_facts["states"], cli_facts["status"]),
                         (True, [(13, False), (9, True)], ["completed", "completed"], ["completed", "completed"]))
        self.assertEqual((cli_facts["batches"], cli_facts["markers"]), (2, 1))
        self.assertTrue(all(mismatched == 0 for _, mismatched in cli_facts["readback"]), cli_facts["readback"])
        self.assertEqual(len(body["items"]), 40)

    def test_a_fresh_process_resumes_after_the_first_unit_was_applied_and_its_reply_was_lost(self):
        body = self.reference()
        cli = self.cli(self.bridge.home, self.ws)
        plan_id = self.must(cli, "store", plan=body)["id"]
        preview = self.must(cli, "preview", id=plan_id, unit=0)
        self.vegas.hold = {"batch"}                       # the connector has not taken the batch yet when the first process ends
        ok, text = cli("apply", id=plan_id, unit=0, preview_id=preview["preview_id"], project_token=TOKEN, expected_revision=self.vegas.revision(),
                       authorization=AUTH)
        self.assertTrue(ok, text)                          # its reply is never read: the caller is gone
        self.vegas.hold = set()                           # the job runs and ends while no process holds its receipt
        session = Session(self.bridge.home)
        self.sessions.append(session)
        mcp = self.mcp(session, self.ws)
        self.assertEqual(self.must(mcp, "status", id=plan_id)["units"][0]["state"], "submitted")
        self.settle(mcp, self.must(mcp, "reconcile", execution=self.must(mcp, "status", id=plan_id)["units"][0]["execution"]))
        ok, text = mcp("apply", id=plan_id, unit=0, preview_id=preview["preview_id"], project_token=TOKEN, expected_revision=self.vegas.revision(),
                       authorization=AUTH)
        self.assertFalse(ok)
        self.assertIn("already submitted", text)   # it is never sent twice
        second = self.must(mcp, "preview", id=plan_id, unit=1)
        receipt = self.settle(mcp, self.must(mcp, "apply", id=plan_id, unit=1, preview_id=second["preview_id"], project_token=TOKEN,
                                             expected_revision=self.vegas.revision(), authorization=AUTH))
        self.assertEqual(receipt["state"], "completed")
        self.assertEqual(self.vegas.sent.count("batch"), 2)
        self.assertEqual([row["state"] for row in self.must(mcp, "status", id=plan_id)["units"]], ["completed", "completed"])
        self.assertEqual(self.must(mcp, "status", id=plan_id)["next"], "every unit is completed and read back")

    def test_a_read_only_request_cannot_apply_through_either_adapter(self):
        body = self.reference()
        cli = self.cli(self.bridge.home, self.ws)
        plan_id = self.must(cli, "store", plan=body)["id"]
        preview = self.must(cli, "preview", id=plan_id, unit=0)
        session = Session(self.bridge.home)
        self.sessions.append(session)
        mcp = self.mcp(session, self.ws)
        apply_shaped = {"id": plan_id, "unit": 0, "preview_id": preview["preview_id"], "project_token": TOKEN,
                        "expected_revision": self.vegas.revision(), "authorization": AUTH}
        for action in ("validate", "compile", "status", "preview", "reconcile"):
            for adapter, tool in (("cli", cli), ("mcp", mcp)):
                with self.subTest(action=action, adapter=adapter):
                    request = {"execution": "0" * 16, **apply_shaped} if action == "reconcile" else apply_shaped
                    ok, text = tool(action, **request)
                    self.assertFalse(ok, text)
        self.assertEqual(self.vegas.sent.count("batch"), 0)
        self.assertNotIn("batch", self.vegas.sent)

    def test_two_processes_that_apply_one_unit_at_the_same_moment_send_one_batch(self):
        plan_id = self.stored(self.reference())
        preview = self.act("preview", id=plan_id, unit=0)
        self.vegas.hold = {"batch"}                       # the first batch stays with the connector until both have answered
        arguments = json.dumps({"action": "apply", "workspace": self.ws, "request": {"id": plan_id, "unit": 0, "preview_id": preview["preview_id"],
                                                                                      "project_token": TOKEN, "expected_revision": self.vegas.revision(),
                                                                                      "authorization": AUTH}})
        runs = [subprocess.Popen([sys.executable, "-c", APPLY, str(self.bridge.home), arguments], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 cwd=ROOT, env=child_env(), text=True, encoding="utf-8") for _ in range(2)]
        replies = []
        for run in runs:
            out, err = run.communicate(timeout=120)
            self.assertEqual(run.returncode, 0, err)
            replies.append(json.loads(out.strip().splitlines()[-1]))
        winners = [reply["ok"] for reply in replies if "ok" in reply]
        losers = [reply["error"] for reply in replies if "error" in reply]
        self.assertEqual((len(winners), len(losers)), (1, 1), replies)
        self.assertIn(winners[0]["execution"], losers[0], "the other process is not told which execution holds the unit")
        self.assertIn("never sent twice", losers[0])
        self.vegas.hold = set()
        self.wait_for("reconcile", lambda reply: reply["state"] == "completed", execution=winners[0]["execution"])
        self.assertEqual(self.vegas.sent.count("batch"), 1)


if __name__ == "__main__":
    unittest.main()
