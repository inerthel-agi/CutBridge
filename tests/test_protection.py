"""Sequence protection (J1-J4, J7, J8): policy, binding, impact, guard, exceptions and releases. Simulated: a thread answers the mailbox like
the connector (FakeVegas of test_edit_plan, extended with capabilities, protection state and the bind reply). Temporary folders, synthetic
files; the real workspace and mailbox are never touched. Impact spans are checked against hand-worked values in ticks and frames."""

import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from cutbridge import protection
from cutbridge.bridge import EXPECTED_CONNECTOR, Bridge, timestamp, utc_now, write_json
from cutbridge.direction import Workspace
from cutbridge.records import protection as records
from cutbridge.schemas import BATCH_ACTIONS, ToolError
from test_edit_plan import ACTIONS as CONNECTOR_ACTIONS, TOKEN, FakeVegas

ROOT = Path(__file__).resolve().parents[1]
TICK = 10_000_000
PROTECTED_ACTIONS = sorted({*CONNECTOR_ACTIONS, "bind_protection", "protection_status"})
PLAN = "0123456789abcdef"
LOCK = {"id": "lock", "mode": "locked", "origin": "user", "start": 0, "end": 180, "words": "Keep the opening."}     # 0 to 6 s at 30/1
MID = {"id": "mid", "mode": "timing_locked", "origin": "user", "start": 60, "end": 120, "words": "Keep the middle in place."}   # 2 to 4 s


class Connector(FakeVegas):
    """FakeVegas plus the 1.5.0 wire: capabilities, protection state, bind_protection, and the fields a snapshot needs to prove its axes."""

    def __init__(self, home, capabilities=(), gain=True):
        self.capabilities, self.gain, self.protection_state, self.generation = list(capabilities), gain, "none", None
        self.bound, self.exceptions, self.workspace = [], [], None
        self.groups = {}             # event id -> group number, as VEGAS reports it (0 when none)
        self.changed, self.refuse = set(), None      # what a test decides: rules changed by hand, and the connector's refusal of a bind
        self.requests = []           # (action, params) as the connector received them
        super().__init__(home)

    def _beat(self):
        write_json(self.home / "heartbeat.json", {"connector": "VEGAS", "version": EXPECTED_CONNECTOR, "updated_utc": timestamp(utc_now()),
                                                 "busy": False, "process_id": 1, "project_token": TOKEN, "actions": PROTECTED_ACTIONS,
                                                 "capabilities": self.capabilities,
                                                 "protection": {"state": self.protection_state, "generation": self.generation, "rules": len(self.bound),
                                                                "detail": "", "project": getattr(self, "project_path", None)} if self.capabilities else None})

    def _answer(self, request):
        action, params = request["action"], request.get("params") or {}
        self.requests.append((action, params))
        if action in ("bind_protection", "protection_status") and self.capabilities:
            if action == "bind_protection":
                if self.refuse:
                    return {"state": "failed", "error": self.refuse, "result": {}}
                if "rules" in params:
                    self.bound, self.changed, self.exceptions = [dict(rule) for rule in params["rules"]], set(), []
                self.bound = [rule for rule in self.bound if rule["id"] not in params.get("release", [])]
                self.exceptions += [{"id": item["id"], "used": False} for item in params.get("exceptions", [])]
                self.generation, self.workspace = params["generation"], params["workspace"]
                self.protection_state = "enforced" if self.bound else "none"
                self._beat()
            digest = lambda rule: ("d" if rule["id"] in self.changed else "c") * 16
            rules = [{"id": r["id"], "mode": r["mode"], "start": r["start"], "end": r["end"], "digest": "c" * 16, "current": digest(r),
                      "intact": None if self.protection_state == "unverified" else r["id"] not in self.changed, "events": 1} for r in self.bound]
            state = "violated" if self.changed and self.protection_state == "enforced" else self.protection_state
            return {"state": "completed", "result": {"state": state, "detail": "", "generation": self.generation, "workspace": self.workspace, "rules": rules, "exceptions": self.exceptions,
                                                     "persisted": self.project_path is not None, "project_path": self.project_path, "project_token": TOKEN, "revision": self.revision()}}
        if action == "preview_batch" and self.capabilities:
            answer = super()._answer(request)
            if isinstance(answer.get("result"), dict):
                answer["result"]["policy"] = self.policy or {"state": self.protection_state, "eligible": True, "count": 0, "rules": [], "violations": []}
            return answer
        return super()._answer(request)

    def _project(self, params):
        result = super()._project(params)
        result["path"] = self.project_path
        for track in result["tracks"]:                      # the detail fields of connector 1.5 (recorded in VEGAS), here all at rest
            sound = track["type"] == "audio"
            track.update(mute=False, effects=[], **({"volume_db": 0.0, "volume_envelope": None} if sound else
                                                    {"composite_mode": "SourceAlpha", "composite_level": 1.0, "track_motion": [], "adjustment": False}))
            for event in track.get("events", []):
                event.update(effects=[], locked=False, group=self.groups.get(event["event_id"], 0), fade_in_curve="slow", fade_out_curve="fast")
                event.update({"normalize": False} if sound else {"motion": {"keyframes": []}, "velocity": None, "transition_in": None, "transition_out": None, "resample_mode": "smart"})
                if sound and self.gain:
                    event["gain_db"] = 0.0
        return result


def snapshot_row(number, track, kind, start, duration, path="", offset=0.0, mute=False, gain=0.0):
    """A snapshot row as revision_compare makes it (ticks), for digest checks that need no connector."""
    ticks = lambda seconds: round(seconds * TICK)
    return {"kind": "event", "id": str(number), "track": track, "type": kind, "start": ticks(start), "duration": ticks(duration), "path": path or None,
            "offset": ticks(offset), "rate": "1", "mute": mute, "gain": gain, "fade_in": None, "fade_out": None, "normalize": False, "resample": None,
            "locked": False, "group": "", "effects": [], "keys": []}


def plan_tracks():
    """A plan named only for its track keys: picture is video track 0, dialogue is audio track 1 in this fake."""
    return {"tracks": [{"key": "picture", "type": "video", "order": 0}, {"key": "dialogue", "type": "audio", "order": 0}], "items": []}


