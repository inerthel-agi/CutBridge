"""cutbridge_quality_check: one audit of a rendered file, kept in a direction workspace when one is given.

It puts together what media.py, profiles.py and detectors.py measure, and the receipts of finished VEGAS jobs. It never edits,
approves, renders or replays anything, and works with VEGAS closed. Checks, thresholds and limits: docs/quality-check.md.
"""

from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
import hashlib
import json
import math
import os
from pathlib import Path

from . import analysis, clocks, detectors, direction, media, profiles
from .schemas import ToolError, absolute_path

CHECKS_VERSION = 4          # bump when a check, a threshold or a code changes what an audit says: it is part of audit_key
PASS_SECONDS = 1800         # the time limit of one FFmpeg pass
DEFAULT_LIMIT = 20
PAGE_BYTES = 24_000         # findings of one reply: a page stops before `limit` rather than grow past this
DOCUMENT_BYTES = 200_000    # findings of one stored document (direction.MAX_DOCUMENT is 262,144 with the rest of the audit)
FINDING_ID_BYTES = 40       # what the server's id adds to each stored finding
LISTED = 20                 # incidents of one detector listed one by one; one more finding counts the others
SEVERITY_RANK = {"blocker": 0, "warning": 1, "info": 2}
CERTAINTY_RANK = {"measured": 0, "likely": 1, "possible": 2}
VIDEO_KEYS = ("width", "height", "fps", "cuts", "frames")
AUDIO_KEYS = ("lufs_min", "lufs_max", "true_peak_max", "max_av_end_delta_seconds")
# Measured by media.render_check: the domain of its codes that are not about the file's integrity.
DOMAIN = {"black_too_long": "video", "black_min_duration_long": "video", "listing_truncated": "video", "mostly_black": "video",
          "frame_luma_low": "video", "frame_luma_high": "video", "frame_white_high": "video", "loudness_below": "audio",
          "loudness_above": "audio", "true_peak_above": "audio", "audio_streams_multiple": "audio", "audio_ends_early": "sync",
          "audio_ends_late": "sync", "endpoints_unknown": "sync", "cut_missing": "editing"}
# Findings of vegas_preflight. The last two are about the export itself: once the file exists they say nothing against it.
PREFLIGHT_DOMAIN = {"gap": "editing", "source_overrun": "editing", "transition_without_overlap": "editing", "media_offline": "integrity",
                    "close_media_preference": "integrity"}
ABOUT_THE_EXPORT = ("heavy_effect", "close_media_preference")
SHORT_BLACK_FRAMES = 2.5    # black this short between two pictures: likely a missing clip
SILENCE_SECONDS = 0.5       # as cutbridge_detect's default
START_DELTA = 0.04          # seconds between the starts of picture and sound, as the warning on their ends
OFF_BEAT = 0.06             # seconds from the nearest beat
STEADY = 0.6                # the weakest third of the music against the strongest: under this the tempo is not taken as constant
INTENT_TOLERANCE = 0.04     # seconds a declared span may miss a measured one by, or one frame when that is longer
HUMAN = {"watch_and_listen": ("human", "Watch and listen to it once: no measure replaces that."),
         "sync_by_eye": ("sync", "Only the ends of picture and sound are compared; look at lips and hits."),
         "effects_by_eye": ("effects", "Ghosting, edges and text inside the safe zones are not measured.")}


class Audit:
    """The findings and the coverage of one audit, as the checks add them."""

    def __init__(self, intent):
        self.findings, self.coverage, self.intent, self.accepted = [], [], intent, {}

    def add(self, domain, code, severity, certainty, message, source, next_step, **fields):
        self.findings.append({"domain": domain, "code": code, "severity": severity, "certainty": certainty, "message": message, "source": source,
                              "next": next_step, **{key: value for key, value in fields.items() if value is not None}})

    def cover(self, check, domain, status="measured", detail="", required=False):
        """required: without it the audit cannot conclude (verdict incomplete)."""
        self.coverage.append({"check": check, "domain": domain, "status": status, "required": required, **({"detail": detail} if detail else {})})

    def several(self, items, listed, rest):
        """listed(item) for the first LISTED items, rest(how many more, the first of them) once for the others."""
        for item in items[:LISTED]:
            listed(item)
        if len(items) > LISTED:
            rest(len(items) - LISTED, items[LISTED])

    def meant(self, key, start, end, tolerance):
        """Whether [start, end] lies inside a span the caller declared; counted, so the audit says what it left out."""
        inside = any(span["start"] - tolerance <= start and end <= span["end"] + tolerance for span in self.intent.get(key, []))
        if inside:
            self.accepted[key] = self.accepted.get(key, 0) + 1
        return inside


def _finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _same_path(a, b):
    return os.path.normcase(os.path.abspath(str(a))) == os.path.normcase(os.path.abspath(str(b)))


# Links to finished jobs

def _receipt(bridge, job_id, action):
    """(result, None) of a completed job of that action, or (None, why it cannot be used). Only the mailbox is read, by a checked job ID."""
    try:
        status = bridge.job_status(job_id)
    except ToolError as error:
        return None, str(error)
    if status.get("state") != "completed":
        return None, f"the job is {status.get('state')}, not completed"
    result = status.get("result") if isinstance(status.get("result"), dict) else {}
    if (result.get("action") or status.get("action")) != action:
        return None, f"the job is not a {action}"
    return result, None


def _render_link(bridge, job_id, target):
    """(link, receipt or None). The receipt joins only when it names this very file: path, size and modification time."""
    receipt, reason = _receipt(bridge, job_id, "render")
    refused = lambda status, why: ({"job_id": job_id, "status": status, "reason": why}, None)
    if receipt is None:
        return refused("refused", reason)
    file = receipt.get("file")
    if not isinstance(file, dict) or not _finite(receipt.get("start")) or not _finite(receipt.get("duration")):
        return refused("unproven", "its receipt has no file identity or region (connector older than 1.4.0)")
    if not isinstance(receipt.get("path"), str) or not _same_path(receipt["path"], target["path"]):
        return refused("refused", "its receipt names another file")
    if (str(file.get("bytes")), str(file.get("modified_ns"))) != (str(target["bytes"]), target["modified_ns"]):
        return refused("stale", "the file was replaced or changed after this render")
    return {"job_id": job_id, "status": "joined", "region": {"start": receipt["start"], "duration": receipt["duration"]},
            **{key: receipt[key] for key in ("project_token", "revision", "project_fps", "renderer") if receipt.get(key) is not None}}, receipt


