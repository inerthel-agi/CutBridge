"""Revision comparison (lot I): snapshots from project reads, matching, alignment, diff, measured pictures and sound, and the actions.

Timelines are written by hand, so every expected change is known before the code runs. Picture and sound tests use FFmpeg-made media
with known shifts and gains; they are skipped when FFmpeg is missing.
"""

import array
import json
import math
import os
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fractions import Fraction

from cutbridge import clocks, direction, records
from cutbridge import revision_compare as rc
from cutbridge.bridge import Bridge
from cutbridge.schemas import ToolError, validate

HAVE_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
ROOT = Path(__file__).resolve().parents[1]
TOKEN, OTHER_TOKEN = "ab" * 16, "cd" * 16
REV, REV2 = "0" * 16, "1" * 16
TICK = 10_000_000
SOUND_RATE = 8000


def key(time, kind="Linear", corner=0):
    """One pan/crop keyframe as the connector gives it (motion.keyframes)."""
    return {"time": time, "type": kind, "smoothness": 0, "rotation": 0, "top_left": [corner, 0], "top_right": [1920, 0],
            "bottom_right": [1920, 1080], "bottom_left": [0, 1080]}


def clip(event_id, track, start, duration, path="clip-a.mp4", offset=0.0, keyframes=None, **extra):
    """One event in the shape of a detail read (connector 1.5 fields included)."""
    base = {"event_id": event_id, "track_index": track, "start": start, "duration": duration, "path": path, "offset": offset,
            "playback_rate": 1.0, "mute": False, "gain_db": 0.0, "fade_in": 0.0, "fade_in_curve": "linear", "fade_out": 0.0,
            "fade_out_curve": "linear", "locked": False, "group": 0, "effects": [], "motion": {"keyframes": keyframes or []},
            "velocity": None, "transition_in": None, "transition_out": None, "normalize": False, "resample_mode": "linear"}
    return {**base, **extra}


def read(events, token=TOKEN, revision=REV, markers=None, regions=None, track_fields=None):
    """One get_project reply: video track 0, audio track 1, in the connector's detail shape. `track_fields` overrides a track's keys."""
    tracks = [{"track_index": 0, "type": "video", "name": "V1", "mute": False, "solo": False, "effects": [], "composite_mode": "SrcAlpha",
               "composite_level": 1, "adjustment": False, "track_motion": [], "events": []},
              {"track_index": 1, "type": "audio", "name": "A1", "mute": False, "solo": False, "volume_db": 0, "volume_envelope": None,
               "effects": [], "events": []}]
    for event in events:
        tracks[event["track_index"]]["events"].append(event)
    for index, fields in (track_fields or {}).items():
        tracks[index].update(fields)
    reply = {"project_token": token, "revision": revision, "tracks": tracks, "matched_events": len(events), "returned_events": len(events),
             "next_offset": None, "truncated": False, "tracks_truncated": False}
    if markers is not None or regions is not None:
        reply["markers"] = {"marker_count": len(markers or []), "region_count": len(regions or []), "markers": markers or [], "regions": regions or []}
    return [reply]


def stacked(events, layout, token=TOKEN, revision=REV):
    """One get_project reply with the given tracks, (index, type, name) each, and the events on them."""
    tracks = [{"track_index": i, "type": kind, "name": name, "mute": False, "solo": False, "effects": [], "events": []} for i, kind, name in layout]
    for event in events:
        next(t for t in tracks if t["track_index"] == event["track_index"])["events"].append(event)
    return [{"project_token": token, "revision": revision, "tracks": tracks, "matched_events": len(events), "returned_events": len(events),
             "next_offset": None, "truncated": False, "tracks_truncated": False}]


def snap(reads, **options):
    return rc.snapshot_from_reads(reads, **options)


def diff(before, after, **options):
    return rc._report(snap(before), snap(after), **options)


def kinds(report):
    return sorted(c["kind"] for c in report["changes"])


def only(report, kind):
    found = [c for c in report["changes"] if c["kind"] == kind]
    assert len(found) == 1, (kind, [c["kind"] for c in report["changes"]])
    return found[0]


BASE = [clip("a", 0, 0.0, 4.0), clip("b", 0, 4.0, 4.0, path="clip-b.mp4"), clip("c", 0, 8.0, 4.0, path="clip-c.mp4"),
        clip("m", 1, 0.0, 12.0, path="music.wav")]