class ProtectionCase(unittest.TestCase):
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
        for target in (patch.object(Bridge, "format_problems", return_value=([], [])), patch.object(Bridge, "_media_facts", return_value=[])):
            target.start()
            self.addCleanup(target.stop)
        self.edit = self.root / "edit"
        self.edit.mkdir()
        self.clip, self.music = self.edit / "clip.mp4", self.edit / "music.wav"
        self.clip.write_bytes(b"synthetic picture and sound" * 40)
        self.music.write_bytes(b"synthetic music" * 90)
        self.folder = self.edit / "direction"
        self.folder.mkdir()
        self.bridge.call("cutbridge_direction", {"action": "init", "workspace": str(self.folder)})
        self.ws = str(self.folder)
        self.start_connector()

    def start_connector(self, capabilities=(), gain=True):
        if getattr(self, "vegas", None) is not None:
            self.vegas.stop()
        self.vegas = Connector(self.bridge.home, capabilities, gain)
        self.vegas.project_path = self.project()
        self.addCleanup(self.vegas.stop)
        # Tracks: video (index 0), audio (index 1). Events in seconds: 10 picture 0-6 (clip, source 0), 11 picture 6-10, 12 music 0-6,
        # 13 music 10-12, and 14 (added by one test) picture again at 20-26 from source 0.
        self.vegas.tracks = [{"id": 1, "type": "video"}, {"id": 2, "type": "audio"}]
        self.vegas.events = {
            "10": {"track": 1, "path": str(self.clip), "start": 0.0, "duration": 6.0, "offset": 0.0, "mute": False, "fade_in": 0.0, "fade_out": 0.0, "playback_rate": 1.0, "kind": "clip", "name": "clip"},
            "11": {"track": 1, "path": str(self.clip), "start": 6.0, "duration": 4.0, "offset": 6.0, "mute": False, "fade_in": 0.0, "fade_out": 0.0, "playback_rate": 1.0, "kind": "clip", "name": "clip"},
            "12": {"track": 2, "path": str(self.music), "start": 0.0, "duration": 6.0, "offset": 0.0, "mute": False, "fade_in": 0.0, "fade_out": 0.0, "playback_rate": 1.0, "kind": "clip", "name": "clip"},
            "13": {"track": 2, "path": str(self.music), "start": 10.0, "duration": 2.0, "offset": 0.0, "mute": False, "fade_in": 0.0, "fade_out": 0.0, "playback_rate": 1.0, "kind": "clip", "name": "clip"},
        }

    def act(self, action, **request):
        return self.bridge.call("cutbridge_protect", {"action": action, "workspace": self.ws, "request": request}, default_wait=0)

    def declare(self, rules, rate="30/1", **extra):
        return self.act("declare", rate=rate, rules=rules, **extra)

    def bind(self, policy, expected=None):
        return self.act("bind", policy=policy, project=self.project(), **({"expected_digests": expected} if expected is not None else {}))

    def digests(self):
        return {rule["id"]: rule["digest"] for rule in self.act("status", project=self.project(), live=True)["rules"]}

    def batch(self, steps, **extra):
        return self.bridge.call("vegas_batch", {"steps": steps, "expected_revision": self.vegas.revision(), "project_token": TOKEN, **extra}, default_wait=0)

    def done(self, receipt):
        return self.bridge.wait(receipt["job_id"], 20, 0.05)

    def project(self):
        return str(self.edit / "trailer.veg")

    def record_path(self):
        return self.bridge.home / protection.FILE

    def stored(self):
        return json.loads(self.record_path().read_text(encoding="utf-8"))["bindings"] if self.record_path().exists() else {}

    def record(self):
        return self.stored()[protection._key(self.project())]

    def documents(self, doc_type):
        return [key for key, info in Workspace(self.folder, self.bridge.home).index().items() if info.get("type") == doc_type]

    def wait_for_heartbeat(self, condition):
        deadline = time.monotonic() + 10
        while not condition(self.bridge.status()):
            if time.monotonic() > deadline:
                self.fail("the connector heartbeat never showed the expected protection state")
            time.sleep(0.02)


class StepHashTests(unittest.TestCase):
    def test_reference_hash_matches_the_connector_fixture(self):
        steps = [{"action": "edit_event", "params": {"event_id": "1", "mute": True, "gain_db": -3.5}},
                 {"action": "ripple", "params": {"start": 4, "close_gap": True}},
                 {"action": "set_audio", "params": {"track_index": 1, "volume_db": -2.0}},
                 {"action": "add_subtitles", "params": {"cues": [{"start": 0, "duration": 1.25, "text": "Café Ω \x7f\n"}]}}]
        self.assertEqual(protection.steps_sha256(steps), "d2288dbdf0ae83a2bed2cc60610dce3ab99aa7dff3165cbd8e72aa406663537b")

    def test_key_order_does_not_change_the_hash_but_a_changed_number_does(self):
        first = [{"action": "ripple", "params": {"start": 4, "close_gap": True}}]
        self.assertEqual(protection.steps_sha256(first), protection.steps_sha256([{"params": {"close_gap": True, "start": 4}, "action": "ripple"}]))
        self.assertNotEqual(protection.steps_sha256(first), protection.steps_sha256([{"action": "ripple", "params": {"start": 4.0, "close_gap": True}}]))

    def test_a_non_finite_number_is_refused(self):
        with self.assertRaisesRegex(ToolError, "not finite"):
            protection.steps_sha256([{"action": "ripple", "params": {"start": float("nan")}}])


class ClassificationTests(unittest.TestCase):
    def test_every_connector_action_is_classified_and_the_table_matches_the_csharp_source(self):
        for action in [*BATCH_ACTIONS, "batch", "preview_batch", "get_project", "set_project", "merge_project", "undo_last", "new_project",
                       "open_project", "save_project", "render", "snapshot", "preflight", "list_renderers", "list_effects", "probe_media",
                       "generate_proxies", "preview_effect"]:
            self.assertIn(action, protection.ACTION_CLASS, action)
        text = (ROOT / "vegas" / "Protection.cs").read_text(encoding="utf-8")
        found = {}
        for names, kind in re.findall(r'new\[\] \{([^}]*)\}\)?\s*map\[action\] = (\w+);', text):
            for name in re.findall(r'"([a-z_]+)"', names):
                found[name] = kind.lower()
        self.assertEqual(set(found), set(protection.ACTION_CLASS))
        for name, kind in found.items():
            self.assertEqual(protection.ACTION_CLASS[name], kind, name)

    def test_the_mode_names_match_between_the_declaration_and_the_checker(self):
        self.assertEqual(tuple(protection.MODE_AXES), records.MODES)


