"""The review panel's read model, its six views and the typed answers (lots N1, N3 to N9). Real documents made through the modules' own actions;
temporary folders; no VEGAS, no media except the small scan fixture. The VEGAS heartbeat and job files are written as the connector would."""

import hashlib
import json
import os
import tempfile
import time
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from cutbridge import brief, direction, index, panel
from cutbridge.bridge import Bridge, read_json, timestamp, utc_now, write_json
from cutbridge.direction import Workspace
from cutbridge.editorial import Call
from cutbridge.schemas import ToolError

SECTIONS = {"overview", "media", "direction", "plan", "review", "activity", "next", "questions", "decisions_wanted", "project", "owner"}
VIEW_NAMES = ("overview", "media", "direction", "plan", "review", "activity")
PLAN = {"title": "Montage test", "purpose": "build", "timeline": {"rate": "30/1", "length": 60, "width": 1920, "height": 1080},
        "sources": [], "tracks": [{"key": "t1", "type": "video", "order": 0, "role": "titles"}],
        "items": [{"id": "title1", "kind": "title", "track": "t1", "start": 0, "frames": 60, "text": "Hello", "purpose": "title"}], "inputs": {}}


def clock(duration):
    video = {"stream": 0, "start": "0", "duration": str(duration), "rate": "25", "variable": False, "frames": None, "width": 320, "height": 180,
             "par": "1/1", "rotation": 0, "display_width": 320, "display_height": 180}
    return {"duration": str(duration), "start": "0", "video": video, "audio": [], "notes": []}


def shot(a, b, motion=0.2, flags=()):
    return {"kind": "shot", "start": a, "end": b, "stream": 0, "origin": "measured", "confidence": "high",
            "value": {"motion": motion, "motion_peak": motion, "detail": 2.0, "contrast": 30.0, "luma": 60.0, "luma_low": 10.0, "luma_high": 70.0,
                      "saturation": 20.0, "palette": None, "frames": int((b - a) * 25), "cadence_seconds": 0.04, "flags": list(flags)}}


def impact(at, strength=0.8):
    return {"kind": "transient", "start": at, "end": at + 0.005, "stream": 0, "origin": "measured", "confidence": "high",
            "value": {"band": "mid", "strength": strength, "window_strongest_db": -10.0}}


def report_page(audits=None):
    """A written report's page: the tag names the audits it shows (report.py); no tag predates the audit records."""
    tag = "" if audits is None else f'<meta name="cutbridge-audits" content="{",".join(audits)}">'
    return f"<!doctype html><html><head>{tag}</head><body></body></html>"


def rows_of(state, view):
    return state["views"][view]


def texts(state, view):
    return [row.get("text", "") for row in rows_of(state, view)]