class SnapshotAndAlignment(unittest.TestCase):
    def test_identical_copy_has_an_empty_diff_and_proven_dimensions(self):
        report = diff(read(BASE, markers=[]), read(BASE, markers=[]))   # markers reported (none): proven
        self.assertEqual(report["changes"], [])
        self.assertEqual(report["verdict"], "no_change")
        self.assertTrue(report["identical_proven"])
        self.assertEqual(report["unchanged"][0]["from"], "0")
        self.assertEqual(report["coverage"]["timing"]["status"], "proven")

    def test_a_reopened_copy_with_new_ids_matches_by_content(self):
        renamed = [dict(e, event_id=str(900 + i)) for i, e in enumerate(BASE)]
        report = diff(read(BASE), read(renamed, token=OTHER_TOKEN, revision=REV2))
        self.assertEqual(report["changes"], [])
        self.assertEqual(report["matches"]["pairs"], 4)
        self.assertEqual(report["matches"]["confidence"]["high"], 4)

    def test_an_opener_is_one_added_event_and_one_ripple_moving_the_rest(self):
        opener = [clip("o", 0, 0.0, 2.0, path="opener.mp4"), clip("a", 0, 2.0, 4.0), clip("b", 0, 6.0, 4.0, path="clip-b.mp4"),
                  clip("c", 0, 10.0, 4.0, path="clip-c.mp4"), clip("m", 1, 2.0, 12.0, path="music.wav")]
        report = diff(read(BASE), read(opener))
        self.assertEqual(kinds(report), ["added", "ripple"])
        ripple = only(report, "ripple")
        self.assertEqual(ripple["detail"]["delta_seconds"], 2.0)
        self.assertEqual(ripple["detail"]["inserted"], ["o"])
        self.assertEqual(ripple["events"], ["a", "b", "c", "m"])
        self.assertEqual([s["delta"] for s in report["alignment"]], [2.0])
        self.assertEqual(report["alignment"][0]["cause"], "ripple")

    def test_the_opener_is_also_one_cause_after_a_reopen(self):
        opener = [clip("o", 0, 0.0, 2.0, path="opener.mp4"), clip("a", 0, 2.0, 4.0), clip("b", 0, 6.0, 4.0, path="clip-b.mp4"),
                  clip("c", 0, 10.0, 4.0, path="clip-c.mp4"), clip("m", 1, 2.0, 12.0, path="music.wav")]
        report = diff(read(BASE), read(opener, token=OTHER_TOKEN, revision=REV2))
        self.assertEqual(kinds(report), ["added", "ripple"])
        self.assertEqual(only(report, "ripple")["detail"]["delta_seconds"], 2.0)

    def test_a_removed_middle_clip_is_removed_and_closes_the_gap_as_one_ripple(self):
        after = [clip("a", 0, 0.0, 4.0), clip("c", 0, 4.0, 4.0, path="clip-c.mp4"), clip("m", 1, 0.0, 12.0, path="music.wav")]
        report = diff(read(BASE), read(after))
        self.assertEqual(kinds(report), ["removed", "ripple"])
        self.assertEqual(only(report, "removed")["events"], ["b"])
        self.assertEqual(only(report, "ripple")["detail"]["delta_seconds"], -4.0)
        self.assertEqual(only(report, "ripple")["detail"]["removed"], ["b"])

    def test_reversing_the_direction_swaps_added_and_removed_and_flips_the_shift(self):
        after = [clip("a", 0, 0.0, 4.0), clip("c", 0, 4.0, 4.0, path="clip-c.mp4"), clip("m", 1, 0.0, 12.0, path="music.wav")]
        forward, backward = diff(read(BASE), read(after)), diff(read(after), read(BASE))
        self.assertEqual(kinds(backward), ["added", "ripple"])
        self.assertEqual(only(backward, "ripple")["detail"]["delta_seconds"], 4.0)
        self.assertEqual(only(backward, "ripple")["detail"]["inserted"], ["b"])
        self.assertEqual(only(forward, "ripple")["detail"]["delta_seconds"], -4.0)

    def test_a_shift_without_material_is_an_unexplained_shift_not_a_ripple(self):
        after = [clip("a", 0, 0.0, 4.0), clip("b", 0, 4.0, 4.0, path="clip-b.mp4"), clip("c", 0, 9.5, 4.0, path="clip-c.mp4"),
                 clip("m", 1, 0.0, 12.0, path="music.wav")]
        report = diff(read(BASE), read(after))
        self.assertEqual(kinds(report), ["shift"])
        self.assertEqual(only(report, "shift")["detail"]["delta_seconds"], 1.5)
        self.assertEqual(only(report, "shift")["confidence"], "medium")

    def test_a_trim_inside_a_ripple_stays_visible_beside_it(self):
        after = [clip("o", 0, 0.0, 2.0, path="opener.mp4"), clip("a", 0, 2.0, 4.0), clip("b", 0, 6.0, 3.0, path="clip-b.mp4"),
                 clip("c", 0, 10.0, 4.0, path="clip-c.mp4"), clip("m", 1, 2.0, 12.0, path="music.wav")]
        report = diff(read(BASE), read(after))
        self.assertEqual(kinds(report), ["added", "ripple", "trimmed"])
        trim = only(report, "trimmed")
        self.assertEqual(trim["events"], ["b"])
        self.assertEqual(trim["detail"]["duration_ticks"], -TICK)
        self.assertTrue(trim["detail"]["within_ripple"])
        self.assertEqual(only(report, "ripple")["detail"]["delta_seconds"], 2.0)

    def test_a_speed_change_ends_the_offset_run_and_its_trim_moves_the_rest(self):
        after = [clip("a", 0, 0.0, 4.0), clip("b", 0, 4.0, 2.0, path="clip-b.mp4", playback_rate=2.0),
                 clip("c", 0, 6.0, 4.0, path="clip-c.mp4"), clip("m", 1, 0.0, 12.0, path="music.wav")]
        report = diff(read(BASE), read(after))
        self.assertEqual(kinds(report), ["retimed", "ripple", "trimmed"])
        self.assertEqual(only(report, "ripple")["events"], ["c"])
        self.assertEqual(only(report, "ripple")["detail"]["trimmed"], ["b"])
        self.assertGreaterEqual(len(report["alignment"]), 3)

    def test_a_reordering_is_a_move_and_the_clip_passed_over_is_one_ripple(self):
        swapped = [clip("b", 0, 0.0, 4.0, path="clip-b.mp4"), clip("a", 0, 4.0, 4.0), clip("c", 0, 8.0, 4.0, path="clip-c.mp4"),
                   clip("m", 1, 0.0, 12.0, path="music.wav")]
        report = diff(read(BASE), read(swapped))
        self.assertEqual(kinds(report), ["moved", "ripple"])
        self.assertEqual(only(report, "moved")["events"], ["a"])
        self.assertEqual(only(report, "ripple")["events"], ["b"])
        self.assertEqual(only(report, "ripple")["detail"]["removed"], ["a"])
        self.assertEqual(only(report, "ripple")["detail"]["delta_seconds"], -4.0)

    def test_a_split_is_one_to_many_and_a_merge_is_many_to_one(self):
        whole = [clip("x", 0, 0.0, 10.0, path="long.mp4")]
        parts = [clip("x1", 0, 0.0, 5.0, path="long.mp4"), clip("x2", 0, 5.0, 5.0, path="long.mp4", offset=5.0)]
        split = diff(read(whole), read(parts, token=OTHER_TOKEN, revision=REV2))
        self.assertEqual(kinds(split), ["split"])
        self.assertEqual(only(split, "split")["events"], ["x", "x1", "x2"])
        merged = diff(read(parts), read(whole, token=OTHER_TOKEN, revision=REV2))
        self.assertEqual(kinds(merged), ["merged"])
        self.assertEqual(only(merged, "merged")["events"], ["x", "x1", "x2"])

    def test_indistinguishable_repeats_stay_ambiguous(self):
        # Two identical clips with the same neighbours (none) and one remaining after the reopen: which one went is unknowable.
        before = [clip("p", 0, 0.0, 4.0, path="loop.mp4"), clip("q", 0, 4.0, 4.0, path="loop.mp4")]
        after = [clip("p", 0, 0.0, 4.0, path="loop.mp4")]
        report = diff(read(before), read(after, token=OTHER_TOKEN, revision=REV2))
        self.assertEqual(kinds(report), ["added", "removed", "removed"])
        self.assertTrue(all(c["confidence"] == "low" and c["status"] == "unresolved" for c in report["changes"]))
        self.assertEqual(report["verdict"], "unresolved")
        self.assertEqual(report["matches"]["ambiguous"], 3)

    def test_a_reopened_project_tells_identical_repeats_apart_by_their_track_role(self):
        layout = [(0, "video", "V1"), (1, "video", "V2")]
        before = stacked([clip("p", 0, 0.0, 4.0, path="loop.mp4"), clip("q", 1, 0.0, 4.0, path="loop.mp4")], layout)
        after = stacked([clip("p2", 0, 0.0, 4.0, path="loop.mp4"), clip("q2", 1, 0.0, 4.0, path="loop.mp4")], layout, token=OTHER_TOKEN, revision=REV2)
        report = diff(before, after)
        self.assertEqual(report["changes"], [])                             # each repeat met its own track, not the other one
        self.assertEqual(report["matches"]["pairs"], 2)
        self.assertEqual(report["matches"]["confidence"]["medium"], 2)      # a tie-break is weaker than a content match

    def test_a_reopen_with_changed_ids_repeats_and_a_split_matches_the_hand_labels(self):
        layout = [(0, "video", "V1"), (1, "video", "V2")]
        before = stacked([clip("x", 0, 0.0, 10.0, path="long.mp4"), clip("p", 1, 0.0, 4.0, path="loop.mp4"), clip("q", 1, 4.0, 4.0, path="loop.mp4")], layout)
        after = stacked([clip("x1", 0, 0.0, 5.0, path="long.mp4"), clip("x2", 0, 5.0, 5.0, path="long.mp4", offset=5.0),
                         clip("p2", 1, 0.0, 4.0, path="loop.mp4"), clip("q2", 1, 4.0, 4.0, path="loop.mp4")], layout, token=OTHER_TOKEN, revision=REV2)
        report = diff(before, after)
        self.assertEqual(kinds(report), ["split"], report["changes"])                  # hand label: x is split into x1 and x2, p and q are kept
        self.assertEqual(only(report, "split")["events"], ["x", "x1", "x2"])
        self.assertEqual((report["matches"]["groups"], report["matches"]["pairs"]), (3, 2))   # the split, and p with p2, q with q2
        self.assertEqual(report["matches"]["ambiguous"], 0)
        self.assertEqual(report["matches"]["confidence"]["medium"], 3)

    def test_two_named_tracks_that_differ_refuse_the_role_tie_break(self):
        before = stacked([clip("p", 0, 0.0, 4.0, path="loop.mp4"), clip("q", 1, 0.0, 4.0, path="loop.mp4")], [(0, "video", "Left"), (1, "video", "Right")])
        after = stacked([clip("p2", 0, 0.0, 4.0, path="loop.mp4"), clip("q2", 1, 0.0, 4.0, path="loop.mp4")], [(0, "video", "Top"), (1, "video", "Bottom")],
                        token=OTHER_TOKEN, revision=REV2)
        report = diff(before, after)
        self.assertEqual(report["matches"]["pairs"], 0)
        events = [c for c in report["changes"] if c["events"]]                # the track renames are reported apart, with no events
        self.assertEqual(sorted(c["status"] for c in events), ["unresolved"] * 4)

    def test_markers_move_with_their_span_or_are_reported(self):
        before = read(BASE, markers=[{"time": 2.0, "label": "cue"}, {"time": 6.0, "label": "end"}])
        after = read([clip("o", 0, 0.0, 2.0, path="opener.mp4"), clip("a", 0, 2.0, 4.0), clip("b", 0, 6.0, 4.0, path="clip-b.mp4"),
                      clip("c", 0, 10.0, 4.0, path="clip-c.mp4"), clip("m", 1, 2.0, 12.0, path="music.wav")],
                     markers=[{"time": 4.0, "label": "cue"}, {"time": 9.0, "label": "end"}])
        report = diff(before, after)
        marker = only(report, "marker")
        self.assertEqual(marker["detail"]["label"], "end")
        self.assertEqual(marker["detail"]["shift_ticks"], 3 * TICK)
        self.assertEqual(report["coverage"]["markers"]["status"], "proven")