def _preflight_link(bridge, job_id, render):
    """(link, preflight result or None). It joins only when it looked at the revision, project, renderer and template that were rendered."""
    preflight, reason = _receipt(bridge, job_id, "preflight")
    refused = lambda status, why: ({"job_id": job_id, "status": status, "reason": why}, None)
    if preflight is None:
        return refused("refused", reason)
    if render is None:
        return refused("unproven", "the render receipt did not join, so nothing ties this preflight to the file")
    template = (render.get("template") or {}).get("name")
    for name, checked, rendered in (("project_token", preflight.get("project_token"), render.get("project_token")),
                                    ("revision", preflight.get("revision"), render.get("revision")),
                                    ("renderer", preflight.get("renderer"), render.get("renderer")), ("template", preflight.get("template"), template)):
        if name in ("project_token", "revision") and (checked is None or rendered is None):
            return refused("unproven", f"{name} is missing from a receipt")
        if checked is not None and checked != rendered:
            return refused("mismatch", f"its {name} is not the render's")
    link = {"job_id": job_id, "status": "joined"}
    if preflight.get("template") is None:
        link["reason"] = "run without the renderer and template: the template's size was not checked"
    return link, preflight


# Measuring

def _measure(path, cache, arguments, meta, video, audio):
    """Every FFmpeg pass of the audit, at most three at a time, each cached. A part that fails is an Exception in its place."""
    expect = {key: value for key, value in (arguments.get("expect") or {}).items() if video or key not in ("cuts", "frames")}

    def picture():
        if not video.get("variable_rate") and (video.get("nominal_fps") or video.get("fps")):
            profiles._seed(path, cache, meta, video, profiles.nominal_rate(video), None)   # one pass: the scenes, the frame series and the count
            return media.detect(path, cache, "scenes"), profiles.picture_frames(path, cache)
        return media.detect(path, cache, "scenes"), None

    def sound():
        stems = [(stem["role"], detectors.sound_windows(Path(stem["path"]), cache)) for stem in arguments.get("stems", [])]
        return media.detect(path, cache, "silences", min_duration=SILENCE_SECONDS), detectors.sound_windows(path, cache), stems

    def beats():
        music = Path(arguments["music"]["path"])
        music_meta = media.info(music, cache)
        lead = profiles.leads(music_meta)
        grid = profiles._beats(path, cache, arguments["music"], meta, *profiles.leads(meta))
        if len(grid) == 2:
            return grid
        return grid, profiles._grid(music, cache, lead[1], profiles._sound(music_meta, lead[1]))

    parts = {"checked": lambda: media.render_check(path, cache, expect=expect or None, structured=True),
             **({"picture": picture} if video else {}), **({"sound": sound} if audio else {}),
             **({"beats": beats} if arguments.get("music") and video else {})}
    found = {}
    with ThreadPoolExecutor(3) as pool:
        for name, future in [(name, pool.submit(copy_context().run, build)) for name, build in parts.items()]:
            try:
                found[name] = future.result()
            except Exception as error:   # one failed pass costs its own checks; it is said, never passed over
                found[name] = error
    if isinstance(found["checked"], Exception):   # the main pass: without it there is no audit
        raise found["checked"]
    return found, expect


def _why(error):
    return str(error)[:200] if isinstance(error, ToolError) else type(error).__name__


# Checks

def _delivery(audit, checked, expect, meta, video, audio, lead):
    """What render_check found, and the streams."""
    source = "FFmpeg decode and probe"
    timed = video and audio and all(item.get(key) is not None for item in (video, audio) for key in ("start_time", "duration"))
    origin = min(video["start_time"], audio["start_time"]) if timed else 0
    ends = sorted(item["start_time"] + item["duration"] - origin for item in (video, audio)) if timed else None
    for item in checked["findings"]:
        if item["code"] == "black_outside_allowed":
            continue   # listed interval by interval in _black
        severity = "info" if item["code"] == "mostly_black" else "blocker" if item["severity"] == "problem" else "warning"
        fields = {key: item.get(key) for key in ("start", "end", "value", "limit", "unit")}
        if item["code"] in ("audio_ends_early", "audio_ends_late") and ends:
            fields.update(start=round(ends[0], 6), end=round(ends[1], 6))
        audit.add(DOMAIN.get(item["code"], "integrity"), item["code"], severity, "measured", item["message"], source,
                  "Look at those frames." if severity == "info" else "Correct the edit or the export, or the expectation if it is wrong.", **fields)
    if video is None and any(key in expect for key in VIDEO_KEYS):
        audit.add("integrity", "video_missing", "blocker", "measured", "A picture is expected; the file has no video stream.", source, "Export with video.")
    if audio is None and any(key in expect for key in AUDIO_KEYS):
        audit.add("integrity", "audio_missing", "blocker", "measured", "Sound is expected; the file has no audio stream.", source, "Export with audio.")
    elif audio is None:
        audit.add("audio", "audio_absent", "info", "measured", "The file has no audio stream.", source, "Nothing, if a silent file is meant.")
    if video and video.get("variable_rate"):
        audit.add("integrity", "variable_frame_rate", "warning", "measured", f"The average rate is {video['fps']} fps for a nominal {video.get('nominal_fps')} fps.",
                  source, "Export at a constant rate.", value=video["fps"], limit=video.get("nominal_fps"), unit="fps")
    elif video and video.get("fps") and None not in (checked["decoded_frames"], video.get("duration")):
        planned = round(video["duration"] * video["fps"])
        if abs(checked["decoded_frames"] - planned) > 1:
            audit.add("integrity", "frame_count_off", "warning", "measured", f"{checked['decoded_frames']} frames were decoded; the length and the rate give {planned}.",
                      source, "Export again, and compare the frame count.", value=checked["decoded_frames"], limit=planned, unit="frames")
    audit.cover("streams", "integrity", required=True)
    audit.cover("decode", "integrity", required=True)
    audit.cover("expected_format", "integrity", *(() if expect else ("not_applicable", "no expect given")), required=bool(expect))
    if video and audio:
        starts = [item.get("start_time") for item in (video, audio)]
        audit.cover("av_ends", "sync", *(() if ends else ("unavailable", "a stream has no start time or duration")), required=True)
        if None not in starts and abs(starts[1] - starts[0]) > START_DELTA:
            late = starts[1] > starts[0]
            audit.add("sync", "audio_starts_late" if late else "audio_starts_early", "warning", "measured",
                      f"The sound starts {round(abs(starts[1] - starts[0]), 3)} s {'after' if late else 'before'} the picture.", "FFprobe stream times",
                      "Check the first sound event and the export.", start=0.0, end=round(abs(starts[1] - starts[0]), 6),
                      value=round(abs(starts[1] - starts[0]), 6), limit=START_DELTA, unit="s")
    else:
        audit.cover("av_ends", "sync", "not_applicable", "needs picture and sound")


