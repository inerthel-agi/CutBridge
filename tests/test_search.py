"""Search over the media index (lot C: C11, C12, search part of C13). Ground truth comes from spans seeded by hand, from exhaustive
expectations written out for each case, and from FFmpeg media with known tones. Index rows are written as the analysis would write
them. FFmpeg tests skip with a reason when FFmpeg is missing. No VEGAS, no network."""

import hashlib
import json
import math
import os
import shutil
import struct
import subprocess
import tempfile
import time
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from cutbridge import analysis, index, search
from cutbridge.bridge import Bridge
from cutbridge.direction import Workspace
from cutbridge.schemas import ToolError

FFMPEG = shutil.which("ffmpeg")
HAVE_FFMPEG = bool(FFMPEG and shutil.which("ffprobe"))
TONES = [(1.0, 440), (1.0, 0), (2.0, 880), (2.0, 0)]   # 6 s: tone, silence, tone, silence


def wav(path, tones, rate=8000):
    frames = bytearray()
    for seconds, frequency in tones:
        for n in range(int(seconds * rate)):
            value = 0 if frequency == 0 else int(12000 * math.sin(2 * math.pi * frequency * n / rate))
            frames += struct.pack("<h", value)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(bytes(frames))
    return path


def video(rate="25", variable=False):
    return {"stream": 0, "start": "0", "duration": "0", "rate": rate, "variable": variable, "frames": None, "width": 320, "height": 180,
            "par": "1/1", "rotation": 0, "display_width": 320, "display_height": 180}


def clock(duration, rate="25", variable=False, audio=True):
    """A probed clock as analysis.clock writes it."""
    return {"duration": str(duration), "start": "0", "video": video(rate, variable),
            "audio": [{"stream": 0, "start": "0", "duration": str(duration), "sample_rate": 8000, "channels": 1}] if audio else [], "notes": []}


def shot(a, b, flags=("dark",), luma=40.0, motion=0.2):
    return {"kind": "shot", "start": a, "end": b, "stream": 0, "origin": "measured", "confidence": "high",
            "value": {"motion": motion, "motion_peak": motion, "detail": 1.0, "contrast": 30.0, "luma": luma, "luma_low": 10.0,
                      "luma_high": luma + 10, "saturation": 20.0, "palette": None, "frames": int((b - a) * 25), "cadence_seconds": 0.04,
                      "flags": list(flags)}}


def label(a, b, text, viewed=True, origin="agent"):
    return {"kind": "label", "start": a, "end": b, "stream": None, "origin": "agent", "confidence": "medium",
            "value": {"labels": [{"text": text, "origin": origin}], "description": "", "actions": [], "observer": "agent", "viewed": viewed,
                      "viewed_reason": "test"}}


def sound(a, b, rms=-20.0, peak=-5.0):
    return {"kind": "sound", "start": a, "end": b, "stream": 0, "origin": "measured", "confidence": "high", "value": {"rms_db": rms, "peak_db": peak}}


def silence(a, b):
    return {"kind": "silence", "start": a, "end": b, "stream": 0, "origin": "measured", "confidence": "high", "value": {"threshold_db": -50.0}}


def speech(a, b, text, origin="user"):
    return {"kind": "speech", "start": a, "end": b, "stream": None, "origin": origin, "confidence": None,
            "value": {"text": text, "cue": 0, "source_format": "srt" if origin == "user" else "model"}}


DARK = {"type": "flag", "flags": ["dark"]}