class DeclareTests(ProtectionCase):
    def test_each_mode_states_what_it_forbids_and_permits(self):
        rules = [{"id": f"r{n}", "mode": mode, "origin": "agent", "start": 0, "end": 30} for n, mode in enumerate(protection.MODE_AXES)]
        by_mode = {rule["id"]: rule for rule in self.declare(rules)["rules"]}
        # The same table as vegas/ProtectionTests.cs, Modes: what the connector refuses in each mode.
        self.assertEqual(by_mode["r1"]["permitted"], ["replace", "fade", "mute", "new layer", "colour", "gain"])     # timing_locked
        self.assertEqual(by_mode["r2"]["permitted"], ["gain"])                                                 # visual_locked
        self.assertEqual(by_mode["r3"]["permitted"], ["colour"])                                               # audio_locked
        self.assertEqual(by_mode["r4"]["permitted"], ["move", "fade", "mute", "new layer", "colour", "gain"])        # content_locked: it may move as it is
        self.assertEqual(by_mode["r0"]["permitted"], [])                                                       # locked: nothing in the range
        self.assertEqual(by_mode["r5"]["permitted"], [])                                                       # review_required: all, unless an exception

    def test_an_unknown_mode_is_refused_and_unlocks_nothing(self):
        with self.assertRaises(ToolError):
            self.declare([{"id": "x", "mode": "always", "origin": "agent", "start": 0, "end": 30}])
        self.assertEqual(self.documents("protection"), [])

    def test_origin_words_and_frames_are_checked(self):
        for rule, pattern in (({"id": "a", "mode": "locked", "origin": "user", "start": 0, "end": 30}, "needs words"),
                              ({"id": "a", "mode": "locked", "origin": "user", "start": 0, "end": 30, "words": "   "}, "needs words"),
                              ({"id": "a", "mode": "locked", "origin": "agent", "start": 0, "end": 30, "words": "x"}, "cannot carry them"),
                              ({"id": "a", "mode": "locked", "origin": "agent", "start": 30, "end": 30}, "later than start"),
                              ({"id": "a", "mode": "locked", "origin": "agent", "start": 0, "end": 30, "tracks": ["picture"]}, "give plan")):
            with self.subTest(rule=rule), self.assertRaisesRegex(ToolError, pattern):
                self.declare([rule])
        with self.assertRaisesRegex(ToolError, "same id"):
            self.declare([{"id": "a", "mode": "locked", "origin": "agent", "start": 0, "end": 30}, {"id": "a", "mode": "locked", "origin": "agent", "start": 0, "end": 30}])

    def test_frames_become_seconds_at_the_declared_rate(self):
        reply = self.declare([{"id": "a", "mode": "locked", "origin": "agent", "start": 60, "end": 120}], rate="30000/1001")
        self.assertEqual(reply["rules"][0]["frames"], [60, 120])
        self.assertAlmostEqual(reply["rules"][0]["seconds"][0], 60 * 1001 / 30000, places=9)

    def test_a_sequence_resolves_to_the_span_of_its_plan_items(self):
        body = {"tracks": [], "items": [{"id": "a", "sequence": "hook", "start": 30, "frames": 60}, {"id": "b", "sequence": "hook", "start": 120, "frames": 30},
                                       {"id": "c", "sequence": "other", "start": 0, "frames": 10}]}
        with patch("cutbridge.protection._plan", return_value=body):
            reply = self.declare([{"id": "hook", "mode": "timing_locked", "origin": "agent", "sequence": "hook", "plan": PLAN}])
        self.assertEqual(reply["rules"][0]["frames"], [30, 150])


class ImpactTests(ProtectionCase):
    def impact(self, steps):
        return self.act("impact", steps=steps, live=True)

    def test_a_ripple_is_judged_at_the_exact_end_of_a_range_and_inside_it(self):
        self.bind(self.declare([MID])["id"])
        # The range is 2 s to 4 s. A ripple at 4.0 s moves only what starts at or after 4.0 s: no contact, so the range is untouched.
        clear = self.impact([{"action": "ripple", "start": 4.0, "close_gap": True}])
        self.assertEqual((clear["count"], clear["eligible"], clear["violations"]), (0, True, []))
        # Whether VEGAS would run it is a separate answer: this fake connector does not run ripple, so its dry run is blocked.
        self.assertEqual(clear["technical"]["readiness"], "blocked")
        inside = self.impact([{"action": "ripple", "start": 2.0, "close_gap": True}])
        self.assertEqual({(v["rule"], v["axis"]) for v in inside["violations"]}, {("mid", "timing")})
        self.assertFalse(inside["eligible"])
        self.assertTrue(inside["alternatives"])

    def test_a_mute_on_another_track_is_compatible_and_a_mute_on_the_protected_picture_is_not(self):
        policy = self.declare([{"id": "lock", "mode": "locked", "origin": "agent", "start": 0, "end": 180, "plan": PLAN, "tracks": ["picture"]},
                               {"id": "tim", "mode": "timing_locked", "origin": "agent", "start": 0, "end": 180, "plan": PLAN, "tracks": ["picture"]}])
        with patch("cutbridge.protection._plan", return_value=plan_tracks()):
            self.bind(policy["id"])
        other = self.impact([{"action": "edit_event", "event_id": "12", "mute": True}])
        picture = self.impact([{"action": "edit_event", "event_id": "10", "mute": True}])
        self.assertEqual((other["count"], other["eligible"]), (0, True))
        self.assertEqual(sorted({(v["rule"], v["axis"]) for v in picture["violations"]}), [("lock", "visual")])
        self.assertFalse(picture["eligible"])

    def test_an_event_the_forecast_cannot_place_is_never_approved(self):
        self.bind(self.declare([LOCK])["id"])
        unknown = self.impact([{"action": "edit_event", "event_id": "99", "mute": True}])
        self.assertEqual(unknown["unknown_steps"], [0])
        self.assertEqual([v["axis"] for v in unknown["violations"]], ["unknown"])
        self.assertFalse(unknown["eligible"])

    def test_a_track_gain_change_is_judged_only_where_gain_is_proven(self):
        policy = self.declare([{"id": "aud", "mode": "audio_locked", "origin": "agent", "start": 0, "end": 180, "plan": PLAN, "tracks": ["dialogue"]}])
        with patch("cutbridge.protection._plan", return_value=plan_tracks()):
            self.bind(policy["id"])
        step = [{"action": "set_audio", "track_index": 1, "volume_db": -3.0}]
        self.assertEqual([v["axis"] for v in self.impact(step)["violations"]], ["audio"])
        self.start_connector(gain=False)                       # the same project; this connector reports no gain
        unproven = self.impact(step)
        self.assertEqual([v["axis"] for v in unproven["violations"]], ["unknown"])
        self.assertFalse(unproven["eligible"])

    def test_an_inserted_track_shifts_indices_and_is_unknown_for_track_scoped_rules(self):
        policy = self.declare([{"id": "vis", "mode": "visual_locked", "origin": "agent", "start": 0, "end": 180},
                               {"id": "vis_p", "mode": "visual_locked", "origin": "agent", "start": 0, "end": 180, "plan": PLAN, "tracks": ["picture"]}])
        with patch("cutbridge.protection._plan", return_value=plan_tracks()):
            self.bind(policy["id"])
            reply = self.impact([{"action": "add_adjustment_track"}])
        by_rule = {}
        for item in reply["violations"]:
            by_rule.setdefault(item["rule"], set()).add(item["axis"])
        self.assertEqual(by_rule, {"vis": {"visual"}, "vis_p": {"unknown"}})
        self.assertFalse(reply["eligible"])

    def test_an_impact_on_a_stored_snapshot_gives_the_verdict_of_the_live_read(self):
        self.bind(self.declare([MID])["id"])
        stored = self.bridge.call("cutbridge_revision_compare", {"action": "capture", "workspace": self.ws, "request": {"label": "before"}}, default_wait=0)
        steps = [{"action": "ripple", "start": 2.0, "close_gap": True}]
        offline = self.act("impact", steps=steps, snapshot=stored["snapshot"])
        live = self.impact(steps)
        self.assertEqual(offline["technical"]["readiness"], "not_run")               # no connector dry run offline
        self.assertEqual([(v["rule"], v["axis"], v["step"]) for v in offline["violations"]], [(v["rule"], v["axis"], v["step"]) for v in live["violations"]])
        self.assertEqual([v["axis"] for v in offline["violations"]], ["timing"])

    def test_an_unlocked_intro_moves_freely_and_is_reached_only_where_it_reaches_the_locked_range(self):
        self.bind(self.declare([{"id": "body", "mode": "timing_locked", "origin": "agent", "start": 195, "end": 270}])["id"])   # 6.5 to 9 s at 30/1
        self.assertEqual(self.impact([{"action": "edit_event", "event_id": "10", "start": 0.5}])["count"], 0)     # span 0 to 6.5: touches at the edge only
        late = self.impact([{"action": "edit_event", "event_id": "10", "start": 3.0}])                             # span 0 to 9: reaches 6.5 to 9
        self.assertEqual([(v["rule"], v["axis"]) for v in late["violations"]], [("body", "timing")])
        self.assertFalse(late["eligible"])

    def test_splitting_a_protected_shot_is_refused_and_its_neighbour_is_not(self):
        self.bind(self.declare([{"id": "shot", "mode": "content_locked", "origin": "agent", "start": 0, "end": 180, "events": ["10"]}])["id"])
        split = self.impact([{"action": "split_event", "event_id": "10", "position": 3.0}])
        self.assertEqual([(v["rule"], v["axis"], v["event_id"]) for v in split["violations"]], [("shot", "content", "10")])
        self.assertFalse(split["eligible"])
        self.assertEqual(self.impact([{"action": "split_event", "event_id": "11", "position": 8.0}])["count"], 0)

    def test_replacing_the_source_of_a_protected_shot_reaches_every_event_that_shares_the_file(self):
        self.bind(self.declare([{"id": "shot", "mode": "content_locked", "origin": "agent", "start": 0, "end": 180, "events": ["10"]},
                                {"id": "late", "mode": "content_locked", "origin": "agent", "start": 180, "end": 300}])["id"])
        steps = [{"action": "replace_media", "items": [{"event_id": "10", "path": str(self.music)}]}]
        reply = self.impact(steps)
        self.assertEqual(sorted({(v["rule"], v["axis"]) for v in reply["violations"]}), [("late", "content"), ("shot", "content")])   # 11 shares clip.mp4
        self.assertEqual(reply["checked"][1]["touched_steps"], [0])
        self.assertFalse(reply["eligible"])

    def test_a_grouped_ripple_moves_partners_on_every_track_and_an_ungrouped_one_only_its_track(self):
        policy = self.declare([{"id": "dlg", "mode": "audio_locked", "origin": "agent", "start": 315, "end": 330, "plan": PLAN, "tracks": ["dialogue"]}])
        with patch("cutbridge.protection._plan", return_value=plan_tracks()):
            self.bind(policy["id"])
        ripple = {"action": "ripple", "start": 6.0, "close_gap": True, "track_indices": [0]}
        ungrouped = self.impact([ripple])
        self.assertEqual(ungrouped["count"], 0)                                          # the picture track alone: the sound rule is not reached
        self.vegas.groups = {"11": 9, "13": 9}                                           # the second clip's picture and its sound share a group
        grouped = self.impact([ripple])
        self.assertEqual([(v["rule"], v["axis"]) for v in grouped["violations"]], [("dlg", "audio")])

    def test_a_transition_is_judged_on_its_event_span_and_touches_a_locked_cut_only_inside_it(self):
        cut = self.declare([{"id": "cut", "mode": "visual_locked", "origin": "agent", "start": 165, "end": 195}])["id"]   # 5.5 to 6.5 s
        def judge(policy, event):
            step = {"action": "set_transition", "event_id": event, "side": "in", "plugin": "Cross Dissolve", "duration": 0.5}
            return self.act("impact", steps=[step], policy=policy, live=True)
        self.assertEqual([(v["rule"], v["axis"]) for v in judge(cut, "11")["violations"]], [("cut", "visual")])   # event 11 is 6 to 10 s
        self.assertEqual(judge(cut, "10")["count"], 1)                                                           # event 10 is 0 to 6 s: its span reaches 5.5 to 6
        edge = self.declare([{"id": "edge", "mode": "visual_locked", "origin": "agent", "start": 150, "end": 180}])["id"]   # 5 to 6 s
        self.assertEqual(judge(edge, "11")["count"], 0)                                                          # touching at 6 s is not contact

    def test_a_full_track_gain_reaches_a_protected_range_far_from_the_start(self):
        policy = self.declare([{"id": "aud", "mode": "audio_locked", "origin": "agent", "start": 300, "end": 360, "plan": PLAN, "tracks": ["dialogue"]}])
        with patch("cutbridge.protection._plan", return_value=plan_tracks()):
            self.bind(policy["id"])
            reply = self.impact([{"action": "set_audio", "track_index": 1, "volume_db": -3.0}])      # 10 to 12 s, on the whole dialogue track
        self.assertEqual([(v["rule"], v["axis"]) for v in reply["violations"]], [("aud", "audio")])