class DiffKinds(unittest.TestCase):
    def check(self, changed, expected, before=None):
        base = before or [clip("a", 0, 0.0, 4.0), clip("b", 1, 0.0, 4.0, path="voice.wav")]
        after = [changed if e["event_id"] == changed["event_id"] else e for e in base]
        self.assertEqual(kinds(diff(read(base), read(after))), [expected])

    def test_each_attribute_is_its_own_kind(self):
        self.check(clip("a", 0, 0.0, 4.0, mute=True), "mute")
        self.check(clip("a", 0, 0.0, 4.0, locked=True), "lock")
        self.check(clip("b", 1, 0.0, 4.0, path="voice.wav", gain_db=-3.0), "gain")
        self.check(clip("a", 0, 0.0, 4.0, fade_in=0.5), "fade")
        self.check(clip("a", 0, 0.0, 4.0, fade_in_curve="smooth"), "fade")
        self.check(clip("a", 0, 0.0, 4.0, keyframes=[key(0.0, "Smooth")]), "animation")
        self.check(clip("a", 0, 0.0, 4.0, keyframes=[key(0.0, corner=5)]), "animation")   # one corner, same timing and type
        self.check(clip("a", 0, 0.0, 4.0, velocity=[{"time": 0, "speed": 1, "curve": "linear"}, {"time": 1, "speed": 0.5, "curve": "linear"}]), "retimed")

    def test_a_track_volume_envelope_is_one_envelope_change(self):
        points = [{"time": 0, "value": 1, "volume_db": 0, "curve": "Smooth"}, {"time": 3, "value": 0.25, "volume_db": -12, "curve": "Smooth"}]
        before = [clip("b", 1, 0.0, 4.0, path="voice.wav")]
        after = [dict(before[0])]
        report = diff(read(before, track_fields={1: {"volume_envelope": {"points": points}}}),
                      read(after, track_fields={1: {"volume_envelope": {"points": points[:1] + [dict(points[1], volume_db=-6)]}}}))
        self.assertEqual(kinds(report), ["envelope"])
        self.assertEqual(only(report, "envelope")["tracks"], [1])

    def test_track_effects_and_compositing_are_compared_by_track(self):
        chain = [{"index": 0, "plugin": "Track EQ", "preset": None, "bypass": False}]
        before = [clip("b", 1, 0.0, 4.0, path="voice.wav")]
        report = diff(read(before, track_fields={1: {"effects": chain}}),
                      read(before, track_fields={1: {"effects": [dict(chain[0], bypass=True)]}}))
        self.assertEqual(kinds(report), ["effect"])
        self.assertEqual(only(report, "effect")["tracks"], [1])
        report = diff(read(before), read(before, track_fields={0: {"composite_mode": "Add"}}))
        self.assertEqual(kinds(report), ["effect"])

    def test_smoothness_alone_and_effect_order_alone_are_each_visible(self):
        smooth = dict(key(0.0), smoothness=50)
        report = diff(read([clip("a", 0, 0.0, 4.0, keyframes=[key(0.0)])]), read([clip("a", 0, 0.0, 4.0, keyframes=[smooth])]))
        self.assertEqual(kinds(report), ["animation"])
        chain = [{"index": 0, "plugin": "Blur", "preset": None, "bypass": False}, {"index": 1, "plugin": "Invert", "preset": None, "bypass": False}]
        swapped = [dict(chain[1], index=0), dict(chain[0], index=1)]
        report = diff(read([clip("a", 0, 0.0, 4.0, effects=chain)]), read([clip("a", 0, 0.0, 4.0, effects=swapped)]))
        self.assertEqual(kinds(report), ["effect"])
        self.assertEqual(only(report, "effect")["detail"]["chain"], [["Blur", "Invert"], ["Invert", "Blur"]])

    def test_a_changed_corner_of_one_keyframe_is_an_animation_change(self):
        report = diff(read([clip("a", 0, 0.0, 4.0, keyframes=[key(0.0), key(2.0)])]),
                      read([clip("a", 0, 0.0, 4.0, keyframes=[key(0.0), key(2.0, corner=7)])]))
        self.assertEqual(kinds(report), ["animation"])
        self.assertEqual(only(report, "animation")["detail"]["first_difference"], 1)

    def test_a_speed_ramp_ends_the_offset_run(self):
        ramp = [{"time": 0, "speed": 1, "curve": "linear"}, {"time": 1, "speed": 0.5, "curve": "linear"}]
        after = [clip("a", 0, 0.0, 4.0), clip("b", 0, 4.0, 4.0, path="clip-b.mp4", velocity=ramp), clip("c", 0, 8.0, 4.0, path="clip-c.mp4"),
                 clip("m", 1, 0.0, 12.0, path="music.wav")]
        report = diff(read(BASE), read(after))
        self.assertEqual(kinds(report), ["retimed"])
        self.assertTrue(all(s["delta"] == 0 for s in report["alignment"]))

    def test_effects_and_luts_are_separate_from_timing(self):
        chain = [{"plugin": "blur", "bypass": False, "fingerprint": "1" * 16, "lut_sha256": None}]
        before = [clip("a", 0, 0.0, 4.0, effects=chain)]
        self.assertEqual(kinds(diff(read(before), read([clip("a", 0, 0.0, 4.0, effects=[dict(chain[0], bypass=True)])]))), ["effect"])
        self.assertEqual(kinds(diff(read(before), read([clip("a", 0, 0.0, 4.0, effects=[dict(chain[0], fingerprint="2" * 16)])]))), ["effect"])
        lut = [{"plugin": "lut", "bypass": False, "fingerprint": "3" * 16, "lut_sha256": "a" * 64}]
        lut_before = [clip("a", 0, 0.0, 4.0, effects=lut)]
        self.assertEqual(kinds(diff(read(lut_before), read([clip("a", 0, 0.0, 4.0, effects=[dict(lut[0], lut_sha256="b" * 64)])]))), ["lut"])

    def test_a_lut_is_compared_by_its_content_not_its_path(self):
        cube = "TITLE test\nLUT_3D_SIZE 2\n" + "\n".join(f"{r} {g} {b}" for b in (0.0, 1.0) for g in (0.0, 1.0) for r in (0.0, 1.0)) + "\n"
        with tempfile.TemporaryDirectory() as folder:
            paths = {}
            for name, text in (("first", cube), ("copy", cube), ("other", cube.replace("1.0 1.0 1.0", "0.9 1.0 1.0"))):
                paths[name] = Path(folder, name, "grade.cube")
                paths[name].parent.mkdir()
                paths[name].write_text(text, encoding="utf-8")

            def lut(path):
                return [clip("a", 0, 0.0, 4.0, effects=[{"plugin": "lut", "bypass": False, "fingerprint": "3" * 16, "lut_path": str(path)}])]
            self.assertEqual(diff(read(lut(paths["first"])), read(lut(paths["copy"])))["changes"], [])
            self.assertEqual(kinds(diff(read(lut(paths["first"])), read(lut(paths["other"])))), ["lut"])

    def test_a_lut_that_cannot_be_read_leaves_effects_unverified(self):
        missing = str(Path(tempfile.gettempdir(), "cutbridge-no-such-folder", "absent.cube"))
        named = [clip("a", 0, 0.0, 4.0, effects=[{"plugin": "lut", "bypass": False, "fingerprint": "3" * 16, "lut_path": missing}])]
        bare = [clip("a", 0, 0.0, 4.0, effects=[{"plugin": "lut", "bypass": False, "fingerprint": "3" * 16}])]
        for chain in (named, bare):   # a LUT that names no readable file, and a LUT effect that names no file at all
            report = diff(read(chain), read(chain))
            self.assertEqual(report["coverage"]["effects"]["status"], "unverified")
            self.assertIn("LUT file could not be read", " ".join(report["unverified"]))

    def test_a_lut_file_that_becomes_unreadable_is_unverified_and_not_a_change(self):
        cube = "TITLE test\nLUT_3D_SIZE 2\n" + "\n".join(f"{r} {g} {b}" for b in (0.0, 1.0) for g in (0.0, 1.0) for r in (0.0, 1.0)) + "\n"
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "grade.cube")
            path.write_text(cube, encoding="utf-8")

            def lut(where):
                return [clip("a", 0, 0.0, 4.0, effects=[{"plugin": "lut", "bypass": False, "fingerprint": "3" * 16, "lut_path": str(where)}])]
            for before, after in ((path, Path(folder, "gone.cube")), (Path(folder, "gone.cube"), path)):   # either direction
                report = diff(read(lut(before)), read(lut(after)))
                self.assertEqual(report["changes"], [], "an unread file is no evidence that the grade changed")
                self.assertEqual(report["coverage"]["effects"]["status"], "unverified")
                self.assertIn("LUT file could not be read", " ".join(report["unverified"]))

    def test_an_interpolation_change_alone_is_an_animation_change(self):
        before = read([clip("a", 0, 0.0, 4.0, keyframes=[key(0.0, "Linear"), key(4.0, "Linear")])])
        after = read([clip("a", 0, 0.0, 4.0, keyframes=[key(0.0, "Linear"), key(4.0, "Smooth")])])
        self.assertEqual(kinds(diff(before, after)), ["animation"])

    def test_a_lut_file_is_read_once_per_capture(self):
        cube = "TITLE test\nLUT_3D_SIZE 2\n" + "\n".join(f"{r} {g} {b}" for b in (0.0, 1.0) for g in (0.0, 1.0) for r in (0.0, 1.0)) + "\n"
        lut = {"plugin": "lut", "bypass": False, "fingerprint": "3" * 16}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "grade.cube")
            path.write_text(cube, encoding="utf-8")
            events = [clip(name, 0, start, 4.0, effects=[dict(lut, lut_path=str(path))]) for name, start in (("a", 0.0), ("b", 4.0), ("c", 8.0))]
            expected = rc.fx.read_lut(str(path))["sha256"]
            with patch.object(rc.fx, "read_lut", wraps=rc.fx.read_lut) as reader:
                found = snap(read(events))
        self.assertEqual(reader.call_count, 1)
        self.assertEqual(found["rows"][0]["effects"][0]["lut"], expected)

    def test_a_split_or_merge_in_one_project_is_one_to_many(self):
        before, after = [clip("a", 0, 0.0, 8.0)], [clip("a1", 0, 0.0, 4.0), clip("a2", 0, 4.0, 4.0, offset=4.0)]
        self.assertEqual(kinds(diff(read(before), read(after))), ["split"])
        self.assertEqual(kinds(diff(read(after), read(before))), ["merged"])

    def test_a_split_that_keeps_the_left_id_is_one_to_many_in_one_project(self):
        # The connector keeps the left part's event id when it splits (Actions.cs SplitEvent) and gives the right part a new id.
        whole, parts = [clip("a", 0, 0.0, 8.0)], [clip("a", 0, 0.0, 4.0), clip("n", 0, 4.0, 4.0, offset=4.0)]
        split = diff(read(whole), read(parts))
        self.assertEqual(kinds(split), ["split"])
        self.assertEqual(set(only(split, "split")["events"]), {"a", "n"})
        merged = diff(read(parts), read(whole))
        self.assertEqual(kinds(merged), ["merged"])
        self.assertEqual(set(only(merged, "merged")["events"]), {"a", "n"})

    def test_a_bake_receipt_beside_a_clip_is_compared_by_its_chain(self):
        # cutbridge_fx_bake writes <clip>.json beside each clip: the same clip with a new LUT in its chain is an effect change.
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            clip_path = str(Path(folder) / "baked.fx-0123.mp4")

            def receipt(lut):
                chain = [{"effect": "lut", "version": 1, "anchor_frame": 0, "params": {"path": "grade.cube", "sha256": lut, "bytes": 9}}]
                Path(folder, "baked.fx-0123.json").write_text(json.dumps({"kind": "fx_bake", "key": "0123", "frames": 30, "chain": chain}), "utf-8")
            receipt("aa" * 32)
            before = snap(read([clip("a", 0, 0.0, 4.0, path=clip_path)]))
            receipt("bb" * 32)
            after = snap(read([clip("a", 0, 0.0, 4.0, path=clip_path)], token=TOKEN))
            report = rc._report(before, after)
            self.assertEqual(kinds(report), ["effect"])
            self.assertEqual(only(report, "effect")["detail"]["bake"], {"chain_sha256": [before["rows"][0]["bake"]["chain_sha256"],
                                                                                       after["rows"][0]["bake"]["chain_sha256"]]})
            Path(folder, "baked.fx-0123.json").write_text("{not json", "utf-8")   # a receipt that cannot be read leaves effects unverified
            unreadable = rc._report(before, snap(read([clip("a", 0, 0.0, 4.0, path=clip_path)])))
            self.assertEqual(kinds(unreadable), [])
            self.assertIn("a: effects unknown", unreadable["unverified"])
            Path(folder, "baked.fx-0123.json").unlink()                           # and so does one that is gone: nothing is proven identical
            removed = rc._report(before, snap(read([clip("a", 0, 0.0, 4.0, path=clip_path)])))
            self.assertIn("a: effects unknown", removed["unverified"])

    def test_the_counts_are_kept_per_track_domain_and_origin(self):
        opener = [clip("o", 0, 0.0, 2.0, path="opener.mp4"), clip("a", 0, 2.0, 4.0), clip("b", 0, 6.0, 4.0, path="clip-b.mp4"),
                  clip("c", 0, 10.0, 4.0, path="clip-c.mp4"), clip("m", 1, 2.0, 12.0, path="music.wav")]
        changes = diff(read(BASE), read(opener))["changes"]
        counts = rc._counts_by(changes)
        self.assertEqual(sum(counts["by_domain"].values()), len(changes))
        self.assertEqual(sum(counts["by_origin"].values()), len(changes))
        self.assertEqual(counts["by_origin"], {"unexpected": len(changes)})   # no intended changes: every change is unexpected
        self.assertGreaterEqual(counts["by_sequence"]["0"], 1)

    def test_an_envelope_point_curve_change_is_an_envelope_change(self):
        def envelope(curve):
            return {"points": [{"time": 0.0, "volume_db": 0.0, "curve": curve}]}
        report = diff(read(BASE, track_fields={1: {"volume_envelope": envelope("linear")}}), read(BASE, track_fields={1: {"volume_envelope": envelope("smooth")}}))
        self.assertEqual(kinds(report), ["envelope"])

    def test_compare_filters_select_by_sequence_domain_and_origin(self):
        opener = [clip("o", 0, 0.0, 2.0, path="opener.mp4"), clip("a", 0, 2.0, 4.0), clip("b", 0, 6.0, 4.0, path="clip-b.mp4"),
                  clip("c", 0, 10.0, 4.0, path="clip-c.mp4"), clip("m", 1, 2.0, 12.0, path="music.wav")]
        intended = {"changes": [{"id": "open", "kind": "added", "statement": "add the opener", "event_ids": ["o"]}]}
        changes = diff(read(BASE), read(opener), intended=intended)["changes"]
        self.assertTrue(any(c["status"] == "expected" for c in changes) and any(c["status"] == "unexpected" for c in changes))
        for wanted, keep in (({"origin": "expected"}, lambda c: c["status"] == "expected"), ({"domain": "timing"}, lambda c: c["dimension"] == "timing"),
                             ({"sequence": 1}, lambda c: 1 in c["tracks"])):
            picked = [c["id"] for c in changes if rc._selected(c, wanted)]
            self.assertEqual(picked, [c["id"] for c in changes if keep(c)], wanted)
            self.assertTrue(picked, wanted)
        unexpected_ripple = [c for c in changes if rc._selected(c, {"origin": "unexpected", "domain": "timing", "sequence": 1})]
        self.assertIn("ripple", [c["kind"] for c in unexpected_ripple])

    def test_a_group_partner_left_out_is_a_group_change(self):
        before = [clip("a", 0, 0.0, 4.0, group=1), clip("b", 1, 0.0, 4.0, path="voice.wav", group=1)]
        after = [clip("a", 0, 0.0, 4.0, group=1), clip("b", 1, 0.0, 4.0, path="voice.wav", group=0)]
        report = diff(read(before), read(after))
        self.assertEqual(kinds(report), ["group", "group"])   # each side of the broken group reports it

    def test_an_unreported_value_is_never_a_change(self):
        before = [clip("b", 1, 0.0, 4.0, path="voice.wav")]
        without = [dict(e) for e in before]
        without[0].pop("gain_db")
        report = diff(read(without), read([clip("b", 1, 0.0, 4.0, path="voice.wav", gain_db=-3.0)]))
        self.assertEqual(report["changes"], [])
        self.assertEqual(report["coverage"]["gain"]["status"], "unverified")
        self.assertIn("gain", " ".join(report["unverified"]))

    def test_opaque_effect_state_is_always_named_unverified(self):
        report = diff(read([clip("a", 0, 0.0, 4.0, effects=[{"plugin": "blur", "bypass": False, "fingerprint": "1" * 16}])]),
                      read([clip("a", 0, 0.0, 4.0, effects=[{"plugin": "blur", "bypass": False, "fingerprint": "1" * 16}])]))
        self.assertTrue(any("internal settings" in note for note in report["unverified"]))