def _black(audit, checked, expect, duration, fps):
    """Black intervals. Returns all of them, allowed or not: the other picture checks leave them alone."""
    every = checked["black_intervals"]
    if "allowed_black" in expect:
        items, total = checked["unexpected_black"], checked["unexpected_black_total"]
        for item in items:
            audit.add("video", "black_outside_allowed", "blocker", "measured", f"Black from {item['start']} to {item['end']} s, outside expect.allowed_black.",
                      "FFmpeg blackdetect", "Fill the gap, or add the span if it is planned.", start=item["start"], end=item["end"], value=item["duration"], unit="s")
        audit.accepted["allowed_black"] = max(0, checked["black_intervals_total"] - total)
    else:
        items, total = every, checked["black_intervals_total"]
        for item in items:
            inside = item["start"] > 0.001 and item["end"] < duration - 0.001
            missing = inside and fps and item["duration"] <= SHORT_BLACK_FRAMES / fps
            audit.add("video", "black_flash" if missing else "black", "warning", "likely" if missing else "measured",
                      f"{'One or two black frames' if missing else 'Black'} from {item['start']} to {item['end']} s"
                      + (" between two pictures: likely a gap between clips." if missing else ". expect.allowed_black was not given, so whether it is planned is unknown."),
                      "FFmpeg blackdetect", "Look at the cut." if missing else "Declare it in expect.allowed_black if it is planned.",
                      start=item["start"], end=item["end"], value=item["duration"], unit="s")
    audit.cover("black", "video", *(() if total <= len(items) else ("truncated", f"{total} intervals, the first {len(items)} listed")), required=True)
    return every


def _picture(audit, found, expect, checked, blacks, video, lead):
    """Shots, holds, repeated frames, flashes, exposure and borders."""
    names = ("still_picture", "repeated_frames", "light_flashes", "exposure", "borders")
    if isinstance(found, Exception):
        for name in ("short_shots", *names):
            audit.cover(name, "editing" if name == "short_shots" else "video", "unavailable", f"the picture pass failed: {_why(found)}", required=True)
        return []
    scenes, series = found
    fps = video.get("fps") or 0
    frame = 1 / fps if fps else INTENT_TOLERANCE
    blackness = lambda start, end: sum(max(0, min(end, b) - max(start, a)) for a, b in black) / max(end - start, 1e-9)   # share of a span that is black
    overlaps = lambda start, end, spans: any(start < b + frame / 2 and a - frame / 2 < end for a, b in spans)
    black = [(item["start"], item["end"]) for item in blacks]
    lit = []
    if series is None:
        for name in names:
            audit.cover(name, "video", "unavailable", "variable frame rate: frames cannot be placed")
    else:
        rate = float(profiles.nominal_rate(video))
        at = lambda number: round(lead + number / rate, 6)
        tolerance = max(INTENT_TOLERANCE, 1 / rate)
        motion = series["motion_frames"]
        held = detectors.holds(motion, rate)
        flashes = [(first, last, jump) for first, last, jump in detectors.flashes(series["luma_frames"]) if blackness(at(first), at(last + 1)) < 0.5]
        lit = [(at(first), at(last + 1)) for first, last, _ in flashes]

        def one_flash(item):
            first, last, jump = item
            audit.add("video", "light_flash", "warning", "likely", f"The whole picture gets {'brighter' if jump > 0 else 'darker'} for {last - first + 1} frame(s) at {at(first)} s, then comes back.",
                      "frame luma", "Look at the cut, or declare it in intent.flashes.", start=at(first), end=at(last + 1), value=abs(jump), limit=detectors.FLASH, unit="luma")
        kept = []
        for item in flashes:
            if any(abs(at(item[0]) - moment) <= tolerance for moment in audit.intent.get("flashes", [])):
                audit.accepted["flashes"] = audit.accepted.get("flashes", 0) + 1
            else:
                kept.append(item)
        audit.several(kept, one_flash, lambda more, item: audit.add("video", "light_flash", "warning", "likely", f"{more} more flashes of the picture, the next at {at(item[0])} s.",
                                                                  "frame luma", "Look at them in order.", start=at(item[0]), count=more))
        still = [(at(first), at(last + 1)) for first, last in held]
        still = [(a, b) for a, b in still if blackness(a, b) < 0.8 and not audit.meant("still", a, b, tolerance)]
        audit.several(still, lambda span: audit.add(
            "video", "still_picture", "warning", "measured", f"The picture does not change from {span[0]} to {span[1]} s.", "frame difference",
            "A freeze or a missing clip, unless a still, a card or a hold is meant: declare it in intent.still.", start=span[0], end=span[1],
            value=round(span[1] - span[0], 3), limit=detectors.STILL_SECONDS, unit="s"),
            lambda more, span: audit.add("video", "still_picture", "warning", "measured", f"{more} more still stretches, the next at {span[0]} s.", "frame difference",
                                         "Look at them in order.", start=span[0], count=more))
        spans, single = detectors.repeats(motion, rate, held)
        for first, last, pictures in spans:
            audit.add("video", "lower_source_rate", "info", "likely", f"From {first} to {last} s about {pictures} pictures a second are distinct in a {round(rate, 2)} fps file: "
                      "slower material, or a low playback speed.", "frame difference", "Nothing, if the source has that rate.", start=round(lead + first, 6),
                      end=min(round(lead + last, 6), at(len(motion))), value=pictures, limit=round(rate, 3), unit="fps")
        single = [number for number in single if not overlaps(at(number), at(number + 1), lit)]
        audit.several(single, lambda number: audit.add(
            "video", "repeated_frame", "warning", "likely", f"The frame at {at(number)} s repeats the one before while the picture moves: a stutter.", "frame difference",
            "Compare with the source clip at this place.", start=at(number), end=at(number + 1)),
            lambda more, number: audit.add("video", "repeated_frame", "warning", "likely", f"{more} more repeated frames, the next at {at(number)} s.", "frame difference",
                                           "Compare with the source clip.", start=at(number), count=more))
        for kind, first, last in detectors.exposure(series["luma_low"], series["luma_high"]):
            a, b = round(lead + first / 2, 6), min(round(lead + (last + 1) / 2, 6), at(len(motion)))
            if blackness(a, b) < 0.8 and not audit.meant(kind, a, b, 0.5):
                audit.add("video", f"very_{kind}", "info", "possible", f"Almost the whole picture is nearly {'black' if kind == 'dark' else 'white'} from {a} to {b} s.",
                          "frame luma", f"Look at it, or declare it in intent.{kind}.", start=a, end=b)
        bars = detectors.borders(series["box"], video.get("width"), video.get("height"))
        if bars and audit.intent.get("borders"):
            audit.accepted["borders"] = 1
        elif bars:
            audit.add("video", "black_borders", "warning", "measured", "Black bars for the whole file: " + ", ".join(f"{side} {size} %" for side, size in bars.items()) + ".",
                      "FFmpeg cropdetect", "Reframe the picture, or pass intent.borders if they are meant.", value=max(bars.values()), unit="percent")
        for name in names:
            audit.cover(name, "video")
    short = [item for item in scenes["short_shots"] if not overlaps(item["start"], item["end"], black + lit)]
    kept = []
    for item in short:
        if any(abs(item["start"] - moment) <= frame + 0.001 for moment in audit.intent.get("flashes", [])):
            audit.accepted["flashes"] = audit.accepted.get("flashes", 0) + 1
        else:
            kept.append(item)
    audit.several(kept, lambda item: audit.add(
        "editing", "short_shot", "warning", "likely", f"A shot of {item['frames']} frame(s) at {item['start']} s: a leftover of a cut, or a flash.", "FFmpeg scdet",
        "Look at the cut, or declare it in intent.flashes.", start=item["start"], end=item["end"], value=item["frames"], unit="frames"),
        lambda more, item: audit.add("editing", "short_shot", "warning", "likely", f"{more} more shots of one or two frames, the next at {item['start']} s.", "FFmpeg scdet",
                                     "Look at them in order.", start=item["start"], count=more))
    cut_short = ("truncated", f"{scenes['count']} scene changes, the first {len(scenes['changes'])} kept") if scenes["truncated"] else ()
    audit.cover("short_shots", "editing", *cut_short, required=bool(cut_short))
    if expect.get("cuts") is not None and checked.get("scene_changes") is not None:
        extra = [item for item in checked["scene_changes"] if not any(abs(item["time"] - moment) <= frame + 0.001 for moment in expect["cuts"])]
        audit.several(extra, lambda item: audit.add(
            "editing", "cut_unexpected", "warning", "likely", f"A cut at {item['time']} s is not in expect.cuts (fast motion can look like one).", "FFmpeg scdet",
            "Look at it, or add it to expect.cuts.", start=item["time"], value=item["score"], unit="percent"),
            lambda more, item: audit.add("editing", "cut_unexpected", "warning", "likely", f"{more} more cuts not in expect.cuts, the next at {item['time']} s.", "FFmpeg scdet",
                                         "Compare with the edit.", start=item["time"], count=more))
        lost = checked["scene_changes_total"] - len(checked["scene_changes"])
        audit.cover("unexpected_cuts", "editing", *(("truncated", f"{lost} cuts were not compared") if lost > 0 else ()), required=lost > 0)
    else:
        audit.cover("unexpected_cuts", "editing", "not_applicable", "no expect.cuts")
    return scenes["changes"]