class GuardTests(ProtectionCase):
    def test_an_advisory_binding_refuses_a_protected_write_before_anything_is_queued(self):
        reply = self.bind(self.declare([LOCK])["id"])
        self.assertEqual(reply["enforcement"], "advisory")
        self.assertIn("advisory: this connector cannot enforce", reply["next"])
        with self.assertRaisesRegex(ToolError, "advisory: this connector cannot enforce"):
            self.batch([{"action": "edit_event", "event_id": "10", "mute": True}])
        self.assertNotIn("batch", [action for action, _ in self.vegas.requests])
        self.assertFalse(self.vegas.events["10"]["mute"])

    def test_a_dry_run_and_a_read_are_never_refused(self):
        self.bind(self.declare([LOCK])["id"])
        dry = self.bridge.call("vegas_batch", {"steps": [{"action": "edit_event", "event_id": "10", "mute": True}], "dry_run": True,
                                               "expected_revision": self.vegas.revision(), "project_token": TOKEN}, default_wait=0)
        self.assertEqual(self.done(dry)["state"], "completed")                       # a dry run is a read: the guard passes it
        self.assertEqual(self.bridge.call("vegas_get_project", {}, default_wait=0)["state"], "pending")

    def test_one_use_exception_allows_exactly_these_steps_once_and_never_reaches_the_connector(self):
        self.bind(self.declare([LOCK])["id"])
        steps = [{"action": "edit_event", "event_id": "10", "mute": True}]
        with self.assertRaisesRegex(ToolError, "is refused"):
            self.batch(steps, protection_exception="ex_000000000000")
        exception = self.act("exception", steps=steps, rules=["lock"], words="Mute the first clip only.", by="user", project=self.project(),
                             revision=self.vegas.revision())
        self.assertTrue(exception["one_use"])
        self.assertEqual(exception["enforcement"], "advisory")
        done = self.done(self.batch(steps, protection_exception=exception["exception"]))
        self.assertEqual(done["state"], "completed")
        self.assertTrue(self.vegas.events["10"]["mute"])
        sent = [params for action, params in self.vegas.requests if action == "batch"]
        self.assertEqual(len(sent), 1)
        self.assertNotIn("protection_exception", sent[0])
        with self.assertRaisesRegex(ToolError, "is refused"):
            self.batch([{"action": "edit_event", "event_id": "11", "mute": True}], protection_exception=exception["exception"])
        self.assertTrue(self.record()["exceptions"][0]["used"])

    def test_an_exception_is_bound_to_its_exact_steps_and_revision(self):
        self.bind(self.declare([LOCK])["id"])
        steps = [{"action": "edit_event", "event_id": "10", "mute": True}]
        exception = self.act("exception", steps=steps, rules=["lock"], words="Mute it.", by="user", project=self.project(), revision=self.vegas.revision())
        with self.assertRaisesRegex(ToolError, "is refused"):
            self.batch([{"action": "edit_event", "event_id": "10", "mute": False}], protection_exception=exception["exception"])
        self.assertFalse(self.record()["exceptions"][0]["used"])

    def test_an_exception_covers_only_the_rules_it_names_and_only_describable_steps(self):
        self.bind(self.declare([LOCK, MID])["id"])
        steps = [{"action": "edit_event", "event_id": "10", "mute": True}]
        with self.assertRaisesRegex(ToolError, "also reach lock"):
            self.act("exception", steps=steps, rules=["mid"], words="Mute it.", by="user", project=self.project(), revision=self.vegas.revision())
        with self.assertRaisesRegex(ToolError, "cannot be described"):
            self.act("exception", steps=[{"action": "edit_event", "event_id": "99", "mute": True}], rules=["lock"], words="Mute it.", by="user",
                     project=self.project(), revision=self.vegas.revision())
        with self.assertRaisesRegex(ToolError, "no exception is needed"):
            self.act("exception", steps=[{"action": "edit_event", "event_id": "13", "mute": True}], rules=["lock"], words="Mute it.", by="user",
                     project=self.project(), revision=self.vegas.revision())

    def test_blank_words_and_a_stale_revision_are_refused(self):
        self.bind(self.declare([LOCK])["id"])
        steps = [{"action": "edit_event", "event_id": "10", "mute": True}]
        with self.assertRaisesRegex(ToolError, "not blank"):
            self.act("exception", steps=steps, rules=["lock"], words="   ", by="user", project=self.project(), revision=self.vegas.revision())
        with self.assertRaisesRegex(ToolError, "changed since"):
            self.act("exception", steps=steps, rules=["lock"], words="Mute it.", by="user", project=self.project(), revision="0" * 16)

    def test_an_unreadable_record_refuses_protected_writes_and_keeps_the_file(self):
        self.record_path().write_text("{not json", encoding="utf-8")
        before = self.record_path().read_bytes()
        with self.assertRaisesRegex(ToolError, "unreadable"):
            self.batch([{"action": "edit_event", "event_id": "10", "mute": True}])
        self.assertEqual(self.record_path().read_bytes(), before)
        self.assertEqual(self.bridge.call("vegas_get_project", {}, default_wait=0)["state"], "pending")

    def test_a_mode_outside_the_known_set_in_a_record_is_unreadable_and_never_unlocks(self):
        bad = {protection._key(self.project()): {"path": self.project(), "generation": "0" * 16, "workspace": "", "policy": "x", "enforcement": "advisory",
                                                 "rules": [{"id": "x", "mode": "always", "start_ticks": "0", "end_ticks": "10"}], "digests": {}, "exceptions": []}}
        write_json(self.record_path(), {"bindings": bad})
        with self.assertRaisesRegex(ToolError, "unreadable"):
            self.batch([{"action": "edit_event", "event_id": "10", "mute": True}])

    def test_a_one_use_exception_is_refused_for_another_project_with_the_same_revision_and_steps(self):
        self.bind(self.declare([LOCK])["id"])
        steps = [{"action": "edit_event", "event_id": "10", "mute": True}]
        exception = self.act("exception", steps=steps, rules=["lock"], words="Mute the first clip only.", by="user", project=self.project(),
                             revision=self.vegas.revision())
        other = {"steps": steps, "expected_revision": self.vegas.revision(), "protection_exception": exception["exception"]}
        with self.assertRaisesRegex(ToolError, "is refused"):
            self.bridge.call("vegas_batch", {**other, "project_token": "e" * 32}, default_wait=0)     # a project VEGAS opened later
        with self.assertRaisesRegex(ToolError, "is refused"):
            self.bridge.call("vegas_batch", other, default_wait=0)                                     # no project named at all
        self.assertFalse(self.record()["exceptions"][0]["used"])
        self.assertNotIn("batch", [action for action, _ in self.vegas.requests])
        self.assertEqual(self.done(self.batch(steps, protection_exception=exception["exception"]))["state"], "completed")   # the right project still may

    def stored_claims(self, doc_type):
        ws = Workspace(self.folder, self.bridge.home)
        return [ws.read(key, ws.index()[key])[0].get("claim") for key in self.documents(doc_type)]

    def test_a_user_claim_is_labelled_as_the_callers_claim_in_the_rule_the_decision_and_the_exception(self):
        declared = self.declare([{"id": "hook", "mode": "locked", "origin": "user", "start": 0, "end": 60, "words": "Keep the opening."}])
        self.assertIn("not verified", declared["rules"][0]["claim"])
        self.bind(declared["id"])
        exception = self.act("exception", steps=[{"action": "edit_event", "event_id": "10", "mute": True}], rules=["hook"], words="Mute it.",
                             by="user", project=self.project(), revision=self.vegas.revision())
        self.assertIn("not verified", exception["claim"])
        self.assertIn("not verified", self.stored_claims("protection_exception")[-1])
        self.act("release", rules=["hook"], words="Release the opening.", by="user", project=self.project(), expected_digests=self.digests())
        self.assertIn("not verified", self.stored_claims("protection_decision")[-1])
    def test_a_content_anchor_places_the_range_where_its_source_is_and_refuses_missing_or_repeated_ones(self):
        anchored = {"id": "anchor", "mode": "locked", "origin": "agent", "start": 0, "end": 60, "content": {"source": str(self.clip), "in": "1"}}
        self.bind(self.declare([anchored])["id"])
        self.assertEqual((self.record()["rules"][0]["start_ticks"], self.record()["rules"][0]["end_ticks"]), (str(TICK), str(3 * TICK)))   # 1 s to 3 s
        self.act("release", rules=["anchor"], words="Release it.", by="user", project=self.project(), expected_digests=self.digests())
        self.vegas.events["14"] = {"track": 1, "path": str(self.clip), "start": 20.0, "duration": 6.0, "offset": 0.0, "mute": False, "fade_in": 0.0,
                                   "fade_out": 0.0, "playback_rate": 1.0, "kind": "clip", "name": "clip"}
        with self.assertRaisesRegex(ToolError, "in 2 places"):
            self.bind(self.declare([anchored])["id"])
        missing = dict(anchored, content={"source": str(self.clip), "in": "50"})
        with self.assertRaisesRegex(ToolError, "not in the project"):
            self.bind(self.declare([missing])["id"])

    def test_a_reopened_or_changed_project_is_verified_before_any_write_and_divergence_is_reported(self):
        policy = self.declare([LOCK])["id"]
        self.bind(policy)
        status = self.act("status", project=self.project(), live=True)
        self.assertEqual((status["state"], status["enforcement"]), ("intact", "advisory"))
        expected = {rule["id"]: rule["digest"] for rule in status["rules"]}
        with self.assertRaisesRegex(ToolError, "bind again with its digests"):
            self.bind(policy)
        self.vegas.events["10"]["mute"] = True                 # a manual edit that no bridge write made
        status = self.act("status", project=self.project(), live=True)
        self.assertEqual((status["state"], status["rules"][0]["intact"]), ("violated", False))
        before = self.record_path().read_bytes()
        with self.assertRaisesRegex(ToolError, "Manual divergence: lock"):
            self.bind(policy, expected)
        self.assertEqual(self.record_path().read_bytes(), before)

    def test_releasing_some_rules_keeps_the_rest_and_releasing_all_lifts_the_refusal(self):
        self.bind(self.declare([LOCK, MID])["id"])
        partial = self.act("release", rules=["lock"], words="Release the opening lock.", by="user", project=self.project(), expected_digests=self.digests())
        self.assertEqual((partial["released"], partial["remaining"]), (["lock"], ["mid"]))
        self.act("release", rules=["mid"], words="Release it all.", by="user", project=self.project(), expected_digests=self.digests())
        self.assertEqual(self.stored(), {})
        self.assertEqual(self.done(self.batch([{"action": "edit_event", "event_id": "10", "mute": True}]))["state"], "completed")

    def test_an_amend_needs_the_users_words_and_a_policy_that_supersedes_the_bound_one(self):
        first = self.declare([LOCK])["id"]
        self.bind(first)
        expected = self.digests()
        unrelated = self.declare([MID])["id"]
        with self.assertRaisesRegex(ToolError, "must supersede"):
            self.act("amend", policy=unrelated, words="Narrow it.", by="user", project=self.project(), expected_digests=expected)
        superseding = self.declare([MID], supersedes=first)["id"]
        reply = self.act("amend", policy=superseding, words="Narrow it to the middle.", by="user", project=self.project(), expected_digests=expected)
        self.assertEqual(reply["enforcement"], "advisory")
        self.assertEqual(self.record()["policy"], superseding)
        self.assertEqual(len(self.documents("protection_decision")), 2)           # the bind and the amend, each with its authority
        with self.assertRaisesRegex(ToolError, "not blank"):
            self.act("release", rules=["mid"], words="  ", by="user", project=self.project(), expected_digests=self.digests())

    def test_an_advisory_range_changed_by_hand_is_released_and_amended_with_the_users_words(self):
        policy = self.declare([LOCK])["id"]
        self.bind(policy)
        self.vegas.events["10"]["mute"] = True                        # a manual edit no bridge write made
        expected = self.digests()                                     # the stored digests, as status reports them
        superseding = self.declare([LOCK], supersedes=policy)["id"]
        self.assertEqual(self.act("amend", policy=superseding, words="Yes, I muted it myself.", by="user", project=self.project(),
                                  expected_digests=expected)["enforcement"], "advisory")
        self.assertEqual(self.record()["policy"], superseding)
        released = self.act("release", rules=["lock"], words="Free the opening.", by="user", project=self.project(), expected_digests=self.digests())
        self.assertEqual((released["released"], released["remaining"]), (["lock"], []))
        self.assertEqual(self.stored(), {})

    def test_a_one_use_exception_is_given_back_when_its_request_is_not_written(self):
        self.bind(self.declare([LOCK])["id"])
        wire = [{"action": "edit_event", "params": {"event_id": "10", "mute": True}}]
        exception = self.act("exception", steps=[{"action": "edit_event", "event_id": "10", "mute": True}], rules=["lock"], words="Mute it.", by="user",
                             project=self.project(), revision=self.vegas.revision())
        self.assertEqual(protection.steps_sha256(wire), exception["steps_sha256"])
        params = {"steps": wire, "expected_revision": self.vegas.revision(), "project_token": TOKEN, "protection_exception": exception["exception"]}
        protection.guard(self.bridge, "batch", dict(params), {})                # passed: the exception is now used
        with self.assertRaisesRegex(ToolError, "is refused"):
            protection.guard(self.bridge, "batch", dict(params), {})
        self.assertTrue(protection.unclaim(self.bridge.home, exception["exception"]))   # the request was not written: give it back
        self.assertFalse(self.record()["exceptions"][0]["used"])
        protection.guard(self.bridge, "batch", dict(params), {})                # and it may be used once more
        protection.unclaim(self.bridge.home, exception["exception"])
        with patch("cutbridge.bridge.write_json", side_effect=OSError("disk full")), self.assertRaisesRegex(OSError, "disk full"):
            self.bridge.submit("batch", dict(params))
        self.assertFalse(self.record()["exceptions"][0]["used"])                # submit gives it back itself: nothing was queued