class Intentions(unittest.TestCase):
    def setUp(self):
        self.opener = [clip("o", 0, 0.0, 2.0, path="opener.mp4"), clip("a", 0, 2.0, 4.0), clip("b", 0, 6.0, 4.0, path="clip-b.mp4"),
                       clip("c", 0, 10.0, 4.0, path="clip-c.mp4"), clip("m", 1, 2.0, 12.0, path="music.wav", mute=True)]

    def test_expected_unexpected_and_missing_are_separated_by_scope(self):
        intended = {"changes": [{"id": "open", "kind": "added", "statement": "add the opener", "event_ids": ["o"]},
                                {"id": "ripple", "kind": "ripple", "statement": "move the rest", "track_index": 0},
                                {"id": "grade", "kind": "gain", "statement": "lower clip c", "event_ids": ["c"]}]}
        report = diff(read(BASE), read(self.opener), intended=intended)
        by_kind = {c["kind"]: c["status"] for c in report["changes"]}
        self.assertEqual(by_kind, {"added": "expected", "ripple": "expected", "mute": "unexpected"})
        self.assertEqual(report["counts"], {"changes": 3, "expected": 2, "unexpected": 1, "unresolved": 0, "missing": 1})
        self.assertEqual([m["id"] for m in report["missing"]], ["grade"])
        self.assertEqual(report["verdict"], "unexpected")

    def test_the_documented_example_is_expected_only_when_both_statements_are_given(self):
        after = [clip("a", 0, 0.0, 4.0), clip("c", 0, 4.0, 4.0, path="clip-c.mp4"), clip("m", 1, 0.0, 12.0, path="music.wav")]
        intended = {"changes": [{"id": "drop", "kind": "removed", "statement": "drop b", "event_ids": ["b"]},
                                {"id": "close", "kind": "ripple", "statement": "close the gap", "track_index": 0}]}
        report = diff(read(BASE), read(after), intended=intended)
        self.assertEqual(report["verdict"], "expected_only")
        self.assertEqual(report["counts"], {"changes": 2, "expected": 2, "unexpected": 0, "unresolved": 0, "missing": 0})

    def test_a_statement_without_scope_is_refused(self):
        with self.assertRaisesRegex(ToolError, "has no scope"):
            diff(read(BASE), read(self.opener), intended={"changes": [{"id": "x", "kind": "ripple", "statement": "all"}]})

    def test_a_plan_scopes_only_the_events_its_applied_units_bound(self):
        applied = [("x1", {"state": "completed", "bindings": {"items": {"open": {"event_id": "o"}}}}, False),
                   ("x0", {"state": "completed", "bindings": {"items": {"open": {"event_id": "z"}}}}, True),
                   ("x2", {"state": "failed", "bindings": {"items": {"open": {"event_id": "y"}}}}, False)]
        with patch("cutbridge.edit_plan.executions", return_value=applied):
            events = rc._plan_events(SimpleNamespace(ws=None), "p1")
        self.assertEqual(events, {"o"})   # a replaced and a failed unit scope nothing
        report = diff(read(BASE), read(self.opener), intended={"plan": "p1"}, plan_events=events)
        self.assertEqual(report["counts"]["expected"], 1)   # the added opener, scoped by its binding
        self.assertEqual(report["counts"]["unexpected"], 2)  # the ripple and the mute lie outside the plan's items

    def test_a_plan_with_no_applied_items_is_unresolved_not_a_pass(self):
        report = diff(read(BASE), read(self.opener), intended={"plan": "p1"}, plan_events=())
        self.assertEqual(report["verdict"], "unresolved")
        self.assertTrue(report["notes"])
        scoped = diff(read(BASE), read(self.opener), intended={"plan": "p1"}, plan_events={"o", "a", "b", "c"})
        self.assertEqual(scoped["counts"]["unexpected"], 1)

    def test_a_sequence_of_the_plan_names_the_events_bound_to_its_items(self):
        body = {"items": [{"id": "open", "sequence": "hook"}, {"id": "rest", "sequence": "end"}], "sequences": [{"id": "hook"}, {"id": "end"}]}
        applied = [("x1", {"state": "completed", "bindings": {"items": {"open": {"event_id": "o"}, "rest": {"event_id": "c"}}}}, False)]
        with patch("cutbridge.edit_plan._plan", return_value=body), patch("cutbridge.edit_plan.executions", return_value=applied):
            self.assertEqual(rc._sequence_events(SimpleNamespace(ws=None), "p1", "hook"), {"o"})
            with self.assertRaisesRegex(ToolError, "declares no sequence"):
                rc._sequence_events(SimpleNamespace(ws=None), "p1", "missing")


class ReadingProjects(unittest.TestCase):
    def test_pages_are_followed_at_one_revision_and_a_changed_state_is_refused(self):
        first = {"project_token": TOKEN, "revision": REV, "next_offset": 2, "tracks": [{"track_index": 0, "type": "video", "events": [clip("a", 0, 0.0, 4.0)]}]}
        second = {"project_token": TOKEN, "revision": REV, "next_offset": None, "tracks": [{"track_index": 0, "type": "video", "events": [clip("b", 0, 4.0, 4.0)]}]}
        bridge = _Pages([first, second])
        pages = rc._reads(SimpleNamespace(bridge=bridge))
        self.assertEqual(len(pages), 2)
        self.assertEqual(bridge.asked[1]["expected_revision"], REV)
        self.assertEqual(bridge.asked[1]["project_token"], TOKEN)
        self.assertEqual([r["id"] for r in snap(pages)["rows"]], ["a", "b"])
        drifted = dict(second, revision=REV2)
        with self.assertRaisesRegex(ToolError, "different project states"):
            snap([first, drifted])

    def test_a_connector_refusal_is_not_stored(self):
        bridge = _Pages([{"state": "failed", "error": "no project open"}])
        with self.assertRaisesRegex(ToolError, "no project open"):
            rc._reads(SimpleNamespace(bridge=bridge))

    def test_a_reply_without_detail_fields_names_each_dimension_it_cannot_prove(self):
        plain = [{"event_id": "a", "track_index": 0, "start": 0.0, "duration": 4.0, "path": "clip-a.mp4", "offset": 0.0, "playback_rate": 1.0}]
        found = snap(read(plain))
        self.assertEqual(found["capabilities"]["timing"], "proven")
        self.assertTrue(found["capabilities"]["effects"].startswith("unverified"))
        self.assertTrue(found["capabilities"]["locks"].startswith("unverified"))
        self.assertTrue(found["capabilities"]["picture"].startswith("unverified"))


class _Pages:
    def __init__(self, pages):
        self.pages, self.asked = pages, []

    def call(self, name, arguments, **_options):
        self.asked.append(dict(arguments))
        page = self.pages[len(self.asked) - 1]
        if "state" in page:
            return page
        return {"state": "completed", "result": page}

    def wait(self, *_args, **_options):
        raise AssertionError("no job should be waited for")