def _beats(audit, found, changes, rate, lead):
    if found is None:
        audit.cover("beats", "editing", "not_applicable", "no music given")
    elif isinstance(found, Exception) or found[0] is None:   # asked for: a check that could not be made is never passed over
        audit.cover("beats", "editing", "unavailable", _why(found) if isinstance(found, Exception) else found[1], required=True)
    elif min(found[1]["thirds"]) < STEADY * max(found[1]["thirds"]):
        audit.cover("beats", "editing", "unavailable", "the music has no single steady tempo: no beat can be placed with confidence", required=True)
    elif rate is None:
        audit.cover("beats", "editing", "unavailable", "variable frame rate", required=True)
    else:
        frames = [round((item["time"] - lead) * float(rate)) for item in changes]
        offsets = [(frame, float(offset)) for frame in frames if (offset := profiles.beat_offset(frame, rate, found[0])) is not None]
        off = [(frame, offset) for frame, offset in offsets if abs(offset) > OFF_BEAT]
        audit.cover("beats", "editing", "measured", f"{len(offsets)} cuts against {found[1]['bpm']} BPM")
        if off and audit.intent.get("off_beat"):
            audit.accepted["off_beat"] = len(off)
        elif off:
            audit.add("editing", "cuts_off_beat", "info", "measured", f"{len(off)} of {len(offsets)} cuts are more than {round(OFF_BEAT * 1000)} ms from the nearest beat, the first by "
                      f"{round(off[0][1] * 1000)} ms.", "beat grid of the given music", "Nothing, if the cuts follow the action; else compare cutbridge_profile's cut_to_beat.",
                      start=round(lead + off[0][0] / float(rate), 6), value=len(off), limit=len(offsets), unit="cuts", count=len(off))