class EnforcedTests(ProtectionCase):
    """With a connector that checks edits itself, Python declares, asks, records, and never judges or refuses a write in its place."""

    def setUp(self):
        super().setUp()
        self.start_connector(capabilities=["protection", "detail2"])

    def sent(self, action):
        return [params for name, params in self.vegas.requests if name == action]

    def touched(self, *rules, axis="visual"):
        """The dry run of the next batch reaches these rules."""
        found = [{"rule": rule, "mode": "locked", "step": 0, "axis": axis, "event_id": "10", "message": "reached"} for rule in rules]
        self.vegas.policy = {"state": "enforced", "eligible": not rules, "count": len(found), "rules": sorted(rules), "violations": found}

    def test_bind_tells_the_connector_and_records_its_digests_without_an_advisory_record(self):
        self.vegas.project_path = None                                          # never saved: the connector keeps it for the session
        reply = self.act("bind", policy=self.declare([LOCK])["id"])
        bind = self.sent("bind_protection")[0]
        self.assertEqual((bind["rules"][0]["start"], bind["rules"][0]["end"], bind["replace"]), (0.0, 6.0, True))
        self.assertRegex(bind["generation"], "^[0-9a-f]{16}$")
        self.assertNotIn("digests", bind)
        self.assertEqual((reply["enforcement"], reply["persisted"], reply["rules"][0]["digest"]), ("enforced", False, "c" * 16))
        self.assertEqual(self.stored(), {})
        status = self.act("status")
        self.assertEqual((status["state"], status["enforcement"], status["rules"][0]["intact"]), ("enforced", "enforced", True))
        self.assertIsNotNone(status["bound_policy"])

    def test_a_write_goes_to_the_connector_with_the_facts_of_new_files(self):
        self.bind(self.declare([LOCK])["id"])
        self.wait_for_heartbeat(lambda status: protection._beat(status).get("state") == "enforced")
        with patch.object(Bridge, "_media_facts", return_value=[{"path": str(self.clip), "video": {"seconds": 6.0}}]):
            self.done(self.batch([{"action": "edit_event", "event_id": "10", "mute": True}]))
        self.assertEqual(self.sent("batch")[-1]["media"], [{"path": str(self.clip), "video": {"seconds": 6.0}}])
        self.act("release", words="Release it.", by="user")
        self.wait_for_heartbeat(lambda status: protection._beat(status).get("state") == "none")
        self.done(self.batch([{"action": "edit_event", "event_id": "10", "mute": False}]))
        self.assertNotIn("media", self.sent("batch")[-1])                         # nothing protected: the request is the one 1.4 sent

    def test_an_exception_is_added_without_sending_the_rules_and_travels_with_its_batch(self):
        self.bind(self.declare([LOCK, MID])["id"])
        steps = [{"action": "edit_event", "event_id": "10", "mute": True}]
        ask = dict(steps=steps, words="Mute it.", by="user", revision=self.vegas.revision())
        self.touched("lock", "mid")
        with self.assertRaisesRegex(ToolError, "also reach mid"):
            self.act("exception", rules=["lock"], **ask)
        self.touched("lock", axis="unknown")
        with self.assertRaisesRegex(ToolError, "cannot be described"):
            self.act("exception", rules=["lock"], **ask)
        self.touched()
        with self.assertRaisesRegex(ToolError, "no exception is needed"):
            self.act("exception", rules=["lock"], **ask)
        self.assertEqual(len(self.sent("bind_protection")), 1)
        self.touched("lock")
        made = self.act("exception", rules=["lock"], **ask)
        told = self.sent("bind_protection")[-1]
        self.assertNotIn("rules", told)
        self.assertEqual(told["exceptions"], [{"id": made["exception"], "rules": ["lock"], "steps_sha256": made["steps_sha256"]}])
        self.done(self.batch(steps, protection_exception=made["exception"]))
        batch = self.sent("batch")[-1]
        self.assertEqual((batch["protection_exception"], protection.steps_sha256(batch["steps"])), (made["exception"], made["steps_sha256"]))   # hashed as sent
        with self.assertRaisesRegex(ToolError, "batch of one step"):
            self.bridge.submit("edit_event", {"event_id": "10", "mute": True, "protection_exception": made["exception"]})

    def test_a_plan_finds_its_protection_after_an_exception_and_under_another_name_and_sends_its_generation(self):
        from cutbridge import edit_plan
        from cutbridge.editorial import Call
        policy = self.declare([LOCK])["id"]
        self.bind(policy)
        call = Call(self.bridge, "cutbridge_edit_plan", {"action": "preview", "workspace": str(self.folder)}, {"agent": "test"}, 10)
        project = lambda: {"project_token": TOKEN, "revision": self.vegas.revision(), "project_path": self.vegas.project_path}
        need = lambda: edit_plan._required_protection(call, {"protections": [policy, "lock"]}, project())["expected_protection"]
        first = need()
        self.assertEqual(first, self.sent("bind_protection")[-1]["generation"])
        self.touched("lock")
        self.act("exception", rules=["lock"], steps=[{"action": "edit_event", "event_id": "10", "mute": True}], words="Mute it.", by="user", revision=self.vegas.revision())
        second = need()                                                         # the exception changed the generation, not the policy
        self.assertEqual((second, second == first), (self.sent("bind_protection")[-1]["generation"], False))
        self.vegas.project_path = str(self.folder / "other name.veg")            # saved under another name: the connector keeps the binding
        self.assertEqual((need(), self.act("status")["bound_policy"]), (second, policy))
        self.touched()
        self.done(self.batch([{"action": "edit_event", "event_id": "10", "mute": True}], expected_protection=second))
        self.assertEqual(self.sent("batch")[-1]["expected_protection"], second)
        with self.assertRaisesRegex(ToolError, "Missing protection: absent"):
            edit_plan._required_protection(call, {"protections": ["absent"]}, project())

    def test_a_range_changed_by_hand_is_accepted_only_by_amend_with_the_users_words(self):
        policy = self.declare([LOCK])["id"]
        self.bind(policy)
        self.vegas.changed = {"lock"}
        self.assertEqual(self.act("status")["state"], "violated")
        with self.assertRaisesRegex(ToolError, "changed since they were bound.*amend"):
            self.bind(policy)
        with self.assertRaisesRegex(ToolError, "amend"):
            self.bind(policy, {"lock": "d" * 16})
        self.assertEqual(len(self.sent("bind_protection")), 1)
        with self.assertRaisesRegex(ToolError, "not blank"):
            self.act("amend", policy=policy, words=" ", by="user", expected_digests={"lock": "d" * 16})
        self.act("amend", policy=policy, words="Yes, I muted it myself.", by="user", expected_digests={"lock": "d" * 16})
        self.assertEqual(self.sent("bind_protection")[-1]["digests"], {"lock": "d" * 16})

    def test_the_command_line_and_the_server_say_the_same_of_a_range_before_and_after_a_change_by_hand(self):
        from cutbridge import panel
        from cutbridge.editorial import Call
        self.bind(self.declare([LOCK])["id"])
        request = {"action": "status", "workspace": self.ws, "request": {}}
        for changed, state, intact in ((set(), "enforced", True), ({"lock"}, "violated", False)):
            with self.subTest(state=state):
                self.vegas.changed = changed
                shell = subprocess.run([sys.executable, "-m", "cutbridge", "--home", str(self.bridge.home), "--call", "cutbridge_protect", "--arguments", json.dumps(request), "--wait"],
                                       capture_output=True, encoding="utf-8", cwd=Path(__file__).resolve().parents[1], timeout=60)
                told, own = json.loads(shell.stdout), self.bridge.call("cutbridge_protect", request, default_wait=5)
                self.assertEqual((told["state"], told["rules"][0]["intact"]), (state, intact), shell.stderr)
                self.assertEqual({key: told[key] for key in ("state", "enforcement", "rules")}, {key: own[key] for key in ("state", "enforcement", "rules")})
        view = panel.snapshot(Call(self.bridge, "cutbridge_protect", request, {"agent": "cli"}, 0.0))["protection"]
        self.assertIn("enforced", json.dumps(view))                             # the sheet shows the recorded decision and takes the live state from the connector

    def test_the_connectors_refusal_is_told_and_nothing_is_recorded(self):
        self.vegas.refuse = "Rule lock: track 9 does not exist. Nothing was bound."
        with self.assertRaisesRegex(ToolError, "track 9 does not exist"):
            self.bind(self.declare([LOCK])["id"])
        self.assertEqual(self.documents("protection_decision"), [])

    def test_release_names_rules_only_and_another_workspace_cannot_replace_a_binding(self):
        self.bind(self.declare([LOCK, MID])["id"])
        reply = self.act("release", rules=["lock"], words="Free the opening.", by="user")
        self.assertEqual((reply["released"], reply["remaining"], reply["enforcement"]), (["lock"], ["mid"], "enforced"))
        self.assertEqual((self.sent("bind_protection")[-1]["release"], "rules" in self.sent("bind_protection")[-1]), (["lock"], False))
        self.vegas.workspace = "0" * 16
        with self.assertRaisesRegex(ToolError, "another workspace"):
            self.bind(self.declare([LOCK])["id"])
        self.vegas.workspace = None
        with self.assertRaisesRegex(ToolError, "Another project is open"):
            self.act("bind", policy=self.declare([LOCK])["id"], project=str(self.edit / "other.veg"))

    def test_content_that_moved_is_bound_again_by_what_it_holds_not_by_its_old_place(self):
        content = {"id": "shot", "mode": "content_locked", "origin": "agent", "start": 180, "end": 300}       # 6 to 10 s: event 11
        policy = self.declare([content])["id"]
        self.bind(policy)
        self.assertNotIn("event_ids", self.sent("bind_protection")[0]["rules"][0])
        moved = self.vegas.events.pop("11")
        self.vegas.events["71"] = {**moved, "start": 30.0}                       # another place, and another ID as after a reopen
        self.bind(policy)
        self.assertEqual(self.sent("bind_protection")[-1]["rules"][0]["event_ids"], ["71"])
        self.vegas.events["72"] = {**moved, "start": 50.0}
        with self.assertRaisesRegex(ToolError, "in 2 places"):
            self.bind(policy)
        del self.vegas.events["72"], self.vegas.events["71"]
        with self.assertRaisesRegex(ToolError, "no longer on the timeline as it was bound"):
            self.bind(policy)

    def test_live_impact_is_the_connectors_own_verdict(self):
        self.bind(self.declare([LOCK])["id"])
        self.touched("lock")
        reply = self.act("impact", steps=[{"action": "edit_event", "event_id": "13", "mute": True}], live=True)   # the estimate alone would let it pass
        self.assertEqual((reply["eligible"], reply["rules"], reply["count"], reply["enforcement"]), (False, ["lock"], 1, "enforced"))
        self.assertNotIn("batch", self.vegas.sent)

    def test_a_binding_made_when_the_connector_could_not_enforce_is_not_forgotten_after_an_upgrade(self):
        self.start_connector()                                                   # an older connector
        policy = self.declare([LOCK])["id"]
        self.assertEqual(self.bind(policy)["enforcement"], "advisory")
        self.start_connector(capabilities=["protection"])
        self.wait_for_heartbeat(lambda status: protection._beat(status).get("project") == self.project())
        with self.assertRaisesRegex(ToolError, "Bind the policy again"):
            self.batch([{"action": "edit_event", "event_id": "10", "mute": True}])
        self.bind(policy)
        self.assertEqual(self.stored(), {})
        self.wait_for_heartbeat(lambda status: protection._beat(status).get("state") == "enforced")
        self.assertEqual(self.done(self.batch([{"action": "edit_event", "event_id": "10", "mute": True}]))["state"], "completed")