class Records(unittest.TestCase):
    """Snapshots and comparisons through a real workspace: storage, paging, tampering, stale cursors and renders."""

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
        self.workspace = self.root / "edit"
        self.workspace.mkdir()
        self.bridge.call("cutbridge_direction", {"action": "init", "workspace": str(self.workspace)})

    def capture(self, events, label, token=TOKEN, revision=REV, **extra):
        with patch.object(rc, "_reads", return_value=read(events, token=token, revision=revision)):
            return self.bridge.call("cutbridge_revision_compare", {"action": "capture", "workspace": str(self.workspace),
                                                                    "request": {"label": label, **extra}})

    def compare(self, before, after, cursor=None, limit=None, **request):
        arguments = {"action": "compare", "workspace": str(self.workspace), "request": {"before": before, "after": after, **request}}
        return self.bridge.call("cutbridge_revision_compare", {**arguments, **({"cursor": cursor} if cursor else {}), **({"limit": limit} if limit else {})})

    def cli(self, arguments):
        """One command-line process on this bridge's home (the call is written to a file, as a client would)."""
        path = self.root / f"args-{len(list(self.root.glob('args-*.json')))}.json"
        path.write_text(json.dumps({"action": arguments.pop("action"), "workspace": str(self.workspace), "request": arguments.pop("request", {}),
                                    **arguments}), encoding="utf-8")
        env = {key: value for key, value in os.environ.items() if key != "CUTBRIDGE_HOME"}
        return subprocess.run([sys.executable, "-m", "cutbridge", "--home", str(self.bridge.home), "--call", "cutbridge_revision_compare",
                               "--arguments-file", str(path)], capture_output=True, text=True, encoding="utf-8", cwd=str(ROOT),
                              env={**env, "PYTHONPATH": str(ROOT)}, timeout=120)

    def mcp(self, *calls):
        """One MCP server process on this bridge's home: the replies of the tool calls, in order (tools/call, revision compare)."""
        messages = [{"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                                                                                  "clientInfo": {"name": "test", "version": "0"}}},
                    {"jsonrpc": "2.0", "method": "notifications/initialized"}]
        messages += [{"jsonrpc": "2.0", "id": number, "method": "tools/call", "params": {"name": "cutbridge_revision_compare", "arguments": arguments}}
                     for number, arguments in enumerate(calls, 1)]
        env = {key: value for key, value in os.environ.items() if key != "CUTBRIDGE_HOME"}
        done = subprocess.run([sys.executable, "-m", "cutbridge", "--home", str(self.bridge.home)], input="\n".join(json.dumps(m) for m in messages) + "\n",
                              capture_output=True, text=True, encoding="utf-8", cwd=str(ROOT), env={**env, "PYTHONPATH": str(ROOT)}, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        replies = {reply["id"]: reply["result"] for reply in map(json.loads, done.stdout.splitlines()) if reply.get("id")}
        return [json.loads(replies[number]["content"][0]["text"]) for number in range(1, len(calls) + 1)]

    def test_the_same_comparison_through_the_command_line_and_the_mcp_server_matches_the_bridge(self):
        after = [clip("a", 0, 0.0, 4.0), clip("c", 0, 4.0, 4.0, path="clip-c.mp4"), clip("m", 1, 0.0, 12.0, path="music.wav")]
        before_id, after_id = self.capture(BASE, "v1")["snapshot"], self.capture(after, "v2")["snapshot"]
        direct = self.compare(before_id, after_id)
        done = self.cli({"action": "compare", "request": {"before": before_id, "after": after_id}})
        self.assertEqual(done.returncode, 0, done.stderr)
        [by_mcp] = self.mcp({"action": "compare", "workspace": str(self.workspace), "request": {"before": before_id, "after": after_id}})
        for reply in (json.loads(done.stdout), by_mcp):
            self.assertEqual((reply["verdict"], reply["counts"]), (direct["verdict"], direct["counts"]))
            self.assertEqual(sorted(c["id"] for c in reply["changes"]), sorted(c["id"] for c in direct["changes"]))

    def test_a_reversed_comparison_swaps_added_and_removed_in_both_processes(self):
        after = [clip("a", 0, 0.0, 4.0), clip("c", 0, 4.0, 4.0, path="clip-c.mp4"), clip("m", 1, 0.0, 12.0, path="music.wav")]
        before_id, after_id = self.capture(BASE, "v1")["snapshot"], self.capture(after, "v2")["snapshot"]
        forward, reverse = self.compare(before_id, after_id), self.compare(after_id, before_id)
        self.assertIn("removed", kinds(forward))
        self.assertIn("added", kinds(reverse))
        swap = {"added": "removed", "removed": "added"}
        self.assertEqual(sorted(swap.get(kind, kind) for kind in kinds(forward)), kinds(reverse))
        done = self.cli({"action": "compare", "request": {"before": after_id, "after": before_id}})
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(sorted(c["id"] for c in json.loads(done.stdout)["changes"]), sorted(c["id"] for c in reverse["changes"]))

    def test_a_stale_cursor_is_refused_by_the_command_line_and_still_pages_the_same_query(self):
        after = [clip("a", 0, 0.0, 4.0), clip("c", 0, 4.0, 4.0, path="clip-c.mp4"), clip("m", 1, 0.0, 12.0, path="music.wav")]
        before_id, after_id = self.capture(BASE, "v1")["snapshot"], self.capture(after, "v2")["snapshot"]
        first = json.loads(self.cli({"action": "compare", "limit": 1, "request": {"before": before_id, "after": after_id}}).stdout)
        self.assertIsNotNone(first["next_cursor"])
        other_intent = {"changes": [{"id": "x", "kind": "removed", "statement": "b goes", "event_ids": ["12"]}]}
        stale = self.cli({"action": "compare", "limit": 1, "cursor": first["next_cursor"],
                          "request": {"before": before_id, "after": after_id, "intended": other_intent}})
        self.assertNotEqual(stale.returncode, 0)
        self.assertRegex(stale.stdout + stale.stderr, "older state|another query")
        [second] = self.mcp({"action": "compare", "workspace": str(self.workspace), "limit": 1, "cursor": first["next_cursor"],
                             "request": {"before": before_id, "after": after_id}})
        self.assertEqual(second["offset"], 1)

    def test_two_identical_captures_stay_two_snapshots(self):
        first, second = self.capture(BASE, "v1"), self.capture(BASE, "v1 again")
        self.assertNotEqual(first["snapshot"], second["snapshot"])
        self.assertNotEqual(first["key"], second["key"])
        self.assertEqual(first["digest"], second["digest"])
        self.assertEqual(first["events"], 4)
        listed = self.bridge.call("cutbridge_revision_compare", {"action": "list", "workspace": str(self.workspace), "request": {"type": "snapshot"}})
        self.assertEqual(listed["total"], 2)

    def test_a_comparison_of_stored_snapshots_matches_the_direct_one(self):
        after = [clip("a", 0, 0.0, 4.0), clip("c", 0, 4.0, 4.0, path="clip-c.mp4"), clip("m", 1, 0.0, 12.0, path="music.wav")]
        before_id, after_id = self.capture(BASE, "v1")["snapshot"], self.capture(after, "v2")["snapshot"]
        reply = self.compare(before_id, after_id)
        direct = diff(read(BASE), read(after))
        self.assertEqual(reply["counts"]["changes"], len(direct["changes"]))
        self.assertEqual(reply["verdict"], direct["verdict"])
        self.assertEqual(sorted(c["kind"] for c in reply["changes"]), kinds(direct))

    def test_a_tampered_page_is_refused(self):
        stored = self.capture(BASE, "v1")
        other = self.capture(BASE, "v2")
        documents = self.workspace / "documents"
        page = documents / f"{json.loads((documents / (stored['snapshot'] + '.json')).read_text(encoding='utf-8'))['pages'][0]}.json"
        page.write_text(page.read_text(encoding="utf-8").replace('"clip-a.mp4"', '"clip-z.mp4"', 1), encoding="utf-8")
        with self.assertRaisesRegex(ToolError, "modified outside"):
            self.compare(stored["snapshot"], other["snapshot"])

    def test_a_cursor_from_another_comparison_is_refused(self):
        after = [clip("a", 0, 0.0, 4.0), clip("c", 0, 4.0, 4.0, path="clip-c.mp4"), clip("m", 1, 0.0, 12.0, path="music.wav")]
        ids = (self.capture(BASE, "v1")["snapshot"], self.capture(after, "v2")["snapshot"])
        first = self.compare(*ids, limit=1)
        self.assertIsNotNone(first["next_cursor"])
        self.assertEqual(len(first["changes"]), 1)
        other_intent = {"changes": [{"id": "x", "kind": "removed", "statement": "b goes", "event_ids": ["12"]}]}
        with self.assertRaisesRegex(ToolError, "older state|another query"):
            self.compare(*ids, limit=1, cursor=first["next_cursor"], intended=other_intent)
        second = self.compare(*ids, limit=1, cursor=first["next_cursor"])
        self.assertEqual(second["offset"], 1)

    def test_recording_a_comparison_stores_its_verdict_only(self):
        after = [clip("a", 0, 0.0, 4.0), clip("c", 0, 4.0, 4.0, path="clip-c.mp4"), clip("m", 1, 0.0, 12.0, path="music.wav")]
        ids = (self.capture(BASE, "v1")["snapshot"], self.capture(after, "v2")["snapshot"])
        reply = self.compare(*ids, record=True)
        listed = self.bridge.call("cutbridge_revision_compare", {"action": "list", "workspace": str(self.workspace), "request": {"type": "comparison"}})
        self.assertEqual(listed["total"], 1)
        self.assertEqual(listed["documents"][0]["id"], reply["comparison"])
        workspace = direction.Workspace(self.workspace, self.bridge.home)
        stored, _ = workspace.read(reply["comparison"], workspace.index()[reply["comparison"]])
        self.assertEqual(stored["measures"], [])   # kept with the verdict: the measured spans are part of the record, not only the reply

    def test_a_sequence_filter_needs_the_plan_that_names_the_sequence(self):
        after = [clip("a", 0, 0.0, 4.0), clip("c", 0, 4.0, 4.0, path="clip-c.mp4"), clip("m", 1, 0.0, 12.0, path="music.wav")]
        ids = (self.capture(BASE, "v1")["snapshot"], self.capture(after, "v2")["snapshot"])
        with self.assertRaisesRegex(ToolError, "needs intended.plan"):
            self.compare(*ids, filter={"sequence_id": "0123456789abcdef"})
        reply = self.compare(*ids)
        self.assertEqual(reply["selected"], len(reply["changes"]))
        self.assertIn("by_sequence", reply["counts_by"])

    def test_inspect_shows_one_change_with_its_proof(self):
        after = [clip("a", 0, 0.0, 4.0), clip("c", 0, 4.0, 4.0, path="clip-c.mp4"), clip("m", 1, 0.0, 12.0, path="music.wav")]
        ids = (self.capture(BASE, "v1")["snapshot"], self.capture(after, "v2")["snapshot"])
        change = self.compare(*ids)["changes"][0]["id"]
        shown = self.bridge.call("cutbridge_revision_compare", {"action": "inspect", "workspace": str(self.workspace),
                                                                "request": {"before": ids[0], "after": ids[1], "change": change}})
        self.assertEqual(shown["change"]["id"], change)
        self.assertIn("proof", shown["change"])
        with self.assertRaisesRegex(ToolError, "No change"):
            self.bridge.call("cutbridge_revision_compare", {"action": "inspect", "workspace": str(self.workspace),
                                                            "request": {"before": ids[0], "after": ids[1], "change": "chg_000000000000"}})

    def test_a_render_replaced_at_the_same_path_is_stale(self):
        render = self.root / "export.mp4"
        render.write_bytes(b"first export")
        identity = rc._render(render)
        self.assertEqual(rc.render_state(identity), "current")
        stamp = os.stat(render).st_mtime_ns
        render.write_bytes(b"other export")
        os.utime(render, ns=(stamp, stamp))
        self.assertEqual(rc.render_state(identity), "stale")
        render.unlink()
        self.assertEqual(rc.render_state(identity), "missing")
        self.assertEqual(rc.render_state(None), "none")

    def test_two_exports_with_one_name_keep_their_identities(self):
        first_render = self.root / "a" / "final.mp4"
        second_render = self.root / "b" / "final.mp4"
        first_render.parent.mkdir()
        second_render.parent.mkdir()
        first_render.write_bytes(b"one")
        second_render.write_bytes(b"one")
        one = self.capture(BASE, "a", render=str(first_render))
        two = self.capture(BASE, "b", render=str(second_render))
        self.assertNotEqual(one["snapshot"], two["snapshot"])
        self.assertEqual(one["render"]["sha256"], two["render"]["sha256"])


class ConnectorShapes(unittest.TestCase):
    """Fields as shapes.json gives them, and the refusals that keep a truncated read out of a snapshot."""

    def test_markers_and_regions_are_read_from_the_connector_shape(self):
        before = read(BASE, markers=[{"time": 2.0, "label": "cue"}], regions=[{"start": 4.0, "duration": 2.0, "label": "r"}])
        resized = diff(before, read(BASE, markers=[{"time": 2.0, "label": "cue"}], regions=[{"start": 4.0, "duration": 3.0, "label": "r"}]))
        self.assertEqual(kinds(resized), ["marker"])
        self.assertEqual(only(resized, "marker")["detail"], {"label": "r", "kind": "region", "change": "resized", "duration_ticks": TICK})
        self.assertEqual(resized["coverage"]["markers"]["status"], "proven")
        removed = diff(before, read(BASE, markers=[{"time": 2.0, "label": "cue"}], regions=[]))
        self.assertEqual(only(removed, "marker")["detail"]["change"], "removed")

    def test_a_truncated_or_incomplete_read_is_refused(self):
        full = read(BASE)[0]
        with self.assertRaisesRegex(ToolError, "cut the track list"):
            rc._reads(SimpleNamespace(bridge=_Pages([dict(full, tracks_truncated=True)])))
        with self.assertRaisesRegex(ToolError, "hold 4 events but the project reports 5"):
            rc._reads(SimpleNamespace(bridge=_Pages([dict(full, matched_events=5)])))
        with self.assertRaisesRegex(ToolError, "without a next_offset"):
            rc._reads(SimpleNamespace(bridge=_Pages([dict(full, truncated=True)])))

    def test_the_project_rate_frame_size_and_length_are_kept_for_repair(self):
        found = rc.snapshot_from_reads([dict(read(BASE)[0], video={"width": 1920, "height": 1080, "fps": 29.97002997002997},
                                             duration=8, path=None)])
        self.assertEqual(found["project"], {"rate": "30000/1001", "width": 1920, "height": 1080, "duration": "8"})

    def test_every_frame_rate_is_written_as_the_document_schema_asks(self):
        schema = records.DOCUMENTS["snapshot"][0]["project"]["properties"]["rate"]
        for fps, text in ((24000 / 1001, "24000/1001"), (24, "24/1"), (25, "25/1"), (30000 / 1001, "30000/1001"), (30, "30/1"), (50, "50/1"), (60000 / 1001, "60000/1001"), (60, "60/1")):
            with self.subTest(fps=fps):
                self.assertEqual(validate(rc._rate(fps), schema), text)

    def test_a_long_project_is_paged_by_size_so_each_page_is_stored(self):
        rows = [{"kind": "event", "id": str(n), "blob": "x" * 2000} for n in range(400)]
        pages = rc._pages(rows)
        self.assertGreater(len(pages), 1)
        self.assertTrue(all(len(json.dumps(page, sort_keys=True, separators=(",", ":"))) <= rc.PAGE_BYTES + 2100 for page in pages))
        self.assertEqual([row for page in pages for row in page], rows)
        self.assertEqual(rc._pages([]), [[]])

    def test_long_paths_that_differ_late_are_different_sources(self):
        stem = "x/" * 300
        report = diff(read([clip("a", 0, 0.0, 4.0, path=stem + "one.mp4")]), read([clip("a", 0, 0.0, 4.0, path=stem + "two.mp4")]))
        self.assertEqual(kinds(report), ["replaced"])

    def test_an_identical_copy_without_marker_lists_is_not_called_equal(self):
        report = diff(read(BASE), read(BASE))
        self.assertEqual(report["changes"], [])
        self.assertFalse(report["identical_proven"])
        self.assertEqual(report["verdict"], "no_change_unproven")

    def test_one_frame_insertion_at_ntsc_rate_is_one_ripple(self):
        def t(frame):   # VEGAS ticks of frame `frame` at 30000/1001
            return clocks.ticks(Fraction(frame) * Fraction(1001, 30000))

        def sec(ticks):
            return ticks / clocks.TICKS
        before = [clip("a", 0, sec(t(0)), sec(t(10) - t(0)), path="f.mp4"), clip("b", 0, sec(t(10)), sec(t(20) - t(10)), path="g.mp4"),
                  clip("c", 0, sec(t(20)), sec(t(30) - t(20)), path="h.mp4")]
        after = [clip("o", 0, sec(t(0)), sec(t(1) - t(0)), path="o.mp4"), clip("a", 0, sec(t(1)), sec(t(10) - t(0)), path="f.mp4"),
                 clip("b", 0, sec(t(11)), sec(t(20) - t(10)), path="g.mp4"), clip("c", 0, sec(t(21)), sec(t(30) - t(20)), path="h.mp4")]
        report = diff(read(before), read(after))
        self.assertEqual(kinds(report), ["added", "ripple"])
        ripple = only(report, "ripple")
        self.assertLessEqual(abs(ripple["detail"]["delta_ticks"] - (t(1) - t(0))), 1)
        self.assertEqual(ripple["detail"]["inserted"], ["o"])

    def test_material_inserted_on_one_track_does_not_explain_a_shift_on_another(self):
        before = [clip("a", 0, 0.0, 4.0), clip("m", 1, 0.0, 12.0, path="music.wav")]
        # Track 0 gets a 2 s opener and the music moves by 2 s with its own 2 s insertion on track 1: each track is explained by its own material.
        both = [clip("o", 0, 0.0, 2.0, path="opener.mp4"), clip("a", 0, 2.0, 4.0), clip("x", 1, 0.0, 2.0, path="pad.wav"),
                clip("m", 1, 2.0, 12.0, path="music.wav")]
        report = diff(read(before), read(both))
        self.assertEqual(kinds(report), ["added", "added", "ripple"])
        self.assertEqual(only(report, "ripple")["detail"]["scope"], [0, 1])
        self.assertNotIn("shift", kinds(report))
        # Track 1 shifts by 1 s with no material on track 1: an unexplained shift, not a ripple that track 0's opener covers.
        shifted_music = [clip("o", 0, 0.0, 2.0, path="opener.mp4"), clip("a", 0, 2.0, 4.0), clip("m", 1, 1.0, 12.0, path="music.wav")]
        self.assertIn("shift", kinds(diff(read(before), read(shifted_music))))

    def test_a_track_shift_with_its_own_insertion_is_a_ripple_on_that_track_only(self):
        before = [clip("a", 0, 0.0, 4.0), clip("m", 1, 0.0, 12.0, path="music.wav")]
        after = [clip("a", 0, 0.0, 4.0), clip("x", 1, 0.0, 1.0, path="pad.wav"), clip("m", 1, 1.0, 12.0, path="music.wav")]
        report = diff(read(before), read(after))
        self.assertEqual(kinds(report), ["added", "ripple"])
        self.assertEqual(only(report, "ripple")["detail"]["scope"], [1])
        self.assertEqual(only(report, "ripple")["events"], ["m"])


class Pictures(unittest.TestCase):
    def test_ssim_is_one_for_equal_frames_and_low_for_inverted_ones(self):
        frame = bytes((x * 7 + y * 3) % 256 for y in range(36) for x in range(64))
        self.assertAlmostEqual(rc.ssim(frame, frame), 1.0, places=6)
        inverted = bytes(255 - v for v in frame)
        self.assertLess(rc.ssim(frame, inverted), 0.5)


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg and ffprobe are not on PATH")
class MeasuredMedia(unittest.TestCase):
    """Picture and sound checks on small FFmpeg-made files with known offsets and gains (320x180, 3 s)."""

    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(cls.temp.cleanup)
        folder = Path(cls.temp.name)
        base = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y"]
        source = ["-f", "lavfi", "-i", "testsrc=size=320x180:rate=30:duration=3", "-f", "lavfi", "-i", "anoisesrc=d=3:c=white:r=8000:seed=7"]
        cls.reference = folder / "reference.mp4"
        cls.make(base + source + ["-shortest", "-c:v", "mpeg4", "-q:v", "4", "-c:a", "aac", "-b:a", "96k", str(cls.reference)])
        cls.transcode = folder / "transcode.mp4"
        cls.make(base + ["-i", str(cls.reference), "-c:v", "mpeg4", "-q:v", "12", "-c:a", "copy", str(cls.transcode)])
        cls.delayed = folder / "delayed.mp4"
        cls.make(base + ["-i", str(cls.reference), "-c:v", "copy", "-af", "adelay=44|44", "-c:a", "aac", "-b:a", "96k", str(cls.delayed)])
        cls.louder = folder / "quieter.mp4"   # -6 dB: a louder copy of full-scale noise would clip and not measure 6 dB
        cls.make(base + ["-i", str(cls.reference), "-c:v", "copy", "-af", "volume=0.5", "-c:a", "aac", "-b:a", "96k", str(cls.louder)])
        # Time-stretching noise re-randomises its waveform, so drift is measured on a tone with irregular gating (no period to mistake).
        cls.bursts = folder / "bursts.wav"
        rng, samples, on = random.Random(3), [], True
        while len(samples) < 3 * SOUND_RATE:
            length = rng.randint(400, 1200)
            samples += [int(12000 * math.sin(2 * math.pi * 1000 * i / SOUND_RATE)) if on else 0 for i in range(len(samples), len(samples) + length)]
            on = not on
        with wave.open(str(cls.bursts), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(SOUND_RATE)
            handle.writeframes(array.array("h", samples[:3 * SOUND_RATE]).tobytes())
        cls.drift = folder / "bursts_drift.wav"   # 3 % slower: the offset grows across the span
        cls.make(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(cls.bursts), "-af", "atempo=0.97", str(cls.drift)])
        cls.other = folder / "other.mp4"
        cls.make(base + ["-f", "lavfi", "-i", "color=c=red:size=320x180:rate=30:duration=3", "-f", "lavfi", "-i", "anoisesrc=d=3:c=white:r=8000:seed=7",
                        "-shortest", "-c:v", "mpeg4", "-q:v", "4", "-c:a", "aac", "-b:a", "96k", str(cls.other)])
        cls.cut_tail = folder / "cut_tail.mp4"
        cls.make(base + ["-i", str(cls.reference), "-c:v", "copy", "-af", "atrim=0:1.5,apad=whole_dur=3", "-c:a", "aac", "-b:a", "96k", str(cls.cut_tail)])
        cls.silent = folder / "silent.mp4"
        cls.make(base + ["-f", "lavfi", "-i", "testsrc=size=320x180:rate=30:duration=3", "-f", "lavfi", "-i", "anullsrc=r=8000:cl=mono:d=3",
                        "-shortest", "-c:v", "mpeg4", "-q:v", "4", "-c:a", "aac", str(cls.silent)])

    @classmethod
    def make(cls, command):
        subprocess.run(command, check=True, capture_output=True, timeout=120)

    def span(self, length=3.0, delta=0.0):
        return {"from": 0, "to": int(length * TICK), "delta": int(delta * TICK), "groups": [{"before": ["x"]}], "retimed": False}

    def test_a_transcode_is_not_an_editorial_change_in_pictures(self):
        samples = rc._picture_samples(self.reference, self.transcode, self.span())
        self.assertTrue(samples)
        self.assertTrue(all(s["same"] for s in samples), samples)

    def test_a_different_picture_is_found_at_its_aligned_samples(self):
        samples = rc._picture_samples(self.reference, self.other, self.span())
        self.assertTrue(samples)
        self.assertFalse(any(s["same"] for s in samples), samples)

    def test_a_constant_44_ms_delay_is_measured_on_the_audio_and_nothing_else(self):
        found = rc.sound_findings(self.reference, self.delayed, self.span())
        self.assertEqual(found["status"], "measured", found)
        self.assertEqual(found["kind"], "delay")
        self.assertLessEqual(abs(found["delay_ms"] - 44.0), 4.0, found)
        self.assertFalse(found["missing_tail"])

    def test_a_gain_change_is_a_level_difference_not_a_delay(self):
        found = rc.sound_findings(self.reference, self.louder, self.span())
        self.assertEqual(found["status"], "measured", found)
        self.assertAlmostEqual(found["gain_db"], -6.0, delta=0.6)
        self.assertLessEqual(abs(found["delay_ms"]), 4.0)

    def test_a_growing_offset_is_drift_not_a_delay(self):
        found = rc.sound_findings(self.bursts, self.drift, self.span())
        self.assertEqual(found["status"], "measured", found)
        self.assertEqual(found["kind"], "drift", found)
        self.assertGreater(found["lags_ms"][-1], found["lags_ms"][0] + 4, found)

    def test_a_missing_tail_is_named_with_its_side(self):
        found = rc.sound_findings(self.reference, self.cut_tail, self.span())
        self.assertTrue(found["missing_tail"], found)

    def test_silence_never_anchors_alignment(self):
        found = rc.sound_findings(self.silent, self.silent, self.span())
        self.assertEqual(found["status"], "unverified", found)

    def test_measured_changes_join_the_comparison_when_renders_are_current(self):
        timeline = read([clip("v", 0, 0.0, 3.0, path="reference.mp4"), clip("s", 1, 0.0, 3.0, path="reference.mp4")])
        before = snap(timeline, render=rc._render(self.reference))
        after = snap(timeline, render=rc._render(self.delayed))
        report = rc._report(before, after, with_media=True)
        sound = [c for c in report["changes"] if c["kind"] == "sound"]
        self.assertTrue(sound, report["changes"])
        self.assertLessEqual(abs(sound[0]["detail"]["delay_ms"] - 44.0), 4.0)
        self.assertFalse([c for c in report["changes"] if c["kind"] == "picture"])
        self.assertEqual(report["coverage"]["picture"]["status"], "sampled")

    def test_without_current_renders_the_media_is_named_unverified(self):
        before = snap(read(BASE))
        after = snap(read(BASE), render=rc._render(self.delayed))
        report = rc._report(before, after, with_media=True)
        self.assertEqual(report["changes"], [])
        self.assertTrue(any("not measured" in note for note in report["notes"]))


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg and ffprobe are not on PATH")
class ShiftsRegionsAndFiles(unittest.TestCase):
    """One-frame insertions, a masked title, a repeated scene and two files compared without snapshots (3 s, 30 fps, known edits)."""

    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(cls.temp.cleanup)
        folder = Path(cls.temp.name)
        base = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y"]
        source = ["-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30:duration=3"]
        cls.base = folder / "base.mp4"
        cls.make(base + source + ["-c:v", "mpeg4", "-q:v", "3", str(cls.base)])
        # One frame inserted at 1.5 s: frame 45 is shown twice, so every later frame of the output is one frame later than in the source.
        cls.inserted = folder / "inserted.mp4"
        graph = "[0:v]trim=end_frame=45,setpts=PTS-STARTPTS[a];[0:v]trim=start_frame=45:end_frame=46,setpts=PTS-STARTPTS[d];" \
                "[0:v]trim=start_frame=45,setpts=PTS-STARTPTS[b];[a][d][b]concat=n=3:v=1:a=0[v]"
        cls.make(base + ["-i", str(cls.base), "-filter_complex", graph, "-map", "[v]", "-c:v", "mpeg4", "-q:v", "3", str(cls.inserted)])
        cls.titled = folder / "titled.mp4"   # a white box over the top-left 160x40 pixels (a title mask), for the whole length
        cls.make(base + ["-i", str(cls.base), "-vf", "drawbox=x=0:y=0:w=160:h=40:color=white@1:t=fill", "-c:v", "mpeg4", "-q:v", "3", str(cls.titled)])
        cls.short = folder / "short.mp4"     # endpoint loss: the last 1.8 s are gone
        cls.make(base + ["-i", str(cls.base), "-t", "1.2", "-c:v", "mpeg4", "-q:v", "3", str(cls.short)])
        one, cls.loop = folder / "one.mkv", folder / "loop.mkv"   # lossless, so a repeat is an exact repeat
        cls.make(base + ["-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30:duration=1", "-c:v", "ffv1", str(one)])
        cls.make(base + ["-stream_loop", "2", "-i", str(one), "-t", "3", "-c:v", "ffv1", str(cls.loop)])

    @classmethod
    def make(cls, command):
        subprocess.run(command, check=True, capture_output=True, timeout=120)

    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        for name in ("CUTBRIDGE_CACHE_DIR", "CUTBRIDGE_OUTPUT_ROOT", "CUTBRIDGE_MEMORY"):
            os.environ.pop(name, None)
        self.bridge = Bridge(Path(temp.name) / "bridge")
        self.workspace = Path(temp.name) / "edit"
        self.workspace.mkdir()
        self.bridge.call("cutbridge_direction", {"action": "init", "workspace": str(self.workspace)})

    def span(self, length=3.0):
        return {"from": 0, "to": int(length * TICK), "delta": 0, "groups": [{"before": ["x"]}]}

    def test_a_one_frame_insertion_is_a_shift_of_one_frame_after_the_insertion_point(self):
        found, record = rc._span_findings(self.base, self.inserted, self.span(), [], rc.video_rate(self.inserted))
        shifts = [c for c in found if c["kind"] == "shift"]
        self.assertEqual(len(shifts), 1, found)
        self.assertEqual(shifts[0]["detail"]["frames"], 1, shifts)
        before_point, after_point = shifts[0]["detail"]["between_before_seconds"]
        self.assertLess(before_point, 1.5)
        self.assertGreater(after_point, 1.5)
        self.assertFalse([c for c in found if c["kind"] == "picture"], found)

    def test_a_masked_title_is_a_differing_region_at_its_place(self):
        found, _record = rc._span_findings(self.base, self.titled, self.span(), [], rc.video_rate(self.titled))
        pictures = [c for c in found if c["kind"] == "picture"]
        self.assertEqual(len(pictures), 1, found)
        region = pictures[0]["detail"]["region"]
        self.assertTrue(pictures[0]["detail"]["localized"], pictures[0])
        # The box is 0..0.5 by 0..0.22 of the frame; blocks are 1/8 by 1/4 of it and the re-encode smears one block row: a tolerance of one block.
        self.assertEqual((region["x"], region["y"]), (0.0, 0.0), region)
        self.assertGreaterEqual(region["w"], 0.25, region)
        self.assertLessEqual(region["w"], 0.625, region)
        self.assertGreaterEqual(region["h"], 0.2, region)
        self.assertLessEqual(region["h"], 0.45, region)
        self.assertFalse([c for c in found if c["kind"] == "shift"], found)

    def test_a_repeated_scene_is_matched_with_low_confidence(self):
        samples = rc._picture_samples(self.loop, self.loop, self.span(), None, 3, 1.0)
        matched = [s for s in samples if s.get("same")]
        self.assertTrue(matched, samples)
        self.assertTrue(all(s["confidence"] == "low" for s in matched), samples)

    def test_identical_files_have_no_picture_finding_and_a_title_mask_does_not_hide_in_the_frame_mean(self):
        same, _record = rc._span_findings(self.base, self.base, self.span(), [], rc.video_rate(self.base))
        self.assertEqual(same, [])
        found, _record = rc._span_findings(self.base, self.titled, self.span(), [], None)
        self.assertTrue(any(c["kind"] == "picture" for c in found), found)

    def test_two_files_without_snapshots_show_the_lost_end_and_the_shorter_overlap(self):
        reply = self.bridge.call("cutbridge_revision_compare", {"action": "files", "workspace": str(self.workspace),
                                                                "request": {"before": str(self.base), "after": str(self.short)}})
        ends = [c for c in reply["changes"] if c["kind"] == "removed"]
        self.assertEqual(len(ends), 1, reply)
        self.assertEqual(ends[0]["detail"]["endpoint"], "after")
        self.assertAlmostEqual(ends[0]["detail"]["seconds"], 1.8, delta=0.05)
        self.assertFalse(reply["certified"])
        self.assertAlmostEqual(float(Fraction(reply["measured_seconds"])), 1.2, delta=0.05)


class ProjectPaths(unittest.TestCase):
    """A snapshot records the project path, so two projects with equal tokens and revisions are still told apart."""

    def test_two_project_files_are_reported_as_different_projects(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        for name in ("CUTBRIDGE_CACHE_DIR", "CUTBRIDGE_OUTPUT_ROOT", "CUTBRIDGE_MEMORY"):
            os.environ.pop(name, None)
        bridge = Bridge(root / "bridge")
        workspace = root / "edit"
        workspace.mkdir()
        bridge.call("cutbridge_direction", {"action": "init", "workspace": str(workspace)})
        ids = []
        for path in ("project-a.veg", "project-a.veg", "project-b.veg"):
            reads = read(BASE)
            reads[0]["path"] = path
            with patch.object(rc, "_reads", return_value=reads):
                ids.append(bridge.call("cutbridge_revision_compare", {"action": "capture", "workspace": str(workspace), "request": {"label": path}})["snapshot"])
        same = bridge.call("cutbridge_revision_compare", {"action": "compare", "workspace": str(workspace), "request": {"before": ids[0], "after": ids[1]}})
        other = bridge.call("cutbridge_revision_compare", {"action": "compare", "workspace": str(workspace), "request": {"before": ids[0], "after": ids[2]}})
        self.assertFalse(same["projects"]["different"])
        self.assertTrue(other["projects"]["different"])
        self.assertTrue(any("different project files" in note for note in other["notes"]), other["notes"])
        self.assertFalse(any("different project files" in note for note in same["notes"]))


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg and ffprobe are not on PATH")
class RenderFiles(unittest.TestCase):
    """The files action on two render files with a known gain (-6 dB) and a known progressive drift (the sound 3 % slower: its
    offset grows by about 31 ms a second, so about 15 ms across the 0.5 s between the first and the last sound window)."""

    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(cls.temp.cleanup)
        environment = patch.dict(os.environ)
        environment.start()
        cls.addClassCleanup(environment.stop)
        for name in ("CUTBRIDGE_CACHE_DIR", "CUTBRIDGE_OUTPUT_ROOT", "CUTBRIDGE_MEMORY"):
            os.environ.pop(name, None)
        root = Path(cls.temp.name)
        samples, on = [], True   # gated 1 kHz bursts at irregular lengths: a drift has no period to mistake
        rng = random.Random(3)
        while len(samples) < 3 * SOUND_RATE:
            length = rng.randint(400, 1200)
            samples += [int(12000 * math.sin(2 * math.pi * 1000 * i / SOUND_RATE)) if on else 0 for i in range(len(samples), len(samples) + length)]
            on = not on
        bursts = root / "bursts.wav"
        with wave.open(str(bursts), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(SOUND_RATE)
            handle.writeframes(array.array("h", samples[:3 * SOUND_RATE]).tobytes())
        cls.reference = root / "reference.mp4"
        cls.render(["-f", "lavfi", "-i", "testsrc=size=320x180:rate=10:duration=3", "-i", str(bursts), "-shortest", "-c:v", "mpeg4", "-q:v", "4",
                    "-c:a", "aac", "-b:a", "128k", str(cls.reference)])
        cls.gain = root / "gain.mp4"   # the picture is copied: only the level differs
        cls.render(["-i", str(cls.reference), "-c:v", "copy", "-af", "volume=0.5", "-c:a", "aac", "-b:a", "128k", str(cls.gain)])
        cls.drift = root / "drift.mp4"   # the sound 3 % slower, the picture copied
        cls.render(["-i", str(cls.reference), "-c:v", "copy", "-af", "atempo=0.97", "-c:a", "aac", "-b:a", "128k", str(cls.drift)])
        cls.bridge = Bridge(root / "bridge")
        cls.workspace = root / "edit"
        cls.workspace.mkdir()
        cls.bridge.call("cutbridge_direction", {"action": "init", "workspace": str(cls.workspace)})

    @classmethod
    def render(cls, arguments):
        subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", *arguments], check=True, capture_output=True, timeout=120)

    def files(self, before, after):
        return self.bridge.call("cutbridge_revision_compare", {"action": "files", "workspace": str(self.workspace),
                                                               "request": {"before": str(before), "after": str(after)}})

    def test_a_gain_of_minus_six_decibels_is_a_level_change_and_not_a_timing_change(self):
        reply = self.files(self.reference, self.gain)
        gains = [change for change in reply["changes"] if change["kind"] == "gain"]
        self.assertEqual(len(gains), 1, reply["changes"])
        self.assertAlmostEqual(gains[0]["detail"]["measured_db"], -6.0, delta=0.6)
        self.assertFalse([change for change in reply["changes"] if change["kind"] in ("picture", "sound", "shift")], reply["changes"])
        self.assertFalse(reply["certified"])

    def test_a_progressive_drift_is_a_drift_with_its_growing_offset_and_no_gain(self):
        reply = self.files(self.reference, self.drift)
        sound = [change for change in reply["changes"] if change["kind"] == "sound"]
        self.assertEqual([change["detail"]["kind"] for change in sound], ["drift"], reply["changes"])
        lags = sound[0]["detail"]["lags_ms"]
        self.assertTrue(lags[-1] > lags[0], lags)
        self.assertTrue(8.0 < lags[-1] - lags[0] < 25.0, lags)   # about 15 ms expected from the 3 % speed
        self.assertFalse([change for change in reply["changes"] if change["kind"] == "gain"], reply["changes"])


SHAPES = ROOT / "tests" / "replies" / "get-project-1.5.json"      # recorded on VEGAS 23 build 302, with this machine's paths replaced


class RealReplies(unittest.TestCase):
    """I5 and I9 on the connector's own detail reply: one field changes at a time, so the comparison may name only that change."""

    def reads(self, token="a" * 32, change=None):
        page = json.loads(json.dumps(json.loads(SHAPES.read_text(encoding="utf-8"))))
        page.update(project_token=token, revision="1" * 16, next_offset=None, truncated=False)
        if change:
            change(page)
        return [page]

    def report(self, before, after):
        return rc._report(rc.snapshot_from_reads(before, label="v1"), rc.snapshot_from_reads(after, label="v2"), None, (), [])

    def kinds(self, before, after):
        return sorted({change["kind"] for change in self.report(before, after)["changes"]})

    def test_smoothness_bypass_and_chain_order_each_name_their_own_change(self):
        def smooth(page):
            page["tracks"][1]["events"][0]["motion"]["keyframes"][0]["smoothness"] = 50

        def bypass(page):
            page["tracks"][2]["effects"][0]["bypass"] = True

        def order(page):
            effects = page["tracks"][2]["effects"]
            effects[0], effects[1] = effects[1], effects[0]
        self.assertEqual(self.kinds(self.reads(), self.reads()), [])   # the recorded reply against itself: no change
        self.assertEqual(self.kinds(self.reads(), self.reads(change=smooth)), ["animation"])
        self.assertEqual(self.kinds(self.reads(), self.reads(change=bypass)), ["effect"])
        self.assertEqual(self.kinds(self.reads(), self.reads(change=order)), ["effect"])

    def test_a_lut_changes_by_its_content_on_the_recorded_reply(self):
        cube = "TITLE t\nLUT_3D_SIZE 2\n" + "\n".join(f"{r} {g} {b}" for b in (0.0, 1.0) for g in (0.0, 1.0) for r in (0.0, 1.0)) + "\n"
        with tempfile.TemporaryDirectory() as folder:
            first, other = Path(folder, "a", "grade.cube"), Path(folder, "b", "grade.cube")
            for path, text in ((first, cube), (other, cube.replace("1.0 1.0 1.0", "0.9 1.0 1.0"))):
                path.parent.mkdir()
                path.write_text(text, encoding="utf-8")

            def grade(path):
                def change(page):
                    page["tracks"][1]["events"][0]["effects"] = [{"plugin": rc.fx.LUT, "bypass": False, "fingerprint": "3" * 16, "lut_path": str(path)}]
                return change
            self.assertEqual(self.kinds(self.reads(change=grade(first)), self.reads(change=grade(first))), [])
            self.assertEqual(self.kinds(self.reads(change=grade(first)), self.reads(change=grade(other))), ["lut"])

    def test_a_reopened_copy_with_new_ids_is_the_same_and_a_dropped_clip_reverses(self):
        def reopen(page):
            for track in page["tracks"]:
                for event in track["events"]:
                    event["event_id"] = str(int(event["event_id"]) + 1000)

        def drop(page):
            del page["tracks"][1]["events"][0]
        before = self.reads()
        self.assertEqual(self.kinds(before, self.reads(token="b" * 32, change=reopen)), [])   # new token and ids, same content
        dropped = self.reads(token="b" * 32, change=drop)
        forward, backward = self.report(before, dropped), self.report(dropped, before)
        # Each side of the broken group reports its group change, in both directions (the reverse reads the same group from the other side)
        self.assertEqual(sorted(change["kind"] for change in forward["changes"]), ["group", "group", "removed"])
        self.assertEqual(sorted(change["kind"] for change in backward["changes"]), ["added", "group", "group"])


if __name__ == "__main__":
    unittest.main()