def _sound(audit, found, checked, expect, meta, asked_stems):
    limits = [key for key in ("lufs_min", "lufs_max", "true_peak_max") if key in expect]
    audit.cover("loudness", "audio", "measured", "" if limits else "no limit given: read it in measures", required=bool(limits))
    peak = checked["true_peak_dbfs"]
    if "true_peak_max" not in expect and peak is not None and peak > 0:
        audit.add("audio", "true_peak_above_zero", "warning", "measured", f"The true peak is {peak} dBTP: it clips when played.", "FFmpeg ebur128", "Lower the mix or add a limiter.",
                  value=peak, limit=0, unit="dBTP")
    if checked["audio_stream_count"] > 1:
        audit.cover("other_audio_streams", "audio", "unavailable", f"{checked['audio_stream_count'] - 1} more audio stream(s) not measured")
    if isinstance(found, Exception):
        for name in ("silence", "sound_cuts", "level_jumps"):
            audit.cover(name, "audio", "unavailable", f"the sound pass failed: {_why(found)}", required=True)
        audit.cover("music_under_speech", "audio", "unavailable", "the sound pass failed", required=asked_stems)
        return
    silences, windows, stems = found
    for item in silences["silences"]:
        if not audit.meant("silence", item["start"], item["end"], INTENT_TOLERANCE):
            where = " at the start" if item["start"] <= 0.001 else " at the end" if item["end"] >= meta["duration"] - 0.05 else ""
            audit.add("audio", "silence", "warning", "measured", f"Silence{where} from {item['start']} to {item['end']} s.", "FFmpeg silencedetect at -50 dBFS",
                      "Declare it in intent.silence if it is planned.", start=item["start"], end=item["end"], value=round(item["end"] - item["start"], 3),
                      limit=SILENCE_SECONDS, unit="s")
    audit.cover("silence", "audio", *(("truncated", f"{silences['count']} silences, the first {len(silences['silences'])} listed") if silences["truncated"] else ()),
                required=silences["truncated"])
    origin = float(profiles.leads(meta)[1])
    at = lambda index: round(origin + index * detectors.WINDOW, 3)
    audit.several(detectors.clicks(windows["step"]), lambda index: audit.add(
        "audio", "sound_click", "warning", "likely", f"A click at {at(index)} s: the sound jumps from one sample to the next.", "sample steps over 20 ms",
        "Listen there; add a short fade at the cut.", start=at(index), end=at(index + 1), value=windows["step"][index], limit=detectors.CLICK, unit="of full scale"),
        lambda more, index: audit.add("audio", "sound_click", "warning", "likely", f"{more} more clicks, the next at {at(index)} s.", "sample steps over 20 ms",
                                      "Listen to them in order.", start=at(index), count=more))
    level = detectors.cut_at_end(windows["rms_db"])
    if level is not None:
        audit.add("audio", "sound_cut_at_end", "info", "likely", f"The file ends while the sound still plays ({level} dBFS): no fade.", "level of the last 60 ms",
                  "Add a fade out, unless a hard end or a loop is meant.", start=at(max(0, len(windows["rms_db"]) - 4)), end=at(len(windows["rms_db"])), value=level,
                  limit=detectors.LOUD_END, unit="dBFS")
    audit.cover("sound_cuts", "audio")
    audit.several(detectors.level_jumps(windows["rms_db"]), lambda item: audit.add(
        "audio", "level_jump", "info", "possible", f"The sound gets {abs(item[1])} dB {'louder' if item[1] > 0 else 'quieter'} at once at {at(item[0])} s.", "level over 1 s",
        "Listen there: a level left uneven between two clips, or a planned contrast.", start=at(item[0]), value=item[1], limit=detectors.LEVEL_JUMP, unit="dB"),
        lambda more, item: audit.add("audio", "level_jump", "info", "possible", f"{more} more jumps of level, the next at {at(item[0])} s.", "level over 1 s",
                                     "Listen to them in order.", start=at(item[0]), count=more))
    audit.cover("level_jumps", "audio")
    _stems(audit, stems, len(windows["rms_db"]), at, asked_stems)


def _stems(audit, stems, length, at, asked):
    """Speech against music, only from separate stems: in the mix nothing tells them apart."""
    if not asked:
        audit.cover("music_under_speech", "audio", "not_applicable", "needs one file for the speech and one for the music (stems)")
        return
    for role, windows in stems:
        if abs(len(windows["rms_db"]) - length) * detectors.WINDOW > 0.25:
            audit.add("audio", "stem_length_differs", "warning", "measured", f"The {role} stem lasts {round(len(windows['rms_db']) * detectors.WINDOW, 2)} s, the file "
                      f"{round(length * detectors.WINDOW, 2)} s: they may not start together.", "decoded sound", "Export the stems over the same region as the file.")
    of = lambda role: [windows["rms_db"] for name, windows in stems if name == role]
    if not of("speech") or not of("music"):
        audit.cover("music_under_speech", "audio", "unavailable", "needs a speech stem and a music stem", required=True)
        return
    result = detectors.balance(detectors.mix(of("speech")), detectors.mix(of("music")))
    if result is None:
        audit.cover("music_under_speech", "audio", "unavailable", "the speech stem is silent", required=True)
        return
    audit.cover("music_under_speech", "audio", "measured", f"music {result['median_gap_db']} dB under {result['speech_seconds']} s of speech (median)", required=True)
    audit.several(result["masked"], lambda item: audit.add(
        "audio", "music_over_speech", "warning", "measured", f"From {round(item[0], 1)} to {round(item[1], 1)} s the music is only {item[2]} dB under the speech.", "level of the stems over 0.4 s",
        "Lower or duck the music there (vegas_set_audio duck).", start=round(item[0], 3), end=round(item[1], 3), value=item[2], limit=detectors.MASKED, unit="dB"),
        lambda more, item: audit.add("audio", "music_over_speech", "warning", "measured", f"{more} more places, the next at {round(item[0], 1)} s.", "level of the stems over 0.4 s",
                                     "Duck the music under the speech.", start=round(item[0], 3), count=more, value=min(row[2] for row in result["masked"][LISTED:]),
                                     limit=detectors.MASKED, unit="dB"))


def _timeline(audit, link, preflight, region, lead=0.0):
    """The preflight's findings, placed on the file through the rendered region, whose first frame is the file's first picture (at lead)."""
    if preflight is None:
        audit.cover("timeline", "effects", *(("unavailable", "no preflight given: this audit says nothing about the timeline") if link is None else
                                             ("stale" if link["status"] in ("stale", "mismatch") else "unavailable", f"preflight not used: {link['reason']}")), required=link is not None)
        return
    first, last = region["start"], region["start"] + region["duration"]
    items = preflight.get("findings") if isinstance(preflight.get("findings"), list) else []
    for item in items:
        code, start, end = str(item.get("code")), item.get("start"), item.get("end")
        severity = "info" if code in ABOUT_THE_EXPORT else "blocker" if item.get("severity") == "problem" else "warning"
        message, fields = str(item.get("message")), {}
        if _finite(start):
            end = end if _finite(end) else start
            fields.update(timeline_start=start, timeline_end=end)
            if end <= first and start < first or start >= last:
                severity, message = "info", f"Outside the exported region: {message}"
            else:
                fields.update(start=round(max(0.0, start - first) + lead, 6), end=round(min(end, last) - first + lead, 6))
        audit.add(PREFLIGHT_DOMAIN.get(code, "effects"), code, severity, "measured", message, "vegas_preflight", "Correct it on the timeline, then export again." if
                  severity != "info" else "Nothing for this file.", track_index=item.get("track_index"), event_id=item.get("event_id"), **fields)
    total = sum(value for value in (preflight.get("problems"), preflight.get("warnings")) if isinstance(value, int))
    cut = bool(preflight.get("truncated")) or total > len(items)
    audit.cover("timeline", "effects", *(("truncated", f"the preflight found {total} faults and lists {len(items)}") if cut else ("measured", link.get("reason", ""))), required=True)