class VersionTests(unittest.TestCase):
    def test_a_policy_in_a_newer_format_is_refused_and_unlocks_nothing(self):
        class Call:
            def document(self, doc_id, doc_type):
                return {"cutbridge_doc": {"type": "protection", "version": 2}, "rules": []}, {}
        with self.assertRaisesRegex(ToolError, "newer"):
            protection._policy(Call(), "0123456789abcdef")


class DigestTests(unittest.TestCase):
    def snapshot(self):
        return {"tracks": [{"index": 0, "type": "video", "mute": False, "volume": None, "envelope": None, "adjustment": False},
                           {"index": 1, "type": "audio", "mute": False, "volume": 0.0, "envelope": None, "adjustment": False}],
                "rows": [snapshot_row(10, 0, "video", 0, 6, path="/a.mp4"), snapshot_row(12, 1, "audio", 0, 6, path="/m.wav")]}

    def scope(self, mode, end=10):
        return protection.Scope("s", mode, 0, end * TICK, None, None, None)

    def test_a_digest_moves_only_with_the_axes_its_mode_protects(self):
        base = self.snapshot()
        muted = self.snapshot()
        muted["rows"][0]["mute"] = True
        self.assertEqual(protection.digest(base, self.scope("timing_locked")), protection.digest(muted, self.scope("timing_locked")))    # a mute is not timing
        self.assertNotEqual(protection.digest(base, self.scope("locked")), protection.digest(muted, self.scope("locked")))                 # locked covers the picture
        moved = self.snapshot()
        moved["rows"][0]["start"] = TICK
        self.assertNotEqual(protection.digest(base, self.scope("timing_locked")), protection.digest(moved, self.scope("timing_locked")))
        gained = self.snapshot()
        gained["rows"][1]["gain"] = -6.0
        self.assertEqual(protection.digest(base, self.scope("visual_locked")), protection.digest(gained, self.scope("visual_locked")))
        self.assertNotEqual(protection.digest(base, self.scope("audio_locked")), protection.digest(gained, self.scope("audio_locked")))

    def test_a_range_that_only_touches_an_event_at_its_edge_does_not_include_it(self):
        snap = self.snapshot()
        edge = protection.Scope("e", "locked", 6 * TICK, 9 * TICK, None, None, None)   # the clip ends at 6 s: no overlap
        self.assertEqual(protection.digest(snap, edge), protection.digest({**snap, "rows": []}, edge))