class PanelTests(unittest.TestCase):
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
        self.folder.parent.mkdir()
        self.bridge.call("cutbridge_direction", {"action": "init", "workspace": str(self.folder)})
        self.ws = Workspace(self.folder, self.bridge.home)
        self.state_path = self.bridge.home / "panel" / "state.json"
        self.decisions_folder = self.bridge.home / "panel" / "decisions"
        self.decisions_folder.mkdir(parents=True)
        # The window lists the files it wrote in its heartbeat. Here every file of the folder is one of them; ForgedAnswerTests uses a real heartbeat.
        self.wrote = patch.object(panel, "_window_wrote", side_effect=lambda bridge: {hashlib.sha256(path.read_bytes()).hexdigest() for path in self.decisions_folder.glob("*.json")})
        self.wrote.start()
        self.addCleanup(self.wrote.stop)

    def call(self):
        return Call(self.bridge, "cutbridge_direction", {"action": "list", "workspace": str(self.folder)}, {"agent": "cli"}, 0.0)

    def store(self, text, **fields):
        draft, _ = brief.draft_brief(text)
        draft.update(fields)
        return self.bridge.call("cutbridge_brief", {"action": "store", "workspace": str(self.folder), "request": {"document": draft}})

    def publish(self):
        panel.publish(self.call())
        return self.state()

    def state(self):
        return read_json(self.state_path)

    def edit_state(self, **changes):
        """The published snapshot with some fields replaced: a case with another project revision, or no question."""
        state = self.state()
        state.update(changes)
        state["state_digest"] = panel.state_digest(state)
        write_json(self.state_path, state)
        return state

    def answer(self, state, kind="question", answer="accept", **changes):
        """Write one typed answer the way the connector does: once per decision, never replacing a file."""
        question = next(item for item in state["decisions_wanted"] if item["kind"] == kind)
        item = {"id": question["id"], "workspace": self.ws.id, "proposal": question["proposal"], "revision": "c" * 16,
                "state": state["state_digest"], "answer": answer, "utc": timestamp(utc_now()), **changes}
        self.decisions_folder.mkdir(parents=True, exist_ok=True)
        write_json(self.decisions_folder / f"{question['id']}.json", item, replace=False)
        return item

    def clear_answers(self):
        self.decisions_folder.mkdir(parents=True, exist_ok=True)
        for path in self.decisions_folder.glob("*.json"):
            path.unlink()

    def write_answer(self, state, item, answer):
        """One typed answer to one decision of a snapshot, as the connector writes it."""
        write_json(self.decisions_folder / f"{item['id']}.json", {"id": item["id"], "workspace": self.ws.id, "proposal": item["proposal"], "revision": "c" * 16,
                                                                 "state": state["state_digest"], "answer": answer, "utc": timestamp(utc_now())}, replace=False)

    def seed_moments(self):
        """One source with shots and strong impacts at 6 s and 24 s, written the way the index holds them (as test_highlights does)."""
        sha = hashlib.sha256(b"moments").hexdigest()
        sid = index.source_id(sha)
        observations = [shot(0, 6, motion=0.3), shot(6, 12, motion=9.0, flags=("shaky",)), shot(12, 18, motion=0.2), shot(18, 24, motion=0.3),
                        shot(24, 30, motion=9.0, flags=("shaky",)), impact(6.0), impact(24.0)]
        with index.open_index(self.ws, create=True) as idx, idx.write() as conn:
            conn.execute("INSERT INTO sources(id, sha256, bytes, duration, clock, replaced_by, hashed_utc) VALUES(?,?,?,?,?,NULL,?)",
                         (sid, sha, 1, "30", json.dumps(clock(30)), "2026-01-01T00:00:00Z"))
            conn.execute("INSERT INTO paths(path, source_id, bytes, mtime_ns, dev, ino, listed, origin, verified) VALUES(?,?,?,?,?,?,1,'scan',1)",
                     (str(self.root / "Media" / "moments.mov"), sid, 1, "0", 0, 1))
            for at, obs in enumerate(observations):
                index._insert_observation(conn, f"{sid}:{at}", sid, obs, "assembled", "test@1")

    def connected(self, state):
        """The project token and revision the connector reports, so an answer may be written."""
        return self.edit_state(project={"token": "b" * 32, "revision": "c" * 16})

    def answers(self):
        return self.bridge.call("cutbridge_project_context", {"action": "answers", "workspace": str(self.folder)})

    def stored_answers(self):
        return sorted(item["decision"] for item in (read_json(self.ws.documents / f"{doc_id}.json") for doc_id, info in self.ws.index().items()
                                                    if info.get("type") == "panel_answer"))

    def store_plan_with_preview(self, verdict="ready", forecast=None, plan=PLAN):
        self.bridge.call("cutbridge_edit_plan", {"action": "store", "workspace": str(self.folder), "request": {"plan": plan}})
        return self.preview_unit(verdict, forecast)

    def preview_unit(self, verdict="ready", forecast=None):
        """One more forecast of the first unit of the newest plan, as edit_plan preview stores it."""
        call = self.call()
        plan_id, plan = call.latest("edit_plan")
        from cutbridge import edit_plan
        root = edit_plan._lineage(self.ws, plan_id)
        unit = edit_plan._lineage_units(self.ws, root, plan)[0]
        call.put("preview", {"plan": plan_id, "unit": 0, "units": 1, "steps_sha256": unit["steps_sha256"], "preview_id": "a" * 32,
                             "project_token": "b" * 32, "revision": "c" * 16, "verdict": verdict, "steps": len(unit["steps"]),
                             "forecast": forecast or {"issues_total": 0, "events": {"created": 1}}})
        return plan_id

    def test_a_workspace_change_publishes_a_versioned_bounded_snapshot_without_the_full_path(self):
        self.store("Trailer de 45 s. Il faut la musique.")
        state = self.state()
        self.assertEqual((state["v"], state["workspace"]["id"], state["workspace"]["name"]), (1, self.ws.id, "direction"))
        self.assertNotIn(str(self.root), json.dumps(state))
        self.assertLess(self.state_path.stat().st_size, panel.MAX_BYTES)
        self.assertGreaterEqual(state["generation"], 2)
        self.assertTrue(SECTIONS <= set(state))
        self.assertEqual(set(state["views"]), set(VIEW_NAMES))

    def test_each_question_has_a_stable_decision_id_and_a_proposal_tied_to_its_text(self):
        self.store("Vlog de 30 secondes.")
        first = self.state()["decisions_wanted"]
        self.assertTrue(first, "a brief with an open topic must ask at least one question")
        for item in first:
            self.assertRegex(item["id"], r"^dec_[0-9a-f]{12}$")
            self.assertRegex(item["proposal"], r"^[0-9a-f]{16}$")
            self.assertEqual(item["options"], ["accept", "refuse", "defer"])
        self.publish()
        self.assertEqual(self.state()["decisions_wanted"], first)

    def test_a_failing_publish_never_fails_the_store_and_keeps_the_previous_state(self):
        first = self.store("Vlog.")["id"]
        before = self.state()
        with patch("cutbridge.panel.write_json", side_effect=OSError("disk full")):
            reply = self.store("Trailer de 45 s.", supersedes=first)     # a live brief is replaced only by a superseding one
        self.assertIn("id", reply)
        self.assertEqual(self.state(), before)

    def test_the_connector_reads_states_up_to_the_writers_size_limit(self):
        source = (Path(__file__).resolve().parents[1] / "vegas" / "PanelState.cs").read_text(encoding="utf-8")
        self.assertIn(f"MaxBytes = {panel.MAX_BYTES // 1024} * 1024;", source)

    def test_the_heartbeat_republishes_only_when_the_journal_moved_or_the_state_is_old(self):
        first = self.store("Vlog.")["id"]
        self.assertIsNotNone(panel.refresh_due())            # first look at this workspace: its stamp is new
        self.assertIsNone(panel.refresh_due())               # nothing moved and the state is fresh: no write
        path = self.bridge.home / "panel" / "state.json"
        os.utime(path, (time.time() - 2 * panel.FRESH_SECONDS, time.time() - 2 * panel.FRESH_SECONDS))
        self.assertIsNotNone(panel.refresh_due())            # older than FRESH_SECONDS: republished before the connector calls it stale
        self.store("Trailer de 45 s.", supersedes=first)     # a new journal entry
        self.assertIsNotNone(panel.refresh_due())

    def test_the_heartbeat_does_not_republish_a_workspace_another_process_replaced(self):
        other = self.root / "edit" / "other"
        other.mkdir()
        self.bridge.call("cutbridge_direction", {"action": "init", "workspace": str(other)})
        other_call = Call(self.bridge, "cutbridge_direction", {"action": "list", "workspace": str(other)}, {"agent": "cli"}, 0.0)
        panel.LIVE.clear()
        self.store("Vlog.")                                   # this process's last workspace: published and remembered
        written = self.state_path.stat().st_mtime
        panel.publish(other_call)                             # another process (the CLI) publishes its workspace
        os.utime(self.state_path, (written + 5, written + 5))
        self.assertIsNone(panel.refresh_due())
        self.assertEqual(read_json(self.state_path)["workspace"]["id"], other_call.ws.id)

    def test_a_queued_request_past_its_time_limit_is_shown_as_expired(self):
        job, now = "e" * 32, utc_now()
        (self.bridge.home / "requests").mkdir(parents=True, exist_ok=True)
        write_json(self.bridge.home / "requests" / f"{job}.json", {"id": job, "action": "render", "created_utc": timestamp(now - timedelta(seconds=600)),
                                                                   "expires_utc": timestamp(now - timedelta(seconds=480))}, replace=False)
        self.assertEqual([(item["job_id"], item["state"]) for item in panel._queued(self.bridge.home)], [(job, "expired")])

    def test_each_decision_kind_keeps_its_own_cap_and_the_count_left_out(self):
        from unittest.mock import MagicMock
        call = MagicMock()
        (self.root / "index").mkdir()
        call.ws.folder = self.root
        questions = [{"topic": f"t{n}", "question": f"Q{n}?", "default": "yes"} for n in range(11)]
        def units(kind, count):
            return [{"id": f"dec_{n:012x}", "kind": kind, "target": f"{kind}{n}", "question": "?", "proposal": "p" * 16} for n in range(count)]
        with patch.object(panel, "_open_questions", return_value=questions), patch.object(panel, "_picks", return_value=units("pick", 3)), \
                patch.object(panel, "_plan_units", return_value=units("plan_unit", 8)), patch.object(panel, "_repairs", return_value=units("repair", 2)):
            kept, left_out = panel._wanted(call, "vlog", {}, panel._asked(call, "vlog", {}))
        counts = {kind: sum(1 for item in kept if item["kind"] == kind) for kind in panel.WANTED}
        self.assertEqual(counts, {"question": 8, "pick": 3, "plan_unit": 6, "repair": 2})
        self.assertEqual(left_out, {"question": 3, "plan_unit": 2})

    def test_user_words_are_bounded_and_paths_are_redacted(self):
        self.store("Vlog. " + "mot " * 400 + r"Voir D:\Media\secret clip.mp4 et \\server\share\x.")
        text = json.dumps(self.state(), ensure_ascii=False)
        self.assertNotIn("secret clip", text)
        self.assertNotIn("\\\\server", text)
        self.assertLessEqual(len(self.state()["direction"]["request"]), 603)

    def test_without_a_snapshot_or_with_a_foreign_one_nothing_is_accepted(self):
        self.assertEqual(panel.decisions(self.bridge, self.ws), {"accepted": [], "refused": [], "state": "absent"})
        self.store("Vlog.")
        self.edit_state(workspace={"id": "other_space", "name": "x"})
        self.assertEqual(panel.decisions(self.bridge, self.ws), {"accepted": [], "refused": [], "state": "another workspace"})

    def test_an_answer_to_the_current_question_and_revision_is_read_with_its_kind_and_not_applied(self):
        self.store("Vlog de 30 secondes.")
        state = self.connected(self.state())
        written = self.answer(state, answer="defer")
        found = panel.decisions(self.bridge, self.ws)
        self.assertEqual(found["refused"], [])
        self.assertEqual(found["accepted"], [{"id": written["id"], "kind": "question", "target": found["accepted"][0]["target"], "answer": "defer",
                                              "proposal": written["proposal"], "utc": written["utc"], "state": state["state_digest"]}])
        self.assertTrue((self.decisions_folder / f"{written['id']}.json").exists(), "reading an answer deletes nothing")

    def test_each_refusal_names_its_reason_and_the_file_stays_on_disk(self):
        self.store("Vlog de 30 secondes.")
        state = self.connected(self.state())
        question = state["decisions_wanted"][0]
        good = {"id": question["id"], "workspace": self.ws.id, "proposal": question["proposal"], "revision": "c" * 16, "state": state["state_digest"],
                "answer": "accept", "utc": timestamp(utc_now())}
        cases = {
            "proposal changed": {"proposal": "0" * 16},
            "revision changed": {"revision": "d" * 16},
            "state changed": {"state": "e" * 64},
            "unknown answer": {"answer": "yes"},
            "another workspace": {"workspace": "elsewhere"},
            "future": {"utc": timestamp(utc_now() + timedelta(hours=1))},
            "malformed": {"apply": True},
            "not pending": {"id": "dec_000000000000"},
        }
        for reason, change in cases.items():
            with self.subTest(reason=reason):
                self.clear_answers()
                item = {**good, **change}
                if reason == "not pending":
                    item["id"] = "dec_000000000000"
                write_json(self.decisions_folder / f"{item['id']}.json", item, replace=False)
                found = panel.decisions(self.bridge, self.ws)
                self.assertEqual(found["accepted"], [])
                self.assertIn(reason, found["refused"][0]["reason"])
                self.assertTrue((self.decisions_folder / f"{item['id']}.json").exists())

    def test_the_state_digest_follows_the_answerable_content_and_not_the_publication_time(self):
        self.store("Vlog de 30 secondes.")
        state = self.state()
        self.assertRegex(state["state_digest"], r"^[0-9a-f]{64}$")
        later = {**state, "generation": state["generation"] + 1, "published_utc": "2030-01-01T00:00:00.000Z", "views": {}}
        self.assertEqual(panel.state_digest(later), state["state_digest"])
        self.assertNotEqual(panel.state_digest({**state, "decisions_wanted": []}), state["state_digest"])
        self.assertNotEqual(panel.state_digest({**state, "direction": {"mode": "guided", "request": "autre", "source": "user"}}), state["state_digest"])

    def test_an_answer_given_for_a_state_that_has_since_changed_is_refused(self):
        self.store("Vlog de 30 secondes.")
        state = self.connected(self.state())
        self.answer(state)
        self.edit_state(direction={"mode": "guided", "request": "Autre demande.", "source": "user"})
        found = panel.decisions(self.bridge, self.ws)
        self.assertEqual(found["accepted"], [])
        self.assertIn("state changed", found["refused"][0]["reason"])

    def test_a_refused_answer_is_listed_with_its_reason_and_can_be_given_again(self):
        self.store("Vlog de 30 secondes.")
        state = self.connected(self.state())
        first = self.answer(state)
        changed = self.edit_state(direction={"mode": "guided", "request": "Autre demande.", "source": "user"})
        listed = panel._refused_answers(self.bridge.home, changed)
        self.assertEqual([(item["id"], "state changed" in item["reason"]) for item in listed], [(first["id"], True)])
        write_json(self.decisions_folder / f"{first['id']}.2.json", {**first, "state": changed["state_digest"], "utc": timestamp(utc_now())}, replace=False)
        found = panel.decisions(self.bridge, self.ws)
        self.assertEqual([item["id"] for item in found["accepted"]], [first["id"]])
        self.assertEqual([item["file"] for item in found["refused"]], [f"{first['id']}.json"])

    def test_a_state_whose_stored_digest_does_not_describe_its_content_is_malformed(self):
        self.store("Vlog de 30 secondes.")
        state = self.connected(self.state())
        self.answer(state)
        state["direction"] = {"mode": "guided", "request": "Edited by hand.", "source": "user"}
        write_json(self.state_path, state)
        found = panel.decisions(self.bridge, self.ws)
        self.assertEqual((found["state"], found["accepted"]), ("malformed", []))

    def test_unreadable_and_unnamed_answers_are_refused_as_unreadable_or_malformed(self):
        self.store("Vlog de 30 secondes.")
        self.connected(self.state())
        self.clear_answers()
        self.decisions_folder.mkdir(parents=True, exist_ok=True)
        (self.decisions_folder / "dec_ffffffffffff.json").write_text("{not json", encoding="utf-8")
        (self.decisions_folder / "dec_aaaaaaaaaaaa.json").write_text("{}", encoding="utf-8")
        found = panel.decisions(self.bridge, self.ws)
        self.assertEqual(found["accepted"], [])
        reasons = {item["file"]: item["reason"] for item in found["refused"]}
        self.assertEqual(reasons["dec_ffffffffffff.json"], "unreadable")
        self.assertEqual(reasons["dec_aaaaaaaaaaaa.json"], "malformed")

    def test_no_revision_recorded_refuses_every_answer(self):
        self.store("Vlog de 30 secondes.")
        state = self.edit_state(project={"token": None, "revision": None})
        self.answer(state)
        found = panel.decisions(self.bridge, self.ws)
        self.assertIn("no project revision", found["refused"][0]["reason"])

    def test_an_answer_is_refused_once_the_question_is_no_longer_asked(self):
        self.store("Vlog de 30 secondes.")
        state = self.connected(self.state())
        self.answer(state)
        self.edit_state(decisions_wanted=[])
        found = panel.decisions(self.bridge, self.ws)
        self.assertEqual(found["accepted"], [])
        self.assertIn("not pending", found["refused"][0]["reason"])

    def test_a_second_answer_to_the_same_decision_is_refused_by_the_writer(self):
        self.store("Vlog de 30 secondes.")
        state = self.connected(self.state())
        self.answer(state)
        with self.assertRaises(FileExistsError):
            self.answer(state, answer="refuse")
        self.assertEqual(read_json(self.decisions_folder / f"{state['decisions_wanted'][0]['id']}.json")["answer"], "accept")

    def test_two_questions_on_one_topic_get_two_decision_ids_and_an_equal_pair_is_listed_once(self):
        found = panel._questions([{"topic": "duration", "question": "A ?"}, {"topic": "duration", "question": "B ?"},
                                  {"topic": "duration", "question": "A ?"}], "ws")
        self.assertEqual(len({item["id"] for item in found}), 2, "a second question on the same topic must not answer for the first")
        self.assertEqual([item["question"] for item in found], ["A ?", "B ?"])

    def test_old_answers_never_push_the_current_answer_out_of_the_read_window(self):
        self.store("Vlog de 30 secondes.")
        state = self.connected(self.state())
        self.decisions_folder.mkdir(parents=True, exist_ok=True)
        for number in range(panel.MAX_DECISIONS + 6):
            old = {"id": f"dec_{number:012x}", "workspace": self.ws.id, "proposal": "0" * 16, "revision": "c" * 16, "answer": "accept", "utc": timestamp(utc_now())}
            write_json(self.decisions_folder / f"{old['id']}.json", old, replace=False)
        written = self.answer(state)
        found = panel.decisions(self.bridge, self.ws)
        self.assertEqual([item["id"] for item in found["accepted"]], [written["id"]])
        self.assertEqual(found["not_read"], 7, "71 files, 64 read: the current answer is among the 64")

    def test_an_unreadable_digest_is_shown_as_unknown_never_as_safe(self):
        self.store("Vlog de 30 secondes.")
        with patch("cutbridge.panel._recorded", return_value={"error": "journal unreadable"}):
            panel.publish(self.call())
        state = self.state()
        self.assertEqual(state["digest"], "unavailable")
        self.assertEqual({state[key]["state"] for key in ("plan", "review", "jobs", "protection")}, {"unknown"})
        self.assertIsNone(state["overview"]["urgent"])
        self.assertEqual(state["next"]["why"], "unknown")
        self.assertEqual(state["next"]["who"], "none")
        self.assertTrue(any(row.get("tag") == "unknown" for row in rows_of(state, "overview")))

    def test_plan_and_review_are_absent_only_when_nothing_is_recorded(self):
        self.store("Vlog de 30 secondes.")
        state = self.state()
        self.assertEqual(state["digest"], "ok")
        self.assertEqual((state["plan"], state["review"]), ({"state": "absent"}, {"state": "absent"}))

    def test_without_a_selection_no_pick_is_asked_and_no_section_is_reported_unavailable(self):
        self.store("Vlog de 30 secondes.")
        state = self.publish()
        self.assertNotIn("pick", [item["kind"] for item in state["decisions_wanted"]])
        self.assertNotIn("picks", state["unavailable"])
        self.assertTrue(all(item["kind"] == "question" for item in state["decisions_wanted"]))

    def test_a_failing_snapshot_never_fails_the_caller(self):
        class Broken:
            def __getattr__(self, name):
                raise KeyError(name)
        with patch("cutbridge.panel.snapshot", side_effect=KeyError("view")):
            self.assertIsNone(panel.publish_quietly(Broken()))

    def test_a_view_whose_source_cannot_be_read_says_so_and_the_others_stay(self):
        self.store("Vlog de 30 secondes.")
        with patch("cutbridge.panel._media", side_effect=OSError("index locked")):
            state = self.publish()
        self.assertEqual(rows_of(state, "media")[0]["tag"], "unknown")
        self.assertIn("index locked", rows_of(state, "media")[0]["detail"])
        self.assertIn("Your words", texts(state, "direction"))

    # --- answers: recorded once, routed to the owner ---------------------------------------------------------------------------------

    def test_a_refused_question_is_recorded_and_changes_nothing_else(self):
        self.store("Vlog de 30 secondes.")
        state = self.connected(self.publish())
        brief_before = self.ws.index().copy()
        written = self.answer(state, answer="refuse")
        reply = self.answers()
        self.assertEqual([item["id"] for item in reply["accepted"]], [written["id"]])
        self.assertEqual(reply["routed"][0]["routed"], "none")
        self.assertEqual(self.stored_answers(), [written["id"]])
        self.assertEqual(set(self.ws.index()) - set(brief_before), {reply["routed"][0]["recorded"]}, "only the answer document is new")

    def test_an_accepted_question_is_routed_once_into_a_new_brief_version_and_not_twice(self):
        self.store("Vlog de 30 secondes.")
        state = self.connected(self.publish())
        question = next(item for item in state["decisions_wanted"] if item["target"] == "aspect")
        write_json(self.decisions_folder / f"{question['id']}.json", {"id": question["id"], "workspace": self.ws.id, "proposal": question["proposal"],
                                                                     "revision": "c" * 16, "state": state["state_digest"], "answer": "accept",
                                                                     "utc": timestamp(utc_now())}, replace=False)
        reply = self.answers()
        self.assertEqual(reply["routed"][0]["routed"], "brief store")
        brief_id = reply["routed"][0]["brief"]
        self.assertEqual(self.ws.index()[brief_id].get("type"), "brief")
        answer = [item for item in self.call().latest("brief")[1]["answers"] if item["question"] == "aspect"][0]
        self.assertIn("not the person's words", answer["text"])     # the click is the person's; the default text is CutBridge's proposal
        self.assertEqual(self.bridge.call("cutbridge_brief", {"action": "questions", "workspace": str(self.folder)})["answered"], ["aspect"])
        again = self.answers()
        self.assertEqual(again["routed"], [])
        self.assertEqual(len(self.stored_answers()), 1, "a second read records nothing new")

    def test_an_accepted_question_on_a_sealed_brief_is_routed_by_amend(self):
        self.store("Vlog de 30 secondes.")
        brief_id = next(doc_id for doc_id, info in self.ws.index().items() if info.get("type") == "brief")
        self.bridge.call("cutbridge_brief", {"action": "seal", "workspace": str(self.folder), "request": {"id": brief_id}})
        state = self.connected(self.publish())
        question = next(item for item in state["decisions_wanted"] if item["target"] == "aspect")
        write_json(self.decisions_folder / f"{question['id']}.json", {"id": question["id"], "workspace": self.ws.id, "proposal": question["proposal"],
                                                                     "revision": "c" * 16, "state": state["state_digest"], "answer": "accept",
                                                                     "utc": timestamp(utc_now())}, replace=False)
        reply = self.answers()
        self.assertEqual(reply["routed"][0]["routed"], "brief amend")
        self.assertEqual(self.ws.index()[reply["routed"][0]["brief"]]["supersedes"], brief_id)

    def test_a_question_that_a_click_cannot_settle_is_shown_for_the_chat_and_never_offered(self):
        self.store("Trailer de 30 secondes. Il faut la musique.")     # music rights: only the person's words close them
        state = self.connected(self.publish())
        self.assertNotIn("music_rights", [item["target"] for item in state["decisions_wanted"]])
        self.assertTrue(all(item["options"] for item in state["decisions_wanted"]))
        question = next(item for item in state["questions"] if item["target"] == "music_rights")
        row = next(item for item in rows_of(state, "direction") if item.get("text") == question["question"])
        self.assertIn("Answer it in chat", row["detail"])
        write_json(self.decisions_folder / f"{question['id']}.json", {"id": question["id"], "workspace": self.ws.id, "proposal": question["proposal"],
                                                                     "revision": "c" * 16, "state": state["state_digest"], "answer": "accept",
                                                                     "utc": timestamp(utc_now())}, replace=False)
        reply = self.answers()
        self.assertTrue(reply["refused"], reply)
        self.assertIn("not pending", reply["refused"][0]["reason"])
        with self.assertRaisesRegex(ToolError, "concerns rights: a default is not an answer"):      # an answer that got past that check still changes nothing
            panel.route(self.call(), {"id": question["id"], "kind": "question", "answer": "accept", "target": "music_rights"})
        self.assertEqual(self.stored_answers(), [])
        self.assertEqual(reply["routed"], [])
        self.assertEqual(self.stored_answers(), [])
        self.assertTrue(reply["refused"])

    def test_an_accepted_plan_unit_is_an_approval_to_cite_and_starts_nothing(self):
        self.store("Vlog de 30 secondes.")
        plan_id = self.store_plan_with_preview()
        state = self.connected(self.publish())
        self.assertIn("plan_unit", [item["kind"] for item in state["decisions_wanted"]])
        unit = next(item for item in state["decisions_wanted"] if item["kind"] == "plan_unit")
        self.assertTrue(unit["target"].endswith("#0"))
        self.clear_answers()
        write_json(self.decisions_folder / f"{unit['id']}.json", {"id": unit["id"], "workspace": self.ws.id, "proposal": unit["proposal"], "revision": "c" * 16,
                                                                 "state": state["state_digest"], "answer": "accept", "utc": timestamp(utc_now())}, replace=False)
        reply = self.answers()
        routed = reply["routed"][0]
        self.assertEqual(routed["routed"], "none")
        self.assertIn(unit["id"], routed["approval"])
        self.assertEqual(self.stored_answers(), [unit["id"]])
        # The snapshot rebuilt by the first record carries no project revision here, so a second read would refuse the file before
        # the recorded check: the read is patched to the same accepted answer, so only the recorded check is under test.
        same = {"id": unit["id"], "kind": "plan_unit", "target": unit["target"], "answer": "accept", "proposal": unit["proposal"], "state": state["state_digest"],
                "utc": timestamp(utc_now())}
        with patch("cutbridge.panel.decisions", return_value={"accepted": [same], "refused": [], "state": "present"}):
            again = self.answers()
        self.assertEqual(again["routed"], [])
        self.assertIn("already recorded", again["refused"][0]["reason"], again)
        self.assertEqual(self.stored_answers(), [unit["id"]])
        self.assertEqual([info for info in self.ws.index().values() if info.get("type") == "execution"], [], "nothing was submitted to VEGAS")
        self.assertIn(plan_id, json.dumps(self.ws.index()))

    def test_the_project_an_answer_is_bound_to_comes_from_the_work_itself(self):
        """No field of the state is written by hand here: a forecast or a batch records the project, and an answer given on that state counts."""
        self.store("Vlog de 30 secondes.")
        self.assertEqual(self.publish()["project"], {"token": None, "revision": None})
        plan_id = self.store_plan_with_preview()
        state = self.publish()
        self.assertEqual(state["project"], {"token": "b" * 32, "revision": "c" * 16})
        self.clear_answers()
        self.answer(state, kind="plan_unit")
        self.assertEqual([row["kind"] for row in self.answers()["accepted"]], ["plan_unit"])
        self.call().put("execution", {"plan": plan_id, "version": plan_id, "unit": 0, "units": 1, "steps_sha256": "d" * 64, "project_token": "b" * 32, "revision_before": "c" * 16,
                                      "authorized": {"by": "user", "text": "yes"}, "state": "completed", "revision_after": "e" * 16})
        self.assertEqual(self.publish()["project"], {"token": "b" * 32, "revision": "e" * 16})

    def test_later_leaves_a_decision_open_and_an_accepted_one_is_not_asked_again_until_its_proposal_changes(self):
        self.store("Vlog de 30 secondes.")
        self.store_plan_with_preview()
        unit = lambda state: next((item for item in state["decisions_wanted"] if item["kind"] == "plan_unit"), None)
        state = self.publish()
        self.clear_answers()
        self.answer(state, kind="plan_unit", answer="defer")
        self.assertEqual([(row["answer"], "recorded" in row) for row in self.answers()["routed"]], [("defer", False)])
        state = self.publish()
        asked = unit(state)
        self.assertEqual(self.stored_answers(), [])
        # The window writes a second answer beside the first: the person's last word counts, whatever the file names.
        write_json(self.decisions_folder / f"{asked['id']}.2.json", {"id": asked["id"], "workspace": self.ws.id, "proposal": asked["proposal"], "revision": "c" * 16,
                                                                     "state": state["state_digest"], "answer": "accept", "utc": timestamp(utc_now() + timedelta(seconds=1))}, replace=False)
        reply = self.answers()
        self.assertEqual([(row["answer"], "recorded" in row) for row in reply["routed"]], [("accept", True)])
        self.assertIn("replaced by a later answer", reply["refused"][0]["reason"])
        self.assertIsNone(unit(self.publish()), "an answered decision is not asked again")
        self.preview_unit(verdict="partial")                                    # a new forecast is a new proposal
        again = unit(self.publish())
        self.assertEqual((again["id"], again["proposal"] == asked["proposal"]), (asked["id"], False))

    def test_an_accepted_pick_pins_its_moment_and_a_refused_one_is_rejected_each_once(self):
        self.store("Vlog de 30 secondes.")
        self.seed_moments()
        self.bridge.call("cutbridge_highlights", {"action": "rank", "workspace": str(self.folder), "request": {"recipe": "gaming@1"}})
        state = self.connected(self.publish())
        picks = [item for item in state["decisions_wanted"] if item["kind"] == "pick"]
        self.assertGreaterEqual(len(picks), 2, texts(state, "media"))
        self.write_answer(state, picks[0], "accept")
        self.write_answer(state, picks[1], "refuse")
        reply = self.answers()
        self.assertEqual([item["routed"] for item in reply["routed"]], ["highlights decide", "highlights decide"], reply)
        self.assertEqual({(item["decision"], item["candidate"], item["marked"]) for item in reply["routed"]},      # which answer went where
                         {(picks[0]["id"], picks[0]["target"], "pin"), (picks[1]["id"], picks[1]["target"], "reject")})
        decisions = self.call().latest("selection")[1]["decisions"]
        self.assertEqual({(item["candidate"], item["decision"], item["by"]) for item in decisions},     # answers are read by file name, not in the order given
                         {(picks[0]["target"], "pin", "user"), (picks[1]["target"], "reject", "user")})
        self.assertEqual(len(self.stored_answers()), 2)
        self.assertEqual(self.answers()["routed"], [], "a second read routes and records nothing")
        self.assertEqual(len(self.call().latest("selection")[1]["decisions"]), 2)

    def test_answers_action_is_a_store_access_and_lists_nothing_it_did_not_record(self):
        from cutbridge import context
        self.assertEqual(context.ACTIONS["answers"].access, "store")
        self.store("Vlog de 30 secondes.")
        reply = self.answers()
        self.assertEqual((reply["accepted"], reply["routed"], reply["refused"]), ([], [], []))

    # --- the six views with real documents ------------------------------------------------------------------------------------------

    def test_the_review_view_counts_two_hundred_findings_across_pages_and_names_what_was_not_measured(self):
        self.store("Vlog de 30 secondes.")
        target = self.root / "out.mp4"
        target.write_bytes(b"x" * 100)
        status = target.stat()
        domain = direction.QUALITY_DOMAINS[0]
        numbered = [{"n": n, "domain": domain, "code": "gap", "severity": "warning", "certainty": "measured", "message": f"gap {n}", "source": "measure"}
                    for n in range(1, 201)]
        page = self.call().put("audit_page", {"audit_key": "0" * 24, "page": 2, "findings": numbered[150:]})["id"]
        self.call().put("audit", {"target": {"path": str(target), "bytes": status.st_size, "modified_ns": str(status.st_mtime_ns),
                                             "sha256": hashlib.sha256(target.read_bytes()).hexdigest()},
                                  "audit_key": "0" * 24, "verdict": "review", "scope": "render", "counts": {"findings": 200},
                                  "coverage": [{"check": "lip_sync", "domain": domain, "status": "human_required", "required": True, "detail": "a person watches"}],
                                  "findings": numbered[:150], "pages": [page]})
        state = self.publish()
        review = rows_of(state, "review")
        self.assertIn(f"{domain}: 200 finding(s)", texts(state, "review"))
        firsts = [row for row in review if row.get("text", "").startswith("#")]
        self.assertEqual(len(firsts), panel.FINDINGS)
        self.assertTrue(any(row.get("tag") == "human check" and "lip_sync" in row["text"] for row in review))
        self.assertLessEqual(self.state_path.stat().st_size, panel.MAX_BYTES)

    def test_an_unreadable_audit_page_is_counted_and_the_counts_say_so(self):
        self.store("Vlog de 30 secondes.")
        target = self.root / "out.mp4"
        target.write_bytes(b"x" * 100)
        status = target.stat()
        domain = direction.QUALITY_DOMAINS[0]
        numbered = [{"n": n, "domain": domain, "code": "gap", "severity": "warning", "certainty": "measured", "message": f"gap {n}", "source": "measure"}
                    for n in range(1, 201)]
        page = self.call().put("audit_page", {"audit_key": "0" * 24, "page": 2, "findings": numbered[150:]})["id"]
        self.call().put("audit", {"target": {"path": str(target), "bytes": status.st_size, "modified_ns": str(status.st_mtime_ns),
                                             "sha256": hashlib.sha256(target.read_bytes()).hexdigest()},
                                  "audit_key": "0" * 24, "verdict": "review", "scope": "render", "counts": {"findings": 200}, "coverage": [],
                                  "findings": numbered[:150], "pages": [page]})
        (self.ws.documents / f"{page}.json").write_text("changed by hand", encoding="utf-8")
        state = self.publish()
        self.assertIn("1 finding page(s) unreadable or not read: the counts below are incomplete", texts(state, "review"))

    def test_a_removed_evidence_file_shows_the_audit_missing_and_offers_no_report(self):
        self.store("Vlog de 30 secondes.")
        target = self.root / "clip.mp4"
        target.write_bytes(b"y" * 64)
        status = target.stat()
        self.call().put("audit", {"target": {"path": str(target), "bytes": status.st_size, "modified_ns": str(status.st_mtime_ns),
                                             "sha256": hashlib.sha256(target.read_bytes()).hexdigest()},
                                  "audit_key": "1" * 24, "verdict": "pass", "scope": "render", "counts": {}, "coverage": [], "findings": []})
        self.assertTrue(any(row.get("tag") == "current" for row in rows_of(self.publish(), "overview")))
        target.unlink()
        state = self.publish()
        self.assertTrue(any(row.get("tag") == "missing" and row.get("tone") == "bad" for row in rows_of(state, "overview")))
        report = self.folder / "reports" / "0001" / "report.html"
        report.parent.mkdir(parents=True)
        report.write_text(report_page([self.call().latest("audit")[0]]), encoding="utf-8")
        self.assertIn(str(report.resolve()), [row.get("open") for row in rows_of(self.publish(), "review")])
        report.unlink()
        self.assertFalse([row for row in rows_of(self.publish(), "review") if row.get("open")])

    def test_a_replaced_target_or_a_lost_evidence_page_makes_the_audit_historical_and_a_pass_keeps_its_human_check(self):
        self.store("Vlog de 30 secondes.")
        target = self.root / "out.mp4"
        target.write_bytes(b"x" * 100)
        status = target.stat()
        domain = direction.QUALITY_DOMAINS[0]
        finding = {"n": 1, "domain": domain, "code": "gap", "severity": "info", "certainty": "measured", "message": "one note", "source": "measure"}
        page = self.call().put("audit_page", {"audit_key": "0" * 24, "page": 1, "findings": [finding]})["id"]
        self.call().put("audit", {"target": {"path": str(target), "bytes": status.st_size, "modified_ns": str(status.st_mtime_ns),
                                             "sha256": hashlib.sha256(target.read_bytes()).hexdigest()},
                                  "audit_key": "0" * 24, "verdict": "pass", "scope": "render", "counts": {"findings": 1},
                                  "coverage": [{"check": "lip_sync", "domain": domain, "status": "human_required", "required": True, "detail": "a person watches"}],
                                  "findings": [finding], "pages": [page]})
        state = self.publish()
        self.assertFalse([row for row in rows_of(state, "review") if row.get("tag") == "historical"])
        self.assertTrue(any(row.get("tag") == "human check" and "lip_sync" in row["text"] for row in rows_of(state, "review")))
        target.write_bytes(b"y" * 120)
        state = self.publish()
        self.assertTrue(any(row.get("tag") == "historical" for row in rows_of(state, "review")), texts(state, "review"))
        self.assertTrue(any(row.get("tag") == "human check" and "lip_sync" in row["text"] for row in rows_of(state, "review")))

    def test_an_audit_whose_evidence_page_is_gone_is_historical_and_says_what_was_not_read(self):
        self.store("Vlog de 30 secondes.")
        target = self.root / "out.mp4"
        target.write_bytes(b"x" * 100)
        status = target.stat()
        self.call().put("audit", {"target": {"path": str(target), "bytes": status.st_size, "modified_ns": str(status.st_mtime_ns),
                                             "sha256": hashlib.sha256(target.read_bytes()).hexdigest()},
                                  "audit_key": "0" * 24, "verdict": "pass", "scope": "render", "counts": {"findings": 0}, "coverage": [],
                                  "findings": [{"n": 1, "domain": direction.QUALITY_DOMAINS[0], "code": "gap", "severity": "info", "certainty": "measured",
                                                "message": "one note", "source": "measure"}], "pages": ["e" * 32]})
        state = self.publish()
        self.assertTrue(any(row.get("tag") == "historical" for row in rows_of(state, "review")))
        self.assertIn("1 finding page(s) unreadable or not read: the counts below are incomplete", texts(state, "review"))

    def test_the_report_offered_is_the_one_written_for_the_audit_shown(self):
        # 0002 is newer but names another audit; 0001 names the shown one. A page without the audits tag predates it: never offered.
        self.store("Vlog de 30 secondes.")
        self.call().put("audit", {"target": {"path": str(self.root / "x.mp4"), "bytes": 0, "modified_ns": "0", "sha256": "0" * 64},
                                  "audit_key": "2" * 24, "verdict": "pass", "scope": "render", "counts": {}, "coverage": [], "findings": []})
        shown = self.call().latest("audit")[0]
        for number, names in (("0001", [shown]), ("0002", ["d" * 24]), ("0003", None)):
            folder = self.folder / "reports" / number
            folder.mkdir(parents=True)
            (folder / "report.html").write_text(report_page(names), encoding="utf-8")
        opened = [row.get("open") for row in rows_of(self.publish(), "review") if row.get("open")]
        self.assertEqual(opened, [str((self.folder / "reports" / "0001" / "report.html").resolve())])
        (self.folder / "reports" / "0001" / "report.html").unlink()
        state = self.publish()
        self.assertFalse([row for row in rows_of(state, "review") if row.get("open")])
        self.assertIn("No local report for the audit shown", texts(state, "review"))

    def test_held_and_lost_jobs_are_listed_from_the_connector_files_without_a_request(self):
        self.store("Vlog de 30 secondes.")
        job = "a" * 32
        write_json(self.bridge.home / "heartbeat.json", {"connector": "VEGAS", "updated_utc": timestamp(utc_now()), "state": "awaiting_approval", "job_id": job})
        state = self.publish()
        activity = texts(state, "activity")
        self.assertTrue(any(job[:8] in text and "held" in text for text in activity), activity)
        (self.bridge.home / "heartbeat.json").unlink()
        (self.bridge.home / "processing").mkdir(parents=True, exist_ok=True)
        write_json(self.bridge.home / "processing" / f"{'b' * 32}.json", {"id": "b" * 32, "kind": "edit"})
        state = self.publish()
        self.assertTrue(any("interrupted" in text for text in texts(state, "activity")))

    def test_a_running_analysis_is_shown_with_its_units_and_a_job_without_progress_is_not_called_running(self):
        self.store("Vlog de 30 secondes.")
        stalled = self.bridge.home / "responses" / f"{'c' * 32}.json"
        write_json(stalled, {"id": "c" * 32, "state": "running", "kind": "analysis", "task": "Index scan", "owner_pid": 2 ** 22 + 7,
                             "started_utc": timestamp(utc_now()), "expires_utc": timestamp(utc_now() + timedelta(hours=1)),
                             "progress": {"stage": "hash", "done": 120, "total": 500}})
        os.utime(stalled, (0, time.time() - 600))            # ten minutes without a change: its owner may be gone
        expired = self.bridge.home / "responses" / f"{'d' * 32}.json"
        write_json(expired, {"id": "d" * 32, "state": "running", "kind": "analysis", "task": "Index analysis", "owner_pid": 2 ** 22 + 8,
                             "started_utc": timestamp(utc_now() - timedelta(hours=2)), "expires_utc": timestamp(utc_now() - timedelta(hours=1)),
                             "progress": {"stage": "decode", "done": 3, "total": 9}})
        state = self.publish()
        self.assertIn("Analysis jobs", texts(state, "media"), texts(state, "media"))
        jobs = [row for row in rows_of(state, "media") if ":" in row.get("text", "") and row["text"].split(":")[0] in ("Index scan", "analysis")]
        scan = next(row for row in jobs if row["text"].startswith("Index scan"))
        self.assertIn("120 of 500", scan["detail"])
        self.assertEqual(scan["tag"], "stalled")
        self.assertEqual(len(jobs), 2, texts(state, "media"))
        self.assertNotIn("running", {row["tag"] for row in jobs})   # the bridge reports the expired one as failed; it is not called running

    def test_the_plan_view_names_the_recorded_preview_without_calling_it_safe(self):
        self.store("Vlog de 30 secondes.")
        self.store_plan_with_preview(verdict="partial")
        state = self.publish()
        plan = rows_of(state, "plan")
        self.assertTrue(any(row.get("text", "").startswith("Duration 2.00 s") for row in plan))
        preview = next(row for row in plan if row.get("text", "").startswith("Last preview"))
        self.assertEqual(preview["tag"], "recorded")
        self.assertIn("not a claim of safety", preview["detail"])
        self.assertIn("local preview document " + "a" * 32, preview["detail"])
        self.assertEqual(preview["tone"], "attention")

    def test_a_sixty_four_step_unit_blocked_late_names_its_step_and_offers_no_approval(self):
        self.store("Vlog de 30 secondes.")
        titles = [{"id": f"title{n:02}", "kind": "title", "track": "t1", "start": n, "frames": 1, "text": f"T{n}", "purpose": "title"} for n in range(64)]
        plan = {**PLAN, "timeline": {**PLAN["timeline"], "length": 64}, "items": titles}
        forecast = {"blocked": {"step": 63, "items": ["title63"], "why": "VEGAS refuses the title: no track 9"}, "issues_total": 0}
        self.store_plan_with_preview(verdict="blocked", forecast=forecast, plan=plan)
        state = self.publish()
        plan_rows = rows_of(state, "plan")
        self.assertTrue(any(row.get("text") == "Unit 0: ready" and row.get("detail") == "64 step(s)" for row in plan_rows), texts(state, "plan"))
        blocked = next(row for row in plan_rows if row.get("text", "").startswith("First blocked step"))
        self.assertEqual((blocked["text"], blocked["detail"], blocked["tone"]), ("First blocked step: 63", "VEGAS refuses the title: no track 9", "bad"))
        steps = [row for row in plan_rows if row.get("text", "").startswith("Step ") and " of unit 0:" in row["text"]]
        self.assertEqual(len(steps), 64, "every step of the unit is listed")
        self.assertEqual([row["tag"] for row in steps if row["tone"] == "bad"], ["blocked"])
        self.assertTrue(steps[63]["text"].startswith("Step 63 of unit 0:") and steps[63]["tag"] == "blocked", steps[63])
        self.assertNotIn("plan_unit", [item["kind"] for item in state["decisions_wanted"]])

    def test_a_broken_media_file_is_unmeasured_and_a_missing_reference_is_marked_missing(self):
        self.store("Vlog de 30 secondes.")
        clips = self.root / "clips"
        clips.mkdir()
        (clips / "broken.mp4").write_bytes(b"not a video at all " * 20)
        self.bridge.call("cutbridge_index", {"action": "scan", "workspace": str(self.folder), "request": {"roots": [str(clips)]}})
        self.bridge.call("cutbridge_index", {"action": "analyze", "workspace": str(self.folder), "request": {"sources": []}})
        state = self.publish()
        media = rows_of(state, "media")
        self.assertIn("broken.mp4: nothing measured", texts(state, "media"))
        self.assertTrue(any(row.get("tag") == "not measured" for row in media), texts(state, "media"))
        self.assertFalse(any(row.get("tag") == "measured" and row.get("tone") == "good" for row in media), "a nothing-measured file is never shown as good")
        identity = {"path": str(self.root / "gone.wav"), "bytes": 10, "modified_ns": "1", "sha256": "0" * 64}
        self.call().put("reference", {"title": "Reference track", "target": identity, "allowed_use": "traits"})
        reference = next(row for row in rows_of(self.publish(), "direction") if row.get("text") == "Reference track")
        self.assertEqual((reference["tag"], reference["tone"]), ("missing", "bad"))

    def test_protected_ranges_show_their_mode_and_the_recorded_state_never_as_safe(self):
        self.store("Vlog de 30 secondes.")
        self.call().put("protection", {"rate": "30/1", "rules": [{"id": "intro", "mode": "locked", "origin": "user", "start": 0, "end": 45,
                                                                  "permitted": [], "forbidden": ["changing the opening"]}]})
        self.call().put("protection_decision", {"kind": "bind", "enforcement": "advisory", "by": "user", "policy": "intro",
                                                "rules": ["intro"], "generation": "0" * 16})
        state = self.publish()
        ranges = [row for row in rows_of(state, "plan") if row.get("text", "").startswith("intro:")]
        self.assertEqual(ranges[0]["text"], "intro: locked, frames 0-45")
        self.assertEqual(ranges[0]["tag"], "recorded advisory")
        self.assertIn("not verified as safe", ranges[0]["detail"])

    def test_a_reversed_preference_is_shown_as_a_conflict_with_the_words_that_made_it(self):
        proposal = self.bridge.call("cutbridge_direction", {"action": "put", "workspace": str(self.folder), "document": {
            "cutbridge_doc": {"type": "proposal", "version": 1}, "scope": "edit", "kind": "repair", "starting_point": "Secousse a 0:42"}})["id"]
        cases = []
        for before, after, words in (("strong", "light", "Moins de secousses."), ("light", "strong", "Finalement, des secousses.")):
            case = self.bridge.call("cutbridge_memory", {"action": "add", "case": {"cutbridge_doc": {"type": "case", "version": 2}, "user_words": words,
                                                                                  "kind": "correction", "subject": {"project": self.ws.id},
                                                                                  "correction": {"parameter": "shake", "before": before, "after": after,
                                                                                                 "proposal": proposal, "evidence": [proposal]}}})["id"]
            cases.append(case)
            self.bridge.call("cutbridge_memory", {"action": "outcome", "outcome": {"id": case, "outcome": "accepted", "user_words": "Oui."}})
        state = self.publish()
        conflicts = [row for row in rows_of(state, "direction") if row.get("tag") == "conflict"]
        self.assertTrue(conflicts, texts(state, "direction"))
        for row in conflicts:
            self.assertTrue(any(case in row.get("detail", "") or case in row["text"] for case in cases), row)
        self.assertNotIn("Moins de secousses", json.dumps(state, ensure_ascii=False), "the user's words stay out of the panel")

    def test_a_media_index_with_five_hundred_sources_is_counted_and_the_file_stays_bounded(self):
        self.store("Vlog de 30 secondes.")
        clips = self.root / "clips"
        clips.mkdir()
        for number in range(500):
            (clips / f"clip_{number:03}.mp4").write_bytes(f"clip {number}".encode() * 4)
        self.bridge.call("cutbridge_index", {"action": "scan", "workspace": str(self.folder), "request": {"roots": [str(clips)]}})
        state = self.publish()
        self.assertIn("500 source(s) current", texts(state, "media"))
        self.assertLessEqual(self.state_path.stat().st_size, panel.MAX_BYTES)
        for name in VIEW_NAMES:
            self.assertLessEqual(len(rows_of(state, name)), panel.VIEW_ROWS)

    def test_a_scan_with_one_broken_file_and_an_interrupted_analysis_is_counted_and_reopening_starts_no_job(self):
        self.store("Vlog de 30 secondes.")
        clips = self.root / "clips"
        clips.mkdir()
        for number in range(500):
            (clips / f"clip_{number:03}.mp4").write_bytes(f"clip {number}".encode() * 4)
        (clips / "broken.mp4").write_bytes(b"not a video at all")
        self.bridge.call("cutbridge_index", {"action": "scan", "workspace": str(self.folder), "request": {"roots": [str(clips)]}})
        stalled = self.bridge.home / "responses" / f"{'c' * 32}.json"
        write_json(stalled, {"id": "c" * 32, "state": "running", "kind": "analysis", "task": "Index analysis", "owner_pid": 2 ** 22 + 9,
                             "started_utc": timestamp(utc_now()), "expires_utc": timestamp(utc_now() + timedelta(hours=1)),
                             "progress": {"stage": "decode", "done": 40, "total": 501}})
        os.utime(stalled, (0, time.time() - 600))
        state = self.publish()
        media = texts(state, "media")
        self.assertIn("501 source(s) current", media)
        self.assertTrue(any(row.get("text", "").startswith("broken.mp4") and row.get("tag") == "unmeasured" for row in rows_of(state, "media")), texts(state, "media")[:5])
        self.assertTrue(any(row.get("tag") == "stalled" and "40 of 501" in row.get("detail", "") for row in rows_of(state, "media")), texts(state, "media")[:5])
        before = sorted(path.name for path in (self.bridge.home / "requests").glob("*.json")) if (self.bridge.home / "requests").is_dir() else []
        again = self.publish()
        after = sorted(path.name for path in (self.bridge.home / "requests").glob("*.json")) if (self.bridge.home / "requests").is_dir() else []
        self.assertEqual(before, after)
        self.assertEqual(texts(again, "media"), media)
        self.assertLessEqual(self.state_path.stat().st_size, panel.MAX_BYTES)

    def test_mcp_clients_show_their_state_and_age_and_a_vanished_client_is_stale(self):
        self.store("Vlog de 30 secondes.")
        folder = self.bridge.home / "sessions"
        folder.mkdir(parents=True, exist_ok=True)
        now = timestamp(utc_now())
        old = timestamp(utc_now() - timedelta(seconds=600))
        for number, name, state, when, model in (("1", "Client A", "connected", now, ""), ("2", "Client B", "connected", old, "m"),
                                                 ("3", "Client C", "disconnected", now, ""), ("4", "Client D", "connected", now, "")):
            write_json(folder / f"{number * 32}.json", {"id": number * 32, "client_name": name, "state": state, "updated_utc": when, "model": model,
                                                        "model_source": "configured" if model else "not_reported"})
        state = self.publish()
        found = {item["name"]: item for item in state["sessions"]["clients"]}
        self.assertEqual((found["Client A"]["fresh"], found["Client B"]["fresh"]), (True, False))
        tags = {row["text"]: row.get("tag") for row in rows_of(state, "overview") if row.get("text", "").startswith("Client")}
        self.assertEqual(tags, {"Client A": "connected", "Client B": "stale", "Client C": "disconnected", "Client D": "connected"})
        self.assertTrue(any("one job at a time" in text for text in texts(state, "overview")))
        self.assertTrue(any(text.startswith("CLI: last journal entry") for text in texts(state, "overview")))

    def test_an_answer_that_the_open_window_did_not_write_is_refused_and_changes_nothing(self):
        self.store("Vlog de 30 secondes.")
        state = self.connected(self.publish())
        item = self.answer(state)
        path = self.decisions_folder / f"{item['id']}.json"
        beat = {"connector": "VEGAS", "version": "1.5.0", "updated_utc": timestamp(utc_now()), "state": "ready", "busy": False, "panel_answers": []}
        self.wrote.stop()                                                      # the real reader of the heartbeat from here
        write_json(self.bridge.home / "heartbeat.json", beat)
        reply = self.answers()
        self.assertEqual((reply["accepted"], self.stored_answers()), ([], []))
        self.assertIn("did not write this answer", reply["refused"][0]["reason"])
        write_json(self.bridge.home / "heartbeat.json", {**beat, "updated_utc": timestamp(utc_now()), "panel_answers": [hashlib.sha256(path.read_bytes()).hexdigest()]})
        self.connected(self.state())                                           # the refused call published the state again
        self.assertEqual(panel._window_wrote(self.bridge), {hashlib.sha256(path.read_bytes()).hexdigest()})

    def test_an_execution_elapsed_time_comes_from_the_journal_times_of_its_versions(self):
        self.store("Vlog de 30 secondes.")
        plan = self.store_plan_with_preview(verdict="ready")
        base = {"plan": plan, "version": plan, "unit": 0, "units": 1, "steps_sha256": "e" * 64, "step_items": [], "step_actions": [],
                "project_token": "b" * 32, "revision_before": "c" * 16, "preview_id": "a" * 32, "authorized": {"by": "user", "text": "yes"},
                "reported_by": "agent", "verdict": "ready"}
        clock = [utc_now() - timedelta(minutes=5)]
        with patch("cutbridge.direction.utc_now", lambda: clock[0]):
            first = self.call().put("execution", {**base, "state": "submitted"})["id"]
            clock[0] = clock[0] + timedelta(seconds=42)
            self.call().put("execution", {**base, "state": "completed", "revision_after": "d" * 16}, supersedes=first)
        state = self.publish()
        unit = next(row for row in rows_of(state, "activity") if row.get("text", "").startswith("Unit 0 of plan"))
        self.assertEqual(unit["tag"], "completed", unit)
        self.assertIn("elapsed 42 s", unit["detail"])
        self.assertNotIn("not recorded", unit["detail"].split("elapsed")[1])
        (self.bridge.home / "panel" / "state.json").unlink()                   # the connector starts again on an empty mailbox folder
        again = next(row for row in rows_of(self.publish(), "activity") if row.get("text", "").startswith("Unit 0 of plan"))
        self.assertEqual((again["tag"], again["detail"]), (unit["tag"], unit["detail"]))
        with patch.object(panel, "_instant", side_effect=lambda text: None):    # a lost time is said, never counted as zero
            unknown = next(row for row in rows_of(self.publish(), "activity") if row.get("text", "").startswith("Unit 0 of plan"))
        self.assertIn("unknown", unknown["detail"].split("elapsed")[1])

    def test_an_execution_failure_keeps_its_local_paths_out_of_the_panel(self):
        self.store("Vlog de 30 secondes.")
        plan = self.store_plan_with_preview(verdict="ready")
        base = {"plan": plan, "version": plan, "unit": 0, "units": 1, "steps_sha256": "e" * 64, "step_items": [], "step_actions": [],
                "project_token": "b" * 32, "revision_before": "c" * 16, "preview_id": "a" * 32, "authorized": {"by": "user", "text": "yes"},
                "reported_by": "agent", "verdict": "ready"}
        self.call().put("execution", {**base, "state": "failed", "error": "VEGAS stopped at C:\\Users" + "\\Name\\clip.mp4"})
        state = self.publish()
        detail = next(row for row in rows_of(state, "activity") if row.get("text", "").startswith("Unit 0 of plan"))["detail"]
        self.assertIn("failure: ", detail)
        self.assertNotIn("Users", detail)

    def test_an_interrupted_mutation_and_an_oversized_reply_each_say_what_is_known_and_the_safe_next_step(self):
        self.store("Vlog de 30 secondes.")
        plan = self.store_plan_with_preview(verdict="ready")
        base = {"plan": plan, "version": plan, "unit": 0, "units": 1, "steps_sha256": "e" * 64, "step_items": [], "step_actions": [],
                "project_token": "b" * 32, "revision_before": "c" * 16, "preview_id": "a" * 32, "authorized": {"by": "user", "text": "yes"},
                "reported_by": "agent", "verdict": "ready"}
        self.call().put("execution", {**base, "state": "interrupted"})
        (self.bridge.home / "responses").mkdir(parents=True, exist_ok=True)
        (self.bridge.home / "responses" / f"{'8' * 32}.json").write_text('{"id": "' + "8" * 32 + '", "pad": "' + "x" * (16 * 1024 * 1024) + '"}', encoding="utf-8")
        state = self.publish()
        activity = rows_of(state, "activity")
        unit = next(row for row in activity if row.get("text", "").startswith("Unit 0 of plan"))
        self.assertEqual(unit["tag"], "interrupted")
        self.assertIn("never replay", next(row for row in activity if row.get("tag") == "next")["text"])
        self.assertTrue(any(row.get("text", "").startswith("Reply of job 88888888") and row.get("tag") == "unreadable" for row in activity), texts(state, "activity"))

    def test_a_truncated_reply_names_its_job_id_and_offers_no_resubmission(self):
        self.store("Vlog de 30 secondes.")
        (self.bridge.home / "responses").mkdir(parents=True, exist_ok=True)
        (self.bridge.home / "responses" / f"{'9' * 32}.json").write_text('{"id": "999', encoding="utf-8")
        state = self.publish()
        row = next(row for row in rows_of(state, "activity") if row.get("text", "").startswith("Reply of job 99999999"))
        self.assertEqual(row["tag"], "unreadable")
        self.assertIn("never resubmit", row["detail"])

    def test_queued_and_running_jobs_are_listed_with_their_elapsed_time(self):
        self.store("Vlog de 30 secondes.")
        created = timestamp(utc_now() - timedelta(seconds=30))
        write_json(self.bridge.home / "requests" / f"{'e' * 32}.json", {"id": "e" * 32, "action": "render", "created_utc": created,
                                                                        "expires_utc": timestamp(utc_now() + timedelta(seconds=90)), "params": {}})
        write_json(self.bridge.home / "processing" / f"{'f' * 32}.json", {"id": "f" * 32, "action": "batch", "created_utc": created, "params": {}})
        state = self.publish()
        queued = [row for row in rows_of(state, "activity") if "elapsed" in row.get("detail", "")]
        self.assertEqual(sorted(row["tag"] for row in queued), ["pending", "running"], texts(state, "activity"))
        self.assertTrue(all(row["detail"].split("elapsed ")[1].split(" s")[0] in ("30", "31") for row in queued), queued)

    def test_the_shortlist_is_kept_for_paging_and_its_first_page_is_shown(self):
        self.store("Vlog de 30 secondes.")
        self.seed_moments()
        self.bridge.call("cutbridge_highlights", {"action": "rank", "workspace": str(self.folder), "request": {"recipe": "gaming@1"}})
        state = self.publish()
        self.assertEqual(state["shortlist"]["size"], panel.SHORTLIST)
        self.assertEqual(state["shortlist"]["total"], len(state["shortlist"]["rows"]))
        self.assertGreaterEqual(state["shortlist"]["total"], 2)
        self.assertTrue(any(text.startswith("Shortlist: ") and "page(s)" in text for text in texts(state, "media")), texts(state, "media"))
        self.assertFalse(any(row.get("tag") in ("pick", "pinned") for row in rows_of(state, "media")), "the shortlist rows are paged by the window, not repeated in the view")

    def test_a_source_scanned_away_is_listed_as_left_offline(self):
        self.store("Vlog de 30 secondes.")
        clips = self.root / "clips"
        clips.mkdir()
        gone = clips / "gone.mp4"
        gone.write_bytes(b"clip " * 40)
        self.bridge.call("cutbridge_index", {"action": "scan", "workspace": str(self.folder), "request": {"roots": [str(clips)]}})
        gone.unlink()
        self.bridge.call("cutbridge_index", {"action": "scan", "workspace": str(self.folder), "request": {"roots": [str(clips)]}})
        state = self.publish()
        self.assertEqual([item["status"] for item in state["offline"]], ["missing"])
        self.assertIn("gone.mp4: left offline (missing)", texts(state, "media"))
        self.assertTrue(any(row.get("text") == "1 source(s) left offline or changed on disk" for row in rows_of(state, "overview")))

    def test_a_preview_is_stale_once_the_project_revision_differs_and_a_partial_forecast_is_never_safe(self):
        self.store("Vlog de 30 secondes.")
        self.store_plan_with_preview(verdict="partial", forecast={"issues_total": 0, "unverified_total": 2, "events": {"created": 1}})
        with patch("cutbridge.panel._recorded_project", return_value=("b" * 32, "c" * 16)):
            state = self.publish()
        preview = next(row for row in rows_of(state, "plan") if row.get("text", "").startswith("Last preview"))
        self.assertEqual(preview["tag"], "recorded")
        coverage = next(row for row in rows_of(state, "plan") if row.get("text", "").startswith("Forecast coverage"))
        self.assertEqual(coverage["text"], "Forecast coverage: 1 of 1 step(s) ready in VEGAS; 2 unverified check(s)")
        self.assertIn("never a safe projection", coverage["detail"])
        with patch("cutbridge.panel._recorded_project", return_value=("b" * 32, "d" * 16)):
            state = self.publish()
        preview = next(row for row in rows_of(state, "plan") if row.get("text", "").startswith("Last preview"))
        self.assertEqual((preview["tag"], preview["tone"]), ("stale", "attention"))
        self.assertIn("preview again", preview["detail"])
        self.assertIn("revision", preview)   # the connector compares it with the live revision: the Python tag alone cannot see a hand change
        self.assertTrue(any(row.get("text", "").startswith("The displayed action is stale") for row in rows_of(state, "plan")))

    def test_a_list_cut_at_the_limit_ends_with_the_exact_count_left_out(self):
        rows = [{"k": "row", "text": str(n)} for n in range(450)]
        cut = panel._cap(rows, panel.VIEW_ROWS)
        self.assertEqual(len(cut), panel.VIEW_ROWS)
        self.assertEqual(cut[-1]["text"], f"{450 - (panel.VIEW_ROWS - 1)} more row(s) not shown")
        self.assertEqual(panel._cap(rows[:5], panel.VIEW_ROWS), rows[:5])


if __name__ == "__main__":
    unittest.main()