def _region(audit, receipt, checked, expect, fps):
    """The file against the receipt of its own export."""
    seconds, asked = checked["decoded_seconds"], receipt["duration"]
    if "duration" not in expect and seconds is not None and abs(seconds - asked) > max(0.1, 2 / fps if fps else 0):
        audit.add("integrity", "region_length_differs", "warning", "measured", f"The file lasts {seconds} s, the exported region {asked} s.", "render receipt", "Export again.",
                  value=seconds, limit=asked, unit="s")
    project = receipt.get("project_fps")
    if _finite(project) and fps and abs(project - fps) > 0.01:
        audit.add("integrity", "rate_differs_from_project", "warning", "measured", f"The file has {fps} fps, the project {round(project, 3)} fps: frames are blended, repeated or dropped.",
                  "render receipt", "Use a template at the project's rate.", value=fps, limit=round(project, 6), unit="fps")
    for text in [text for text in receipt.get("warnings") or [] if isinstance(text, str)][:LISTED]:
        audit.add("integrity", "export_warning", "info", "measured", text[:500], "render receipt", "Read it before sharing the file.")


def _direction(audit, ws, bridge, path, cache, video):
    """The file against the kit the intention in force adopts, and the memory cases that intention does not name."""
    current = direction.current_intention(ws) if ws is not None else None
    if current is None:
        audit.cover("direction", "direction", "not_applicable", "no workspace given" if ws is None else "the workspace has no intention in force")
        return
    intention_id, intention, kit_id, kit = current
    for row in direction._memory(intention_id, intention, bridge)["always"]:
        if row["treatment"] is None and not row.get("created_after_intention"):
            audit.add("direction", "memory_case_not_named", "info", "measured", f"The intention does not say whether it follows the user's case {row['case']}.", "direction workspace",
                      "Read the case with cutbridge_memory and name it in the intention.")
    if kit is None:
        audit.cover("direction", "direction", "not_applicable", "the intention adopts no kit: nothing measurable to compare with")
        return
    declared = [key for key in ("subtitles", "safe_zones") if key in kit]
    if declared:
        audit.cover("kit_by_eye", "direction", "human_required", f"{', '.join(declared)}: written in the kit, never measured")
    wanted = [key for key in ("palette", "rhythm", "loudness") if key in kit]
    if not wanted:
        audit.cover("direction", "direction", "not_applicable", "the kit declares nothing that is measured")
        return
    try:
        measured = profiles.profile(path, cache, picture=True)
    except Exception as error:
        audit.cover("direction", "direction", "unavailable", f"the profile failed: {_why(error)}", required=True)
        return
    whole, absent = measured["summaries"]["whole"], []
    next_step = "Correct it, or record in the intention why this edit departs from the kit."
    if "palette" in kit:
        result = direction._palette(kit, whole)
        absent += [result["absent"]] if "absent" in result else []
        for row in result.get("colours", []):
            if row["distance"] > result["tolerance_distance"]:
                audit.add("direction", "kit_colour_absent", "warning", "measured", f"The kit's {row['color']} is not in the picture: the nearest colour is {row['nearest']}.",
                          f"kit {kit_id}", next_step, value=row["distance"], limit=result["tolerance_distance"], unit="RGB distance")
    for key, name, measure, limit, unit in (("rhythm", "kit_rhythm_differs", "average_shot_seconds", "tolerance_seconds", "s"),
                                            ("loudness", "kit_loudness_differs", "integrated_lufs", "tolerance_lu", "LU")):
        if key in kit:
            result = (direction._rhythm(kit, whole) if key == "rhythm" else direction._loudness(kit, measured))
            absent += [result["absent"]] if "absent" in result else []
            if measure in result and abs(result[measure]["difference"]) > result[limit]:
                row = result[measure]
                audit.add("direction", name, "warning", "measured", f"{'The average shot lasts' if key == 'rhythm' else 'The integrated loudness is'} {row['measured']} "
                          f"{'s' if key == 'rhythm' else 'LUFS'}; the kit asks for {row['target']}.", f"kit {kit_id}", next_step, value=abs(row["difference"]), limit=result[limit], unit=unit)
    audit.cover("direction", "direction", *(("unavailable", "; ".join(absent)[:300]) if absent else ("measured", f"against kit {kit_id}: {', '.join(wanted)}")))


# The audit

def _audit(bridge, arguments, ws):
    """Every measure and every finding, ranked. Nothing is written but the media cache."""
    inputs = [Path(arguments["path"]), *(Path(item["path"]) for item in ([arguments["music"]] if "music" in arguments else []) + arguments.get("stems", []))]
    before = [direction.identity(item) for item in inputs]
    digests = {item: media.file_sha256(item) for item in dict.fromkeys(inputs)}
    with media.content_keys(digests):
        return _inspect(bridge, arguments, ws, inputs, before, digests)