class ScopeHelperTests(unittest.TestCase):
    def test_a_scope_writes_its_ticks_tracks_and_events_as_the_connector_reads_them(self):
        scope = protection.Scope("r", "audio_locked", 5 * TICK, 9 * TICK, frozenset({3, 1}), frozenset({"12"}), "label")
        rule = protection._wire_rule(scope)
        self.assertEqual((rule["start"], rule["end"], rule["track_indices"], rule["event_ids"]), (5.0, 9.0, [1, 3], ["12"]))

    def test_a_ripple_span_starts_at_its_start_and_is_open_ended(self):
        change = protection._reach({"action": "ripple", "params": {"start": 4.0, "close_gap": True}}, {"rows": [], "tracks": []}, {}, {})[0]
        self.assertEqual(change.span, (4 * TICK, protection.INF))


class ProtectionAnswersTests(ProtectionCase):
    """J8 and J5: status and impact answer without a workspace or an open project, and both say what every protected edit must carry."""

    def protect(self, action, **request):
        return self.bridge.call("cutbridge_protect", {"action": action, "request": request}, default_wait=0)

    def test_status_answers_without_a_workspace_and_says_what_edits_need(self):
        status = self.protect("status")
        self.assertEqual((status["state"], status["enforcement"], status["policy"]), ("none", "none", None))
        self.assertIn("project_token and expected_revision", status["writes"])

    def test_impact_answers_without_a_workspace_on_a_stored_or_read_timeline_only(self):
        steps = [{"action": "edit_event", "event_id": "10", "mute": True}]
        with self.assertRaises(ToolError) as caught:
            self.protect("impact", steps=steps)                      # no workspace, no snapshot, no live read: nothing is checked
        self.assertIn("Nothing was checked", str(caught.exception))
        for field, value in (("policy", PLAN), ("plan", PLAN), ("snapshot", PLAN)):
            with self.subTest(field=field), self.assertRaises(ToolError) as caught:
                self.protect("impact", steps=steps, **{field: value})  # read from the workspace: refused, never a crash
            self.assertIn("workspace", str(caught.exception))

    def test_impact_without_a_workspace_and_without_any_rule_says_so(self):
        with self.assertRaises(ToolError) as caught:
            self.protect("impact", steps=[{"action": "edit_event", "event_id": "10", "mute": True}], live=True)
        self.assertIn("No rules to check against", str(caught.exception))

    def test_status_and_impact_answer_with_no_project_open(self):
        self.vegas.project_path = None
        status = self.act("status", live=False)
        self.assertEqual((status["state"], status["writes"].startswith("every")), ("none", True))
        with self.assertRaises(ToolError):      # no project to read: a refusal that says so, never a traceback
            self.act("impact", steps=[{"action": "edit_event", "event_id": "10", "mute": True}], live=True)

    def test_impact_reply_states_the_edit_requirement_when_it_answers(self):
        policy = self.declare([LOCK])["id"]
        self.bind(policy)
        reply = self.act("impact", steps=[{"action": "edit_event", "event_id": "10", "mute": True}], project=self.project(), live=True)
        self.assertIn("project_token and expected_revision", reply["writes"])
        self.assertEqual(reply["enforcement"], "advisory")


if __name__ == "__main__":
    unittest.main()