class SearchTests(unittest.TestCase):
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
        self.media = self.root / "Media"
        self.media.mkdir()
        self.ws = self.root / "edit" / "direction"
        self.ws.mkdir(parents=True)
        self.bridge.call("cutbridge_direction", {"action": "init", "workspace": str(self.ws)})

    def bridge_ws(self):
        return Workspace(self.ws, self.bridge.home)

    def seed(self, specs):
        """specs: [(name, clock, observations)]. Writes sources, paths and observations the way the index holds them; returns ids."""
        ids = []
        with index.open_index(self.bridge_ws(), create=True) as idx, idx.write() as conn:
            for number, (name, probed, observations) in enumerate(specs):
                sha = hashlib.sha256(name.encode()).hexdigest()
                sid = index.source_id(sha)
                conn.execute("INSERT INTO sources(id, sha256, bytes, duration, clock, replaced_by, hashed_utc) VALUES(?,?,?,?,?,NULL,?)",
                             (sid, sha, 1, probed["duration"] if probed else None, json.dumps(probed) if probed else None, "2026-01-01T00:00:00Z"))
                conn.execute("INSERT INTO paths VALUES(?,?,?,?,?,?,1,'scan',1)", (str(self.media / f"{name}.mov"), sid, 1, "0", 0, number + 1))
                for at, obs in enumerate(observations):
                    index._insert_observation(conn, f"{sid}:{at}", sid, obs, "assembled", "test@1")
                ids.append(sid)
        return ids

    def query(self, predicates=None, text=None, limit=None, cursor=None, **request):
        arguments = {"action": "query", "workspace": str(self.ws),
                     "request": {**({"predicates": predicates} if predicates is not None else {}), **({"text": text} if text else {}), **request}}
        if limit:
            arguments["limit"] = limit
        if cursor:
            arguments["cursor"] = cursor
        return self.bridge.call("cutbridge_search", arguments)

    def spans(self, reply):
        return [(hit["start"], hit["end"], hit["status"]) for hit in reply["hits"]]

    # Parsing

    def test_french_sentence_becomes_inspectable_predicates_and_the_example_of_the_brief(self):
        predicates, unknown = search.parse_words("conduite de nuit avec peu de paroles")
        self.assertEqual([p["type"] for p in predicates], ["label", "label", "light", "speech_density"])
        driving, night, proxy, density = predicates
        self.assertEqual((driving["labels"], driving["hard"]), (["driving"], False))
        self.assertEqual((night["labels"], night["hard"], night["semantic"]), (["night"], True, True))
        self.assertEqual((proxy["max"], proxy["proxy"], proxy["hard"]), (60, "night", False))
        self.assertEqual((density["max"], density["hard"]), (1.0, False))
        self.assertEqual(unknown, [])

    def test_english_words_accents_negation_and_unknown_words_are_listed_not_guessed(self):
        predicates, unknown = search.parse_words("Night, sombre, lots of talking; frobnitz Éclair, sans voiture")
        self.assertEqual([p["type"] for p in predicates], ["label", "light", "light", "speech_density", "label"])
        self.assertEqual((predicates[3]["min"], predicates[4]["labels"], predicates[4]["negate"]), (2.0, ["car"], True))
        self.assertEqual(unknown, ["frobnitz", "eclair"])
        self.assertEqual([p["negate"] for p in search.parse_text("pas de voiture")], [True])

    def test_a_night_drive_with_little_speech_is_a_hit_and_a_dark_interior_or_a_day_drive_is_not(self):
        # Hand labels: 0-10 dark interior, 10-20 night drive (viewed), 20-30 day drive. No transcript, so the speech share is unknown.
        self.seed([("drive", clock(30), [shot(0, 10, luma=40.0, flags=("dark",)), shot(10, 20, luma=40.0, flags=("dark",)), shot(20, 30, luma=200.0),
                                       label(0, 10, "interior"), label(10, 20, "driving"), label(10, 20, "night"), label(20, 30, "driving")])])
        reply = self.query(text="conduite de nuit avec peu de paroles")
        self.assertEqual([(hit["start"], hit["end"]) for hit in reply["hits"]], [(10.0, 20.0)])
        hit = reply["hits"][0]
        self.assertTrue(any("viewed label night" in why for why in hit["why"]))
        self.assertEqual((hit["score"], hit["status"]), (0.625, "unknown"))   # 2.5 of 4 weights; the missing speech share is unknown, not zero

    def test_a_negated_concept_negates_its_measures_too(self):
        predicates, _ = search.parse_words("sans nuit")
        self.assertEqual([(p["type"], p["negate"]) for p in predicates], [("label", True), ("light", True)])
        self.seed([("neg", clock(20), [shot(0, 10, flags=("dark",), luma=40.0), shot(10, 20, luma=200.0), label(0, 10, "day"), label(10, 20, "day")]),
                   ("loud", clock(20), [shot(0, 10), shot(10, 20), sound(0, 10, rms=-10.0), sound(10, 20, rms=-40.0)])])
        reply = self.query(text="sans nuit")
        dark_free = [(hit["start"], hit["score"], hit["status"]) for hit in reply["hits"] if hit["source"] == self.seeded_id("neg")]
        self.assertEqual(dark_free, [(10.0, 0.75, "proxy"), (0.0, 0.5, "confirmed")])   # the dark span is not rewarded for being night
        quiet = self.query(text="sans fort", sources=[self.seeded_id("loud")])
        self.assertEqual([(hit["start"], hit["score"]) for hit in quiet["hits"]], [(10.0, 1.0)])   # the loud span answers no: not a hit
        self.assertIn("rejected: no predicate answered yes", quiet["rejected"]["by_reason"])

    def test_the_parse_action_answers_without_a_workspace(self):
        reply = self.bridge.call("cutbridge_search", {"action": "parse", "request": {"text": "explosion, muet"}})
        self.assertEqual([p["type"] for p in reply["predicates"]], ["label", "silence"])
        self.assertEqual(reply["not_understood"], [])

    # Hard and soft semantics

    def test_a_hard_label_is_confirmed_only_by_viewed_evidence(self):
        self.seed([("night", clock(40), [shot(0, 10), shot(10, 20), shot(20, 30), shot(30, 40), label(0, 10, "night"),
                                         label(10, 20, "night", viewed=False), label(20, 30, "night", viewed=False, origin="metadata")])])
        reply = self.query([{"type": "label", "labels": ["night"]}])
        self.assertEqual(self.spans(reply), [(0.0, 10.0, "confirmed")])
        self.assertEqual(reply["hits"][0]["confidence"], "high")
        self.assertEqual(reply["unknown"]["spans"], 3)
        self.assertEqual(reply["unknown"]["by_reason"], {"labelled but not viewed": 10.0, "label only from the file name, not a view": 10.0,
                                                         "no label observation covers this span": 10.0})

    def test_a_soft_label_ranks_confirmed_then_proxy_then_unknown_and_never_excludes(self):
        self.seed([("night", clock(40), [shot(0, 10), shot(10, 20), shot(20, 30), shot(30, 40), label(0, 10, "night"),
                                         label(10, 20, "night", viewed=False), label(20, 30, "night", viewed=False, origin="metadata")])])
        reply = self.query([{"type": "label", "labels": ["night"], "hard": False}])
        self.assertEqual(self.spans(reply), [(0.0, 10.0, "confirmed"), (20.0, 30.0, "proxy")])
        self.assertEqual([hit["score"] for hit in reply["hits"]], [1.0, 0.5])
        self.assertEqual(reply["total"], 2)
        self.assertEqual(reply["unknown"]["spans"], 2)   # a span no predicate answers yes is unknown, never a zero-score hit, and never dropped

    def test_sources_without_audio_are_unknown_and_a_silent_span_is_measured_silence(self):
        self.seed([("mute", clock(40, audio=False), [shot(0, 10), silence(0, 10)]),
                   ("quiet", clock(40), [shot(0, 10), sound(0, 10, rms=-60.0), silence(0, 10)]),
                   ("unmeasured", clock(40), [shot(0, 40)])])
        reply = self.query([{"type": "silence", "present": True}])
        self.assertEqual([(hit["source"], hit["start"], hit["end"]) for hit in reply["hits"]],
                         [(self.seeded_id("quiet"), 0.0, 10.0)])
        self.assertEqual(reply["unknown"]["by_reason"], {"no audio stream: silence is not measured": 40.0, "no sound measure here": 70.0})

    def test_a_viewed_french_label_satisfies_its_english_concept_and_a_rejection_is_named(self):
        self.seed([("nuit", clock(8), [label(0, 4, "nuit"), label(4, 8, "explosion")])])
        reply = self.query([{"type": "label", "labels": ["night"]}])
        self.assertEqual(self.spans(reply), [(0.0, 4.0, "confirmed")])
        self.assertEqual(reply["rejected"]["seconds"], 4.0)
        self.assertEqual(list(reply["rejected"]["by_reason"]), ["rejected: label: viewed evidence without night"])

    def test_a_hit_says_how_many_observations_and_reasons_it_leaves_out(self):
        cues = [speech(0.3 * number, 0.3 * (number + 1), "bonjour") for number in range(20)]
        self.seed([("talk", clock(6), cues)])
        hit = self.query([{"type": "speech_density", "min": 0.0, "hard": False}])["hits"][0]
        self.assertEqual((hit["observations_total"], len(hit["observations"]), hit["why_total"], len(hit["why"])), (20, 16, 1, 1))

    def seeded_id(self, name):
        """The id seed() gave a source of that name."""
        return index.source_id(hashlib.sha256(name.encode()).hexdigest())

    def test_negated_source_and_time_filters_and_origin_filter(self):
        ids = self.seed([("p", clock(20), [shot(0, 10), shot(10, 20)]), ("q", clock(20), [shot(0, 10), shot(10, 20)])])
        window = self.query([{"type": "time", "start": 5, "end": 15}, DARK])
        self.assertEqual(sorted((h["source"], h["start"], h["end"]) for h in window["hits"]),
                         sorted((s, a, b) for s in ids for a, b in ((5.0, 10.0), (10.0, 15.0))))
        only_p = self.query([{"type": "source", "ids": [ids[0]]}, DARK])
        self.assertEqual({hit["source"] for hit in only_p["hits"]}, {ids[0]})
        not_p = self.query([{"type": "source", "ids": [ids[0]], "negate": True}, DARK])
        self.assertEqual({hit["source"] for hit in not_p["hits"]}, {ids[1]})
        user_only = self.query([{"type": "origin", "origins": ["user"]}, DARK])
        self.assertEqual(user_only["hits"], [])
        self.assertIn("picture not measured here", user_only["unknown"]["by_reason"])
        with self.assertRaisesRegex(ToolError, "cannot be negated"):
            self.query([{"type": "time", "start": 0, "end": 5, "negate": True}])

    def test_frame_numbers_only_for_a_constant_rate(self):
        ids = self.seed([("cfr", clock(4, rate="30000/1001"), [shot(2.0, 4.0)]), ("vfr", clock(4, rate="30000/1001", variable=True), [shot(2.0, 4.0)])])
        frames = {hit["source"]: hit["frame"] for hit in self.query([DARK])["hits"]}
        # 2 s at 30000/1001 is 59.94 frames: the nearest frame is 60.
        self.assertEqual(frames, {ids[0]: 60, ids[1]: None})

    # Ranking and paging

    def test_501_equal_scores_are_paged_once_each_in_exhaustive_order_and_a_changed_index_refuses_the_cursor(self):
        self.seed([("long", clock(501), [shot(n, n + 1) for n in range(501)])])
        expected = [float(n) for n in range(501)]
        seen, cursor, first = [], None, None
        while True:
            reply = self.query([DARK], limit=7, cursor=cursor)
            self.assertEqual(reply["total"], 501)
            seen += [hit["start"] for hit in reply["hits"]]
            first = first or reply["next_cursor"]
            cursor = reply["next_cursor"]
            if cursor is None:
                break
        self.assertEqual(seen, expected)
        self.assertEqual(len({hit["id"] for hit in self.query([DARK], limit=200)["hits"]}), 200)
        # another query that has hits (a soft flag nothing answers yes to would have none, and an empty page ignores its cursor)
        soft_dark = [{"type": "flag", "flags": ["dark"], "hard": False}]
        other = self.query(soft_dark, limit=7)["next_cursor"]
        with self.assertRaisesRegex(ToolError, "older state"):
            self.query(soft_dark, limit=7, cursor=first)
        with self.assertRaisesRegex(ToolError, "older state"):
            self.query([DARK], limit=7, cursor=other)
        with index.open_index(self.bridge_ws()) as idx, idx.write():
            pass                                              # any committed change moves the generation
        with self.assertRaisesRegex(ToolError, "older state"):
            self.query([DARK], limit=7, cursor=first)

    def test_five_hundred_sources_are_answered_with_the_exact_expected_spans(self):
        specs = []
        for number in range(500):
            observations = [shot(n * 5, n * 5 + 5) for n in range(4)] + [sound(n * 5, n * 5 + 5) for n in range(4)]
            if number % 2 == 0:
                observations.append(label(0, 5, "night"))
            specs.append((f"s{number}", clock(20), observations))
        self.seed(specs)
        began = time.perf_counter()
        reply = self.query([{"type": "label", "labels": ["night"]}], limit=200)
        elapsed = time.perf_counter() - began
        self.assertEqual(reply["total"], 250)
        self.assertEqual(reply["examined"]["sources"], 500)
        self.assertEqual((reply["unknown"]["spans"], reply["unknown"]["seconds"]), (1750, 8750.0))
        self.assertLess(elapsed, 2.0, f"500 sources took {elapsed:.3f} s")
        self.assertTrue(all(hit["start"] == 0.0 and hit["end"] == 5.0 for hit in reply["hits"]))

    # Inspection

    def test_inspect_states_facts_coverage_and_proposals_for_one_span_and_refuses_bad_spans(self):
        ids = self.seed([("ins", clock(40), [shot(0, 20), label(0, 10, "night"), label(10, 20, "night", viewed=False)])])
        hit = self.query([{"type": "label", "labels": ["night"]}])["hits"][0]
        by_id = self.bridge.call("cutbridge_search", {"action": "inspect", "workspace": str(self.ws), "request": {"hit": hit["id"]}})
        self.assertEqual((by_id["start"], by_id["end"]), (0.0, 10.0))
        unseen = self.bridge.call("cutbridge_search", {"action": "inspect", "workspace": str(self.ws), "request": {"source": ids[0], "start": 10.0, "end": 20.0}})
        self.assertEqual(unseen["counts"], {"label": 1, "shot": 1})
        self.assertEqual([p["tool"] for p in unseen["proposed"]], ["cutbridge_contact_sheet", "cutbridge_evidence"])
        self.assertEqual(unseen["proposed"][1]["arguments"], {"kind": "clip", "path": unseen["path"], "start_frame": 250, "frames": 250})
        self.assertIn("viewed evidence covers 0% of the span", unseen["not_verified"])
        viewed = self.bridge.call("cutbridge_search", {"action": "inspect", "workspace": str(self.ws), "request": {"source": ids[0], "start": 0.0, "end": 10.0}})
        self.assertEqual(viewed["proposed"], [])
        with self.assertRaisesRegex(ToolError, "No source"):
            self.bridge.call("cutbridge_search", {"action": "inspect", "workspace": str(self.ws), "request": {"source": "src_000000000000", "start": 0, "end": 1}})
        with self.assertRaisesRegex(ToolError, "ends after the file"):
            self.bridge.call("cutbridge_search", {"action": "inspect", "workspace": str(self.ws), "request": {"source": ids[0], "start": 30, "end": 50}})
        with self.assertRaisesRegex(ToolError, "not both"):
            self.bridge.call("cutbridge_search", {"action": "inspect", "workspace": str(self.ws), "request": {"hit": hit["id"], "start": 0}})
        with index.open_index(self.bridge_ws()) as idx, idx.write() as conn:
            conn.execute("UPDATE paths SET listed=0 WHERE source_id=?", (ids[0],))
        with self.assertRaisesRegex(ToolError, "missing"):
            self.bridge.call("cutbridge_search", {"action": "inspect", "workspace": str(self.ws), "request": {"source": ids[0], "start": 0, "end": 1}})

    def test_an_unknown_action_and_a_folder_that_is_not_a_workspace_are_refused_as_tool_errors(self):
        with self.assertRaises(ToolError):
            self.bridge.call("cutbridge_search", {"action": "delete", "workspace": str(self.ws), "request": {}})
        with self.assertRaises(ToolError):
            self.bridge.call("cutbridge_search", {"action": "query", "workspace": str(self.root / "nowhere"), "request": {"predicates": [DARK]}})

    def test_bad_requests_are_refused_before_any_search(self):
        for kwargs, pattern in (({"predicates": [], "text": "nuit"}, "not both"), ({}, "needs predicates"),
                                ({"predicates": [{"type": "label", "labels": ["x"], "min": 1}]}, "do not apply"),
                                ({"predicates": [{"type": "motion", "min": 3, "max": 1}]}, "min is above max"),
                                ({"predicates": [{"type": "motion"}]}, "needs min or max"),
                                ({"predicates": [{"type": "time", "start": 4, "end": 4}]}, "start must be before end"),
                                ({"predicates": [{"type": "time", "start": 0, "end": 5}, {"type": "time", "start": 6, "end": 9}]}, "leave no span"),
                                ({"text": "zzzz qqqq"}, "No predicate was understood")):
            with self.subTest(kwargs=kwargs), self.assertRaisesRegex(ToolError, pattern):
                self.query(**kwargs)

    # Real media (FFmpeg)

    def bridge_index(self, action, **request):
        return self.bridge.call("cutbridge_index", {"action": action, "workspace": str(self.ws), "request": request})

    def real_clip(self, name, picture, audio=None):
        """A 6 s file from an FFmpeg source expression; audio is None (muted) or a six-second WAV."""
        target = self.media / name
        command = [FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", picture]
        command += ["-an"] if audio is None else ["-i", str(audio), "-map", "0:v", "-map", "1:a", "-c:a", "pcm_s16le", "-shortest"]
        subprocess.run([*command, "-c:v", "mpeg4", "-q:v", "6", str(target)], check=True, timeout=120)
        return target

    def viewed_label(self, sid, path, labels):
        """An agent labels the whole six seconds, viewed through a clip made by the evidence tool and recorded as a document."""
        clip = self.bridge.call("cutbridge_evidence", {"kind": "clip", "path": str(path), "start_frame": 0, "frames": 150})
        evidence = self.bridge_index("evidence", source=sid, kind="clip", path=clip["path"], start=0.0, end=6.0)
        return self.bridge_index("observe", source=sid, observations=[{"start": 0.0, "end": 6.0, "labels": labels, "observer": "agent",
                                                                       "viewed": {"evidence": evidence["id"], "start": 0.0, "end": 6.0}}])

    @unittest.skipUnless(HAVE_FFMPEG, "FFmpeg is needed for evidence")
    def test_inspect_proposes_executable_calls_for_picture_and_sound(self):
        wav(self.media / "audio.wav", TONES)
        self.real_clip("picture.mkv", "testsrc2=size=320x180:rate=25:duration=6")
        self.bridge_index("scan", roots=[str(self.media)])
        self.bridge_index("analyze", levels=["metadata"])
        for item in self.bridge_index("sources")["sources"]:
            reply = self.bridge.call("cutbridge_search", {"action": "inspect", "workspace": str(self.ws),
                                     "request": {"source": item["id"], "start": 1, "end": 2}})
            tools = ["cutbridge_audio_levels"] if item["path"].endswith(".wav") else ["cutbridge_contact_sheet", "cutbridge_evidence"]
            self.assertEqual([p["tool"] for p in reply["proposed"]], tools)
            for proposal in reply["proposed"]:
                self.bridge.call(proposal["tool"], proposal["arguments"])

    @unittest.skipUnless(HAVE_FFMPEG, "FFmpeg and ffprobe are needed for picture and sound measures")
    def test_night_driving_with_little_speech_on_real_pictures_is_confirmed_by_viewing_and_proxied_otherwise(self):
        os.environ["CUTBRIDGE_MEDIA_TRANSFER"] = "session_model"     # an agent's view counts only when a model may see media
        dim_still = "color=c=0x1c1c1c:size=320x180:rate=25:duration=6"
        bright = "testsrc2=size=320x180:rate=25:duration=6,eq=brightness=0.35"
        dark = "testsrc2=size=320x180:rate=25:duration=6,eq=brightness=-0.5"
        wav(self.root / "tone.wav", [(6.0, 440)])                             # kept outside the scanned folder: a WAV is a source too
        wav(self.root / "bursts.wav", [(0.25, 300), (0.25, 0)] * 12)         # speech-like: 0.25 s voiced, 0.25 s pause
        # Neutral names: a label that repeats the file name is metadata (a proxy), which is tested in test_index.
        self.real_clip("take_3.mp4", dim_still)                              # dark interior, still, muted
        self.real_clip("take_2.mp4", bright, self.root / "tone.wav")         # bright driving, motion, tone
        self.real_clip("take_1.mp4", dark, self.root / "bursts.wav")         # night driving, motion, speech-like sound
        self.real_clip("take_4.mp4", dark)                                    # night driving with no sound and no labels
        self.bridge_index("scan", roots=[str(self.media)])
        self.bridge_index("analyze", levels=["signal"], kinds=["picture", "sound"])
        ids = {Path(item["path"]).name: item["id"] for item in self.bridge_index("sources")["sources"]}
        self.viewed_label(ids["take_1.mp4"], self.media / "take_1.mp4", ["night", "driving"])
        self.viewed_label(ids["take_2.mp4"], self.media / "take_2.mp4", ["driving", "day"])
        self.viewed_label(ids["take_3.mp4"], self.media / "take_3.mp4", ["interior"])
        self.bridge_index("transcript", source=ids["take_1.mp4"], cues=[{"start": 0.0, "end": 6.0, "text": "Turn left here."}])
        self.bridge_index("transcript", source=ids["take_2.mp4"], cues=[{"start": 0.0, "end": 6.0, "text": "We are on the highway now and the traffic is heavy today and nobody is talking about it at all"}])
        english = search.parse_text("night driving with little speech")
        french = search.parse_text("conduite de nuit avec peu de paroles")
        self.assertEqual(sorted(json.dumps(p, sort_keys=True) for p in english), sorted(json.dumps(p, sort_keys=True) for p in french))
        by_text = self.query(text="night driving with little speech")
        by_typed = self.query(english)
        self.assertEqual(by_text["hits"], by_typed["hits"])
        self.assertEqual([(row["source"], row["start"], row["end"]) for row in by_text["hits"]], [(ids["take_1.mp4"], 0.0, 6.0)])   # day is not night; interior has no night label
        self.assertEqual(by_text["hits"][0]["status"], "proxy")                  # the viewed night label is confirmed; the luma proxy is named as one
        self.assertTrue(any(why.startswith("light:") for why in by_text["hits"][0]["why"]))
        self.assertEqual(by_text["unknown"]["by_reason"], {"no label observation covers this span": 6.0})   # the muted clip cannot satisfy the hard label
        soft = self.query([{"type": "label", "labels": ["night"], "hard": False}, {"type": "light", "max": 60, "hard": False, "proxy": "night"}])
        by_source = {row["source"]: row for row in soft["hits"]}
        self.assertEqual((by_source[ids["take_1.mp4"]]["status"], by_source[ids["take_1.mp4"]]["score"]), ("proxy", 0.75))
        self.assertEqual((by_source[ids["take_4.mp4"]]["status"], by_source[ids["take_4.mp4"]]["score"]), ("unknown", 0.25))   # soft: kept, never excluded
        fallback = self.query([{"type": "light", "max": 60, "hard": False, "proxy": "night"}])
        self.assertEqual({(row["source"], row["status"]) for row in fallback["hits"] if row["score"] > 0},
                         {(ids["take_1.mp4"], "proxy"), (ids["take_4.mp4"], "proxy"), (ids["take_3.mp4"], "proxy")})   # without labels: proxies, named as such
        without = self.query([{"type": "source", "ids": [ids["take_1.mp4"]], "negate": True}, {"type": "label", "labels": ["night"], "hard": False}])
        self.assertNotIn(ids["take_1.mp4"], {row["source"] for row in without["hits"]})   # exclusion removes the source from every span
        # take_4 has no label and no other predicate: nothing answers yes, so it is unknown, never a hit (C11)
        self.assertNotIn(ids["take_4.mp4"], {row["source"] for row in without["hits"]})
        self.assertIn("no predicate answered yes: label: unknown, no label observation covers this span", without["unknown"]["by_reason"])
        sound = self.query([{"type": "sound", "max": -6}])
        self.assertFalse([row for row in sound["hits"] if row["source"] == ids["take_3.mp4"]])   # muted: silence is not measured
        self.assertIn("no audio stream: silence is not measured", sound["unknown"]["by_reason"])

    @unittest.skipUnless(HAVE_FFMPEG, "FFmpeg and ffprobe are needed for media tests")
    def test_real_tones_give_silence_where_the_tone_is_quiet_and_no_audio_is_not_silence(self):
        wav(self.media / "talk.wav", TONES)
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=25:duration=2", "-an",
                        "-c:v", "mpeg4", "-q:v", "6", str(self.media / "mute.mp4")], check=True, timeout=120)
        self.bridge.call("cutbridge_index", {"action": "scan", "workspace": str(self.ws), "request": {"roots": [str(self.media)]}})
        self.bridge.call("cutbridge_index", {"action": "analyze", "workspace": str(self.ws), "request": {"kinds": ["sound"], "levels": ["signal"]}})
        talk = index.source_id(hashlib.sha256((self.media / "talk.wav").read_bytes()).hexdigest())   # analysis names a file by its bytes
        quiet = self.query([{"type": "silence", "present": True}], limit=200)
        midpoints = [(hit["start"] + hit["end"]) / 2 for hit in quiet["hits"] if hit["source"] == talk]
        self.assertTrue(midpoints)
        self.assertTrue(all(1.0 <= m <= 2.0 or 4.0 <= m <= 6.0 for m in midpoints), midpoints)
        self.assertTrue(any(1.0 <= m <= 2.0 for m in midpoints) and any(4.0 <= m <= 6.0 for m in midpoints))
        loud = self.query([{"type": "sound", "min": -30}], limit=200)
        loud_mid = [(h["start"] + h["end"]) / 2 for h in loud["hits"] if h["source"] == talk]
        self.assertTrue(all(0.0 <= m <= 1.0 or 2.0 <= m <= 4.0 for m in loud_mid), loud_mid)
        self.assertIn("no audio stream: silence is not measured", quiet["unknown"]["by_reason"])
        # the silences cut the 5 s block: a level for a part of a block is unknown, not the block's level (search.py:279)
        self.assertIn(f"span shorter than its {analysis.BLOCK_SECONDS} s sound block: no level for it", loud["unknown"]["by_reason"])

    def test_a_span_that_no_predicate_answers_yes_is_no_hit(self):
        self.seed([("quiet", clock(10), [shot(0, 10), sound(0, 10, rms=-20.0)])])
        reply = self.query([{"type": "sound", "min": -3, "hard": False}])
        self.assertEqual(reply["hits"], [])
        self.assertEqual(list(reply["rejected"]["by_reason"]), ["rejected: no predicate answered yes"])

    def test_a_span_with_no_level_of_its_own_inside_a_block_is_unknown(self):
        self.seed([("block", clock(10), [shot(0, 3), shot(3, 10), sound(0, 10, rms=-5.0)])])
        reply = self.query([{"type": "sound", "min": -12, "hard": False}])
        self.assertEqual(reply["hits"], [])
        self.assertTrue(any(f"span shorter than its {analysis.BLOCK_SECONDS} s sound block: no level for it" in reason
                            for reason in reply["unknown"]["by_reason"]), reply["unknown"])

    def test_a_picture_span_that_failed_to_decode_is_unknown_not_a_shaky_shot(self):
        ids = self.seed([("failed", clock(4), [shot(0, 4, flags=())])])
        with index.open_index(self.bridge_ws(), create=True) as idx, idx.write() as conn:
            index._insert_observation(conn, "unreadable:0", ids[0], {"kind": "unreadable", "start": 0.0, "end": 4.0, "stream": 0,
                                                                     "value": {"reason": "decode failed"}, "origin": "measured",
                                                                     "confidence": None}, "unit", "picture@2")
        reply = self.query([{"type": "flag", "flags": ["shaky"], "present": False}])
        self.assertEqual(reply["hits"], [])
        self.assertIn("picture unreadable here", reply["unknown"]["by_reason"])

    @unittest.skipUnless(HAVE_FFMPEG, "FFmpeg and ffprobe are needed for media tests")
    def test_late_sound_gives_highlight_anchors_and_search_spans_in_file_seconds_on_the_picture_frame(self):
        # Same fixture as the index test: a white flash at file second 2.0 (frame 50 at 25 fps), a click at stream 1.3 s = file 2.0 s.
        wav(self.root / "late_tone.wav", [(1.3, 0), (0.05, 1000), (4.65, 0)])
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=0x202020:size=320x180:rate=25:duration=2",
                        "-f", "lavfi", "-i", "color=c=white:size=320x180:rate=25:duration=0.2", "-f", "lavfi", "-i",
                        "color=c=0x202020:size=320x180:rate=25:duration=3.8", "-itsoffset", "0.7", "-i", str(self.root / "late_tone.wav"),
                        "-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1:a=0[v]", "-map", "[v]", "-map", "3:a", "-c:v", "mpeg4", "-q:v", "6",
                        "-c:a", "pcm_s16le", "-shortest", str(self.media / "late.mkv")], check=True, timeout=120)
        srt = self.root / "late.srt"
        srt.write_text("1\n00:00:02,000 --> 00:00:02,800\nHello there.\n", encoding="utf-8")
        self.bridge_index("scan", roots=[str(self.media)])
        self.bridge_index("analyze", levels=["signal"], kinds=["picture", "sound"])
        source = self.bridge_index("sources")["sources"][0]["id"]
        self.bridge_index("transcript", source=source, srt=str(srt))
        ranked = self.bridge.call("cutbridge_highlights", {"action": "rank", "workspace": str(self.ws),
                                                           "request": {"recipe": "gaming@1", "sources": [source]}})
        anchors = [cand for cand in ranked["candidates"] if abs(cand["anchor"] - 2.0) <= 0.05]
        self.assertTrue(anchors, ranked["candidates"])                                        # the click and the cue give an anchor at file second 2.0
        for cand in anchors:
            self.assertLess(cand["start"], 2.0)
            self.assertGreater(cand["end"], 2.0)
            self.assertEqual(round(cand["anchor"] * 25), 50)                                  # the picture frame of the flash
        self.assertFalse([cand for cand in ranked["candidates"] if abs(cand["anchor"] - 1.3) <= 0.05 or abs(cand["anchor"] - 2.7) <= 0.05])
        bright = self.query([{"type": "light", "min": 170, "hard": True}])
        white = [hit for hit in bright["hits"] if abs(hit["start"] - 2.0) <= 0.05]
        self.assertEqual([hit["frame"] for hit in white], [50])


if __name__ == "__main__":
    unittest.main()