def _inspect(bridge, arguments, ws, inputs, before, digests):
    path, cache = inputs[0], bridge.media_cache()
    meta = media.info(path, cache)
    if not meta.get("duration"):
        raise ToolError("The file has no known duration: pass a finished video or audio file.")
    video = next((stream for stream in meta["streams"] if stream["type"] == "video"), None)
    audio = next((stream for stream in meta["streams"] if stream["type"] == "audio"), None)
    if video and "attached_pic" in video["disposition"]:   # every pass maps the first video stream
        raise ToolError("The file's first video stream is a cover picture: it would be measured as the picture. Remove the cover first (FFmpeg: -map 0 -map -0:v:0 -c copy).")
    audit = Audit(arguments.get("intent") or {})
    found, expect = _measure(path, cache, arguments, meta, video, audio)
    checked, given = found["checked"], arguments.get("expect") or {}
    rate = profiles.nominal_rate(video) if video and not video.get("variable_rate") and (video.get("nominal_fps") or video.get("fps")) else None
    lead = float(profiles.leads(meta)[0]) if video else 0.0
    target = {**before[0], "sha256": digests[path]}

    _delivery(audit, checked, given, meta, video, audio, lead)
    if video:
        blacks = _black(audit, checked, expect, meta["duration"], video.get("fps"))
        changes = _picture(audit, found["picture"], expect, checked, blacks, video, lead)
        _beats(audit, found.get("beats"), changes, rate, lead)
    else:
        audit.cover("picture", "video", "not_applicable", "no video stream")
    if audio:
        _sound(audit, found["sound"], checked, given, meta, bool(arguments.get("stems")))
    else:
        audit.cover("sound", "audio", "not_applicable", "no audio stream")
        if arguments.get("stems"):
            audit.cover("music_under_speech", "audio", "unavailable", "no rendered audio to check against the supplied stems", required=True)

    links, receipt, preflight = {}, None, None
    if "render_job_id" in arguments:
        links["render"], receipt = _render_link(bridge, arguments["render_job_id"], target)
        status = links["render"]["status"]
        audit.cover("export_receipt", "integrity", *(() if receipt else ("stale" if status == "stale" else "unavailable", links["render"]["reason"])), required=True)
        if receipt:
            _region(audit, receipt, checked, given, (video or {}).get("fps"))
    if "preflight_job_id" in arguments:
        links["preflight"], preflight = _preflight_link(bridge, arguments["preflight_job_id"], receipt)
    _timeline(audit, links.get("preflight"), preflight, links.get("render", {}).get("region"), lead)
    _direction(audit, ws, bridge, path, cache, video)
    for name, (domain, detail) in HUMAN.items():
        if name == "watch_and_listen" or video and (audio or domain != "sync"):
            audit.cover(name, domain, "human_required", detail)
    for key, count in audit.accepted.items():
        if count:
            audit.add("intent", "declared", "info", "measured", f"{count} left out because {'expect' if key == 'allowed_black' else 'intent'}.{key} declares it.",
                      "arguments", "Nothing.", count=count)
    if [direction.identity(item) for item in inputs] != before or any(media.file_sha256(item) != digest for item, digest in digests.items()):
        raise ToolError("A file changed while it was measured: nothing was kept. Wait for the export to finish, then run the check again.")

    region = links.get("render", {}).get("region")
    for item in audit.findings:
        for key, name in (("start", "frame"), ("end", "end_frame")):
            if key in item and rate is not None:
                item[name] = max(0, round((item[key] - lead) * float(rate)))
        if region and receipt and "start" in item and "timeline_start" not in item:   # the file's first picture is the region's first frame
            item["timeline_start"] = round(region["start"] + item["start"] - lead, 6)
            if "end" in item:
                item["timeline_end"] = round(region["start"] + item["end"] - lead, 6)
        if "timeline_start" in item and receipt and _finite(receipt.get("project_fps")):
            item["timeline_frame"] = max(0, round(item["timeline_start"] * receipt["project_fps"]))
    findings = sorted(audit.findings, key=lambda item: (SEVERITY_RANK[item["severity"]], CERTAINTY_RANK[item["certainty"]], item.get("start", item.get("timeline_start", -1.0)),
                                                        item["code"], item["message"]))
    findings = [{"n": number, **item} for number, item in enumerate(findings, 1)]
    counts = {name: sum(1 for item in findings if item["severity"] == name) for name in SEVERITY_RANK}
    counts["by_domain"] = {}
    for item in findings:
        counts["by_domain"][item["domain"]] = counts["by_domain"].get(item["domain"], 0) + 1
    recipe = {"check_version": CHECKS_VERSION, **{key: arguments[key] for key in ("expect", "intent") if arguments.get(key)},
              **({"inputs": [{**stats, "sha256": digests[item]} for stats, item in zip(before[1:], inputs[1:])]} if len(before) > 1 else {})}
    measures = {key: value for key, value in {
        "duration": meta["duration"], "frames": checked["decoded_frames"], "width": checked["width"], "height": checked["height"], "fps": checked["fps"],
        "integrated_lufs": checked["integrated_lufs"], "true_peak_dbfs": checked["true_peak_dbfs"], "av_end_delta_seconds": checked["av_end_delta_seconds"],
        "black_seconds": checked["black_seconds"]}.items() if value is not None}
    fields = {"target": target, "verdict": _verdict(findings, audit.coverage), "scope": "linked" if preflight is not None else "render", "counts": counts, "measures": measures,
              "recipe": recipe, "links": links, "coverage": audit.coverage, "findings": findings}
    key = hashlib.sha256(json.dumps(fields, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:24]
    return {**fields, "audit_key": key}, before


def _verdict(findings, coverage):
    """fail: a blocker is measured. incomplete: a check it cannot do without is missing. review: something to look at. pass: none of these."""
    if any(item["severity"] == "blocker" for item in findings):
        return "fail"
    if any(item["required"] and item["status"] not in ("measured", "not_applicable") for item in coverage):
        return "incomplete"
    return "review" if any(item["severity"] == "warning" for item in findings) else "pass"


# Storing and reading back

def _pages(findings):
    """Findings by document, in order, each list under DOCUMENT_BYTES and 2000 items."""
    pages, size = [[]], 0
    for item in findings:
        weight = len(direction.canonical(item)) + FINDING_ID_BYTES
        if pages[-1] and (size + weight > DOCUMENT_BYTES or len(pages[-1]) == 2000):
            pages.append([])
            size = 0
        pages[-1].append(item)
        size += weight
    return pages


def _store(ws, audit, author):
    """The audit's document ID: the one already there when the same audit was kept before, else written, its further pages first."""
    with ws.lock():
        return _store_locked(ws, audit, author)


def _store_locked(ws, audit, author):
    docs = ws.index()
    for doc_id, info in reversed(docs.items()):
        if info.get("type") == "audit":
            document, modified = ws.read(doc_id, info)
            if document and not modified and document.get("audit_key") == audit["audit_key"]:
                return doc_id
    first, *others = _pages(audit["findings"])
    pages = [direction.put_server_locked(ws, "audit_page", {"audit_key": audit["audit_key"], "page": number, "findings": page}, author)["id"] for number, page in enumerate(others, 2)]
    return direction.put_server_locked(ws, "audit", {**audit, "findings": first, **({"pages": pages} if pages else {})}, author)["id"]


def _load(ws, audit_id):
    """A kept audit with all its findings. A lost or altered page is said and makes the audit incomplete; nothing is measured again."""
    docs = ws.index()
    info = docs.get(audit_id)
    if info is None or info.get("type") != "audit":
        raise ToolError(f"arguments.audit: no audit {audit_id} in this workspace. List them with cutbridge_direction (action list, type audit).")
    document, modified = ws.read(audit_id, info)
    if document is None or modified:
        raise ToolError(f"Audit {audit_id} is unreadable or was modified outside CutBridge: it proves nothing. Run the check again.")
    audit = {key: document[key] for key in ("target", "verdict", "scope", "counts", "measures", "recipe", "links", "coverage", "findings", "audit_key") if key in document}
    findings, lost = list(audit["findings"]), []
    for page_id in document.get("pages", []):
        page, modified = ws.read(page_id, docs.get(page_id, {}))
        if page is None or modified or page.get("audit_key") != audit["audit_key"]:
            lost.append(page_id)
        else:
            findings += page["findings"]
    audit.update(findings=findings, measured_utc=document["created_utc"])
    return without(audit, len(findings), len(lost)) if lost else audit


def without(audit, held, pages):
    """A kept audit some of whose pages are lost, as every reader must show it: a fail stays one, anything else is incomplete."""
    total = sum(value for name in SEVERITY_RANK if isinstance(value := audit["counts"].get(name), int))
    lost = {"check": "kept_findings", "domain": "integrity", "status": "incomplete", "required": True,
            "detail": f"{max(0, total - held)} of {total} findings are lost: {pages} page(s) missing or modified"}
    return {**audit, "coverage": [*audit["coverage"], lost], "verdict": "fail" if audit["verdict"] == "fail" else "incomplete"}


def _current(target, *, fresh=False):
    """Recheck stored digests on reads. A fresh audit just verified its inputs outside the workspace lock."""
    try:
        path = absolute_path(target["path"], file=True)
        now = direction.identity(path)
        if any(now[key] != target[key] for key in ("bytes", "modified_ns")):
            return False
        if fresh:
            return True
        if not target.get("sha256"):
            return None
        return media.file_sha256(path) == target["sha256"]
    except (OSError, ToolError):
        return None


def _reply(audit, arguments, audit_id=None):
    """One bounded page. Every page repeats the verdict, the totals and what was not checked."""
    if arguments.get("audit_key", audit["audit_key"]) != audit["audit_key"]:
        raise ToolError("audit_key does not match: the file, a receipt or what you declared changed since that page. Start again without offset and audit_key.")
    chosen = [item for item in audit["findings"] if arguments.get("domain") in (None, item["domain"])]
    offset, page, size = arguments.get("offset", 0), [], 0
    for item in chosen[offset:offset + arguments.get("limit", DEFAULT_LIMIT)]:
        size += len(json.dumps(item, separators=(",", ":")))
        if page and size > PAGE_BYTES:
            break
        page.append({**({"id": f"{audit_id}_q{item['n']}"} if audit_id else {}), **{key: value for key, value in item.items() if key != "id"}})
    after = offset + len(page)
    left = sum(1 for item in chosen[after:] if item["severity"] == "blocker")
    coverage = audit["coverage"]
    return {"kind": "quality", "verdict": audit["verdict"], "scope": audit["scope"], **({"audit": audit_id} if audit_id else {}), "audit_key": audit["audit_key"],
            "target": audit["target"], "current": _current(audit["target"], fresh="audit" not in arguments), **({"measured_utc": audit["measured_utc"]} if "measured_utc" in audit else {}),
            "measures": audit.get("measures", {}), "counts": audit["counts"],
            "measured": [item["check"] for item in coverage if item["status"] == "measured"],
            "coverage": [{key: value for key, value in item.items() if value is not False} for item in coverage if item["status"] != "measured"],
            "human_pending": sum(1 for item in coverage if item["status"] == "human_required"),
            "findings": page, "total": len(chosen), "offset": offset, "next_offset": after if after < len(chosen) else None,
            **({"blockers_after_page": left} if left else {}), "links": audit.get("links", {})}


def _seconds(arguments):
    """How long a background audit may run: its passes one after the other, though most run together."""
    return PASS_SECONDS * (4 + len(arguments.get("stems", [])) + ("music" in arguments) + (2 if "workspace" in arguments else 0)) + 120


def recheck(path, cache, changes, context=2.0, window=None):
    """Measure again only the analysis units whose read window touches a changed span, widened by `context` seconds. The reply
    labels its coverage. Whole-file measures (decoding errors, integrated loudness, true peak) and the shots assembled from all
    picture units are not recomputed here: not_recomputed says so. window is (core, overlap) seconds as analysis.windows takes it."""
    from .index import recheck_spans
    clock = analysis.clock(path, cache)
    if clock.get("duration") is None:
        raise ToolError("The file has no known duration, so its analysis windows cannot be laid out: run the full audit.")
    exact = clocks.exact(clock["duration"])
    plan = recheck_spans(changes, float(exact), context)
    spans = [(float(start), float(end)) for start, end in plan["spans"]]
    core, overlap = window or (analysis.CORE, analysis.OVERLAP)
    kinds = ([("picture", 0)] if clock.get("video") and clock["video"].get("rate") else []) + [("sound", n) for n in range(len(clock.get("audio", [])))]
    windows = analysis.windows(exact, core, overlap)
    results = []
    for item in windows:
        read = (float(clocks.exact(item["read"][0])), float(clocks.exact(item["read"][1])))
        if not any(read[0] < end and start < read[1] for start, end in spans):
            continue
        for kind, stream in kinds:
            results.append(analysis.analyse(Path(path), Path(cache), clock, {"kind": kind, "stream": stream, "core": item["core"], "read": item["read"]}))
    return {"coverage": plan["coverage"], "labelled": plan.get("labelled", "whole file: every unit is measured again"), "spans": plan["spans"],
            "context_seconds": context, "units_rechecked": len(results), "units_total": len(windows) * len(kinds), "results": results,
            "not_recomputed": [*plan["whole_file"], "shots (assembled from all picture units)", "sound assembly"]}


def call(bridge, arguments, author=None):
    """Audit a file (background: true, as a job of this process), or read a page of a kept audit."""
    ws = direction.Workspace(direction.workspace_folder(arguments["workspace"], bridge), bridge.home) if "workspace" in arguments else None
    if "audit" in arguments:
        return _reply(_load(ws, arguments["audit"]), arguments, arguments["audit"])

    def store(measured):
        audit, before = measured
        audit_id, warning = None, None
        if ws is not None:
            if direction.identity(before[0]["path"]) != before[0]:
                raise ToolError("The file changed before its audit was kept: nothing was stored. Run the check again.")
            try:
                audit_id = _store(ws, audit, author)
            except (ToolError, OSError) as error:   # the measurement stands (and is cached); say why it is not in the workspace
                warning = str(error)
        reply = _reply(audit, arguments, audit_id)
        return {**reply, "not_stored": warning} if warning else reply

    if arguments.get("background"):
        return bridge.quality_job(lambda: _audit(bridge, arguments, ws), store, _seconds(arguments))
    return store(_audit(bridge, arguments, ws))
