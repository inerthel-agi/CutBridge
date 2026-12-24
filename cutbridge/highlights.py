"""Highlight selection (1.5.0, lot D): candidate moments of the media index, scored per genre recipe, shortlisted, decided and evaluated.

A candidate is a range of one source around an anchor: an impact, a motion change, a reveal, a light shift, a level change, a viewed label
or a transcript cue. Each dimension names its evidence. Without evidence it is null, never a measured zero, and the score is the recipe's
weights normalised over the known dimensions; the evidence share is reported apart as coverage. A decision writes a new selection document
that supersedes the last one; the older document stays readable and its decisions carry over.
Picture moments inside a shot (light rise, static screen, frozen picture, sustained motion, motion onset) come from one cached 16x9
thumbnail per half second and the per-frame luma change; they name what was measured. Thresholds, recipe weights and the percentile basis
were set on synthetic fixtures and are not calibrated on footage. Duplicate checks sample 2 frames a second and 0.1 s envelopes: an approximation.
"""

import base64
import bisect
import hashlib
import itertools
import json
import math
import re
import secrets
import statistics
from collections import Counter
from pathlib import Path

from . import clocks, index, media, music, search
from .editorial import Action
from .records.common import ID, SECONDS, strings
from .schemas import BOOL, ToolError, obj

DIMENSIONS = ("intensity", "readability", "quality", "relevance", "novelty", "emotion", "music_fit", "narrative")
RECIPES = {name: dict(zip(DIMENSIONS, weights)) for name, weights in (
    ("gaming@1", (0.30, 0.15, 0.10, 0.15, 0.10, 0.10, 0.05, 0.05)),
    ("cinematic@1", (0.10, 0.20, 0.15, 0.10, 0.05, 0.15, 0.15, 0.10)),
    ("vertical@1", (0.20, 0.20, 0.10, 0.15, 0.10, 0.10, 0.05, 0.10)),
    ("vlog@1", (0.05, 0.10, 0.10, 0.20, 0.10, 0.15, 0.05, 0.25)))}
GENRE_RECIPE = {"gaming": "gaming@1", "trailer": "cinematic@1", "cinematic": "cinematic@1", "short": "vertical@1", "vlog": "vlog@1", "interview": "vlog@1"}
KINDS = ("shot", "sound", "transient", "level_change", "silence", "speech", "label", "unreadable")
PRIORITY = {"impact": 0, "manual": 1, "speech": 1, "label": 2, "level_change": 3, "motion_change": 4, "motion_onset": 4, "reveal": 5,
            "light_rise": 5, "light_shift": 6, "static_screen": 7, "frozen_picture": 8, "sustained_motion": 9, "pause": 5}
PICTURE_CUTS = ("motion_change", "reveal", "light_shift", "light_rise", "static_screen")   # a picture change on a cut may join an event across it
# Picture moments inside a shot (D2), measured on a grey 16x9 thumbnail every half second and the median per-frame luma change of the
# frames after it (0-255). Thresholds were set on the synthetic fixtures (session_b's reveal and shake, session_a's menu), not on footage.
PICTURE_STEP, THUMB_CELLS, SIGNAL_SECONDS = 0.5, 144, 600   # one cached decode per 600 s; the thumbnail is 16 x 9
SIGNAL_SHAPE = 1   # part of the cache key: bump when the stored signal changes
CALM_MOTION, SHAKE_MOTION, FAST_MOTION, MOTION_FULL = 1.0, 4.0, 3.0, 8.0
LUMA_DRIFT, STATIC_STEP, MENU_STEP = 2.0, 0.5, 10.0   # settled: mean level change per half second under this; static and a jump: mean cell change
HOLD_SAMPLES, POST_SAMPLES, MAX_GAP, REVEAL_RISE = 2, 3, 12, 12.0   # reveal: holds of 1 s and 1.5 s, a change of at most 6 s, brighter by 12
MENU_SAMPLES, FREEZE_SAMPLES, SHAKE_SAMPLES, MENU_CONTRAST = 6, 3, 4, 10.0   # menu: 3 s structured screen; freeze: 1.5 s; shake: 2 s
FRAME_TIME = re.compile(r"pts_time:(\S+)")
MAX_ANCHORS, MAX_KEPT, MAX_SOURCES, MAX_DECISIONS = 4000, 80, 256, 128
FUSE_SECONDS, IMPACT_MIN, LEVEL_STEP = 1.0, 0.3, 6.0
IMPACT_TWIN = 0.2   # shortcut: impacts closer than this are one hit seen by several bands; a fixed guess, not measured on footage
MOVING, CALM, MOTION_STEP, MOTION_FULL, LUMA_SHIFT = 1.5, 0.5, 1.0, 8.0, 15.0   # motion is the mean luma change of 255
MENU_SECONDS, MENU_DETAIL = 3.0, 1.5
SETUP, PAYOFF, MAX_CONTEXT = 4.0, 3.0, 30.0
FLASH_SECONDS = 0.5   # a bright or clipped shot this short is a flash that belongs to a hit, not a scene cut
SPEECH_SLACK, PHRASE_SILENCE, BOUNDARY, ANCHOR_TOLERANCE = 2.0, 1.5, 0.5, 1.0
MUSIC_MS = 250.0
EMOTION = frozenset(search.fold(word) for word in ("laugh", "rire", "rires", "cry", "pleure", "scream", "cri", "shock", "surprise", "joy",
                                                   "cheer", "fear", "anger", "reaction", "applause"))
TERMINAL = (".", "!", "?", "\u2026")
MIN_COVERAGE, MMR_LAMBDA, VISUAL_BITS, SAMPLE_SECONDS, ENVELOPE_SECONDS = 0.5, 0.7, 10, 30.0, 0.1
FLAT_ENVELOPE = 0.1   # coefficient of variation under which an envelope carries no pattern to match
PAUSE_SECONDS, PAUSE_FULL = 1.5, 6.0   # a silence this long is a pause anchor where sound resumes; its strength is full at PAUSE_FULL
RECIPE_MAX_SECONDS = {"gaming@1": 45.0, "cinematic@1": 120.0, "vertical@1": 60.0, "vlog@1": 300.0}   # a range longer than this is excluded; shot-bounded ones may be short
MAX_HELD, MAX_EXCLUDED = 80, 20   # held: earlier candidates kept for a source outside this ranking; excluded: reasons listed in the reply
MIN_GENRE_LABELS = 5   # shortcut: a fixed floor for a readable genre sample, not a power calculation; genres under it are named as insufficient
NOT_MEASURED = "composition shifts (framing changes) are not measured: the picture evidence is motion, still reveals and light changes"
GROUP_STATES = ("duplicate", "uncertain", "replay", "alternate", "slowed")
NORMALISATION = ("intensity: percentile of its raw value among the candidates with sound, motion or impact evidence (ties at the midpoint); "
                 "other dimensions: absolute 0..1 from their own evidence; score: the recipe weights over the known dimensions; coverage: their share")
FIELDS = ("brief", "generation", "recipe", "weights", "sources", "candidates", "decisions", "groups", "relations", "pool", "normalisation",
          "constraints")

SOURCE = {"type": "string", "pattern": "^src_[0-9a-f]{12}$"}
CANDIDATE_ID = {"type": "string", "pattern": "^cand_[0-9a-f]{12}$"}
RANGE = obj({"source": SOURCE, "start": SECONDS, "end": SECONDS}, ("source", "start", "end"))
RANK = obj({"brief": ID, "recipe": strings(*RECIPES), "sources": {"type": "array", "maxItems": 64, "items": SOURCE},
            "setup_seconds": {"type": "number", "minimum": 0, "maximum": MAX_CONTEXT}, "payoff_seconds": {"type": "number", "minimum": 0, "maximum": MAX_CONTEXT},
            "forbidden": {"type": "array", "maxItems": 32, "items": RANGE}, "music_map": ID})
SHORTLIST = obj({"count": {"type": "integer", "minimum": 1, "maximum": 50}, "seconds": {"type": "number", "exclusiveMinimum": 0, "maximum": 3600},
                 "brief": ID, "selection": ID})
INSPECT = obj({"candidate": CANDIDATE_ID}, ("candidate",))
DECIDE = obj({"candidate": CANDIDATE_ID, "decision": strings("pin", "reject", "trim", "note"), "reason": {"type": "string", "minLength": 1, "maxLength": 400},
              "by": strings("user", "agent"), "start": SECONDS, "end": SECONDS}, ("candidate", "decision", "reason", "by"))
DUPLICATES = obj({"candidates": {"type": "array", "minItems": 2, "maxItems": 8, "items": CANDIDATE_ID},
                  "relations": {"type": "array", "maxItems": 32, "items": obj({"a": CANDIDATE_ID, "b": CANDIDATE_ID, "kind": strings("replay", "alternate", "slowed")}, ("a", "b", "kind"))}},
                 ("candidates",))
LABEL = obj({"source": SOURCE, "start": SECONDS, "end": SECONDS, "anchor": SECONDS, "mandatory": BOOL,
             "group": {"type": "string", "minLength": 1, "maxLength": 40}, "genre": strings(*GENRE_RECIPE)}, ("source", "start", "end"))
RATING_SHEET = obj({"count": {"type": "integer", "minimum": 1, "maximum": 20}})
EVALUATE = obj({"labels": {"type": "array", "minItems": 1, "maxItems": 200, "items": LABEL}, "k": {"type": "integer", "minimum": 1, "maximum": 10},
                "split": strings("calibration", "held_out"), "origin": strings("human", "agent", "synthetic"), "report": BOOL}, ("labels", "split", "origin"))


def _f(value):
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None


def _clamp(value):
    return min(1.0, max(0.0, value))


def _seen(row):
    """Label names a person or an agent confirmed by viewing; a file name never counts."""
    if row["value"].get("viewed") in (None, False):
        return []
    return [str(item["text"]) for item in row["value"].get("labels", []) if isinstance(item, dict) and item.get("text") and item.get("origin") != "metadata"]


def _named(row):
    return [str(item["text"]) for item in row["value"].get("labels", []) if isinstance(item, dict) and item.get("text")]


def _lanes(rows):
    """Rows of each kind as search lanes (sorted, with the longest row) for overlap queries."""
    grouped = {}
    for row in rows:
        grouped.setdefault(row["kind"], []).append(row)
    return {kind: search._lane(grouped.get(kind, [])) for kind in KINDS}


def _anchors(lanes):
    """(time, kind, strength, observation ids, text) for every event that may anchor a candidate."""
    out, previous = [], None
    for row in lanes["shot"][0]:
        motion, luma = _f(row["value"].get("motion")), _f(row["value"].get("luma"))
        if previous is not None and previous[0] is not None:
            before, luma_before = previous[0], previous[1]
            if motion is not None and motion - before >= MOTION_STEP:
                out.append((row["start"], "motion_change", min(1.0, (motion - before) / MOTION_FULL), [row["id"]], f"motion {before:.2f} to {motion:.2f}"))
            if motion is not None and before >= MOVING and motion <= CALM:
                out.append((row["start"], "reveal", min(1.0, before / MOTION_FULL), [row["id"]], f"still after motion {before:.2f}"))
            if luma is not None and luma_before is not None and abs(luma - luma_before) >= LUMA_SHIFT:
                out.append((row["start"], "light_shift", min(1.0, abs(luma - luma_before) / 100), [row["id"]], f"luma {luma_before:.0f} to {luma:.0f}"))
        previous = (motion, luma)
    for row in lanes["transient"][0]:
        strength = _f(row["value"].get("strength"))
        if strength is not None and strength >= IMPACT_MIN:
            out.append((row["start"], "impact", strength, [row["id"]], f"{row['value'].get('band')} band strength {strength:.2f}"))
    for row in lanes["level_change"][0]:
        change = _f(row["value"].get("change_db"))
        if change is not None and abs(change) >= LEVEL_STEP:
            out.append((row["start"], "level_change", min(1.0, abs(change) / 12), [row["id"]], f"level {change:+.1f} dB"))
    for row in lanes["speech"][0]:
        text = str(row["value"].get("text", "")).strip()
        if text:
            out.append((row["start"], "speech", 0.5, [row["id"]], text[:80]))
    for row in lanes["silence"][0]:   # a long pause anchors where the sound resumes: the line or the reaction that follows it
        length = row["end"] - row["start"]
        if length >= PAUSE_SECONDS:
            out.append((row["end"], "pause", min(1.0, length / PAUSE_FULL), [row["id"]], f"silence of {length:.1f} s, then sound"))
    for row in lanes["label"][0]:
        names = _named(row)
        if names:
            out.append((row["start"], "label", 0.5 if row["value"].get("viewed") not in (None, False) else 0.25, [row["id"]], ", ".join(names[:3])))
        if row["value"].get("user_words"):   # a moment the person named, as the agent reports it: its own anchor, measured or not
            text = ", ".join(names[:3]) or str(row["value"].get("description", ""))[:80] or "moment named by the user"
            out.append((row["start"], "manual", 0.5, [row["id"]], text))
    return out


def _mean(rows):
    return [sum(column) / len(rows) for column in zip(*rows)]


def _gap(a, b):
    """Mean absolute difference of two thumbnails (cells), 0-255."""
    return sum(abs(x - y) for x, y in zip(a, b)) / THUMB_CELLS


def _runs(flags, minimum):
    """(first, last) index of each run of true flags that lasts at least `minimum` samples."""
    out, start = [], None
    for k, flag in enumerate(list(flags) + [False]):
        if flag and start is None:
            start = k
        elif not flag and start is not None:
            if k - start >= minimum:
                out.append((start, k - 1))
            start = None
    return out


def _signal_window(path, base, start, length):
    """One FFmpeg decode of a window: a grey 16x9 thumbnail every half second (raw) and the per-frame luma change (signalstats YDIF),
    reduced to the median of the frames in [t, t + 0.5) for each thumbnail at t. Temporary files are removed by the caller."""
    stats, raw = base.with_suffix(".stats.txt"), base.with_suffix(".gray")
    graph = ("[0:v:0]scale=320:-2:out_range=pc,format=yuv420p,split=2[a][b];"
             f"[a]signalstats,metadata=mode=print:file={stats.name}[c];"
             f"[b]fps={round(1 / PICTURE_STEP)},scale=16:9,format=gray[d]")
    command = [media._tool("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{start:.6f}", "-t", f"{length:.6f}",
               "-i", str(path), "-filter_complex", graph, "-map", "[c]", "-f", "null", "-", "-map", "[d]", "-f", "rawvideo", "-pix_fmt", "gray", raw.name]
    media._run(command, 1800, cwd=base.parent)
    data = raw.read_bytes() if raw.is_file() else b""
    count = len(data) // THUMB_CELLS
    buckets = [[] for _ in range(count)]
    current = None
    for line in stats.read_text("ascii", errors="replace").splitlines() if stats.is_file() else []:
        if line.startswith("frame:"):
            found = FRAME_TIME.search(line)
            current = float(found[1]) if found else None
        elif line.startswith("lavfi.signalstats.YDIF=") and current is not None:
            k = math.floor(current / PICTURE_STEP + 1e-6)
            if 0 <= k < count:
                buckets[k].append(float(line.partition("=")[2]))
    motion = [round(statistics.median(values), 3) if values else None for values in buckets]
    return {"kind": "highlight_signal", "start": start, "length": round(length, 3), "samples": count,
            "thumbs": base64.b64encode(data[:count * THUMB_CELLS]).decode("ascii"), "motion": motion}


def _signal(path, cache, duration):
    """(thumbnails, motion) of a whole file: each 600 s window is decoded once and then read from the media cache."""
    thumbs, motion = [], []
    for start in range(0, math.ceil(duration), SIGNAL_SECONDS):
        length = min(SIGNAL_SECONDS, duration - start)
        if length < PICTURE_STEP:
            break
        found = media._cached(cache, media._key(path, "highlight_signal", start=start, length=round(length, 3), shape=SIGNAL_SHAPE),
                              lambda base, start=start, length=length: _signal_window(path, base, start, length))
        data = base64.b64decode(found["thumbs"])
        thumbs += [data[i:i + THUMB_CELLS] for i in range(0, len(data), THUMB_CELLS)]
        motion += found["motion"]
    return thumbs, motion


def _moments(thumbs, motion):
    """Picture moments inside shots, from the samples of one file (see the constants above). Each: {t, end, kind, strength, text}.
    The kinds name what was measured: light_rise (a settled hold, a change of at most 6 s, then a settled hold brighter by REVEAL_RISE,
    anchored where the picture first lies nearer the new hold; a leaving of a structured static screen is not one); static_screen (a
    static screen of 3 s or more, structured, entered by a jump of MENU_STEP); frozen_picture (a static hold of 1.5 s or more entered
    smoothly); sustained_motion (per-frame change of SHAKE_MOTION or more for 2 s: the shaky proxy, not a camera measure); motion_onset
    (a calm second followed by a fast second). Anchors are sample times, accurate to half a sample."""
    n = min(len(thumbs), len(motion))
    if n < 3:
        return []
    thumbs, motion = thumbs[:n], motion[:n]
    step = [None] + [_gap(thumbs[k], thumbs[k - 1]) for k in range(1, n)]
    luma = [sum(thumb) / THUMB_CELLS for thumb in thumbs]
    out = []

    def add(first, last, kind, strength, text):
        out.append({"t": round(first * PICTURE_STEP, 6), "end": round((last + 1) * PICTURE_STEP, 6), "kind": kind,
                    "strength": round(min(1.0, strength), 3), "text": text})

    screens = []   # (first, last) sample of each static screen: a leaving of one is not a reveal
    for s0, s1 in _runs([k > 0 and step[k] <= STATIC_STEP for k in range(n)], FREEZE_SAMPLES):
        if s0 < 2:
            continue
        entry, length = s0 - 1, s1 - s0 + 2
        jump = step[entry]
        if jump >= MENU_STEP:
            contrast = statistics.pstdev(_mean(thumbs[entry:s1 + 2]))
            if length >= MENU_SAMPLES and contrast >= MENU_CONTRAST:
                screens.append((entry, s1))
                add(entry, s1, "static_screen", jump / 40, f"static screen for {length * PICTURE_STEP:.1f} s, entered by a change of {jump:.0f} levels")
        else:
            add(entry, s1, "frozen_picture", 0.4, f"the same picture held for {length * PICTURE_STEP:.1f} s")
    holds = _runs([k > 0 and motion[k] is not None and motion[k] <= CALM_MOTION and abs(luma[k] - luma[k - 1]) <= LUMA_DRIFT for k in range(n)],
                  HOLD_SAMPLES)
    for (a0, a1), (b0, b1) in zip(holds, holds[1:]):
        if not 1 <= b0 - a1 - 1 <= MAX_GAP or b1 - b0 + 1 < POST_SAMPLES:
            continue
        before, after = _mean(thumbs[a0:a1 + 1]), _mean(thumbs[b0:b1 + 1])
        rise = sum(after) / THUMB_CELLS - sum(before) / THUMB_CELLS
        if rise < REVEAL_RISE or any(first <= a1 and a0 <= last for first, last in screens):   # leaving a static screen is not a reveal
            continue
        at = next((k for k in range(a1 + 1, b1 + 1) if _gap(thumbs[k], after) <= _gap(thumbs[k], before)), b0)
        add(at, b1, "light_rise", rise / 40, f"brighter by {rise:.0f} levels, then held {(b1 - b0 + 1) * PICTURE_STEP:.1f} s")
    for s0, s1 in _runs([motion[k] is not None and motion[k] >= SHAKE_MOTION for k in range(n)], SHAKE_SAMPLES):
        run = statistics.median(motion[s0:s1 + 1])
        add(s0, s1, "sustained_motion", run / MOTION_FULL, f"frame-to-frame change {run:.1f} of 255 for {(s1 - s0 + 1) * PICTURE_STEP:.1f} s")
    for k in range(2, n - 1):
        before, after = motion[k - 2:k], motion[k:k + 2]
        if None not in before + after and max(before) <= CALM_MOTION and min(after) >= FAST_MOTION:
            add(k, k, "motion_onset", min(after) / MOTION_FULL, f"change {max(before):.1f} to {min(after):.1f} of 255")
    return sorted(out, key=lambda moment: (moment["t"], moment["kind"]))


def _picture_moments(item, cache, signal=None):
    """(moments, None), or (None, reason) when the picture of this source cannot be read: nothing is then measured, never a zero.
    signal: what the index already measured of the picture (index.picture_signal); without it the file is decoded once for this."""
    if signal is not None:
        return _moments(*signal), None
    if not item.get("path") or item.get("duration") is None:
        return None, "no picture file or duration in the index"
    try:
        thumbs, motion = _signal(Path(item["path"]), cache, float(item["duration"]))
    except (ToolError, OSError) as error:
        return None, f"picture signal not measured: {str(error)[:200]}"
    return _moments(thumbs, motion), None


def _fuse(anchors, cuts):
    """Anchors that are one event: within FUSE_SECONDS of the group's first anchor, with no cut between them (a picture change may sit on its cut).
    Measured from the first anchor, not the last: a run of cuts every 0.5 s must not collapse into one candidate. Two impacts farther than
    IMPACT_TWIN apart are two moments, even inside one shot."""
    groups = []
    for anchor in sorted(anchors, key=lambda a: (a[0], PRIORITY[a[1]], a[4])):
        if groups:
            head = groups[-1][0]
            marks = {a[0] for a in groups[-1] if a[1] in PICTURE_CUTS} | ({anchor[0]} if anchor[1] in PICTURE_CUTS else set())
            crossed = cuts[bisect.bisect_right(cuts, head[0]):bisect.bisect_right(cuts, anchor[0])]
            twins = anchor[1] != "impact" or all(anchor[0] - a[0] <= IMPACT_TWIN for a in groups[-1] if a[1] == "impact")
            if twins and anchor[0] - head[0] <= FUSE_SECONDS and all(cut in marks for cut in crossed):   # every cut in between must carry a picture change
                groups[-1].append(anchor)
                continue
        groups.append([anchor])
    return groups


def _context(t, kind, bounds, lanes, duration, setup_s, payoff_s):
    """Setup and payoff around an anchor, bounded by the shot, the source and the user's limits; speech is not cut mid-utterance."""
    shot_start, shot_end = bounds if bounds else (0.0, duration)
    flags, notes = [], []
    want_start = max(0.0, t - setup_s)
    start = max(shot_start, want_start)
    for row in search._near(lanes["speech"], start, start + 1e-6):
        if row["start"] < start and row["start"] >= max(shot_start, want_start - SPEECH_SLACK):
            start = row["start"]
    if start > want_start + 1e-9:
        flags.append("setup_clipped")
        notes.append(f"setup starts at {start:.2f} s: limited by the shot start")
    want_end = min(duration, t + payoff_s)
    end = min(shot_end, want_end)
    for row in search._near(lanes["speech"], end - 1e-6, end + 1e-6):
        if row["start"] < end < row["end"]:
            if row["end"] <= min(shot_end, duration) and row["end"] - end <= SPEECH_SLACK:
                end = row["end"]
            else:
                flags.append("speech_cut")
                notes.append(f"speech cut at {end:.2f} s")
    if kind == "speech":
        cue = next((row for row in search._near(lanes["speech"], t, t + 1e-6) if row["start"] <= t), None)
        if cue is not None:
            if str(cue["value"].get("text", "")).strip().endswith(TERMINAL):
                end = max(end, min(cue["end"], shot_end))
            else:
                pauses = [row for row in search._near(lanes["silence"], cue["end"], cue["end"] + PHRASE_SILENCE) if row["start"] >= cue["end"] - 1e-6]
                if pauses:
                    end = max(end, min(shot_end, pauses[0]["start"]))
                else:
                    flags.append("phrase_end_unknown")
                    end = max(end, min(cue["end"], shot_end))
    if end < want_end - 1e-9 and "speech_cut" not in flags:
        flags.append("payoff_clipped")
        notes.append(f"payoff ends at {end:.2f} s: " + ("shot cut" if shot_end <= want_end else "source end"))
    if end - t < 1e-6:
        flags.append("no_payoff")
    return {"start": start, "end": end, "setup": [start, t] if start < t else None, "payoff": [t, end] if end > t else None,
            "flags": flags, "notes": notes}


def _raw(sid, clock, t, group, ctx, lanes, shot, median, music_doc, recipe, moments=(), measured=False):
    """One candidate with its raw dimension values (value, confidence, why); a missing value is None with the reason. moments are the
    picture moments of the source (see _moments); measured says whether they were read at all (none found is a measure too)."""
    start, end = ctx["start"], ctx["end"]
    shots = search._near(lanes["shot"], start, end)
    labels = search._near(lanes["label"], start, end)
    sounds = search._near(lanes["sound"], start, end)
    transients = search._near(lanes["transient"], start, end)
    speech = search._near(lanes["speech"], start, end)
    unreadable = bool(search._near(lanes["unreadable"], t, t + 1e-6))
    flags = list(ctx["flags"])
    flagsets = [set(row["value"].get("flags", [])) for row in shots]
    count = len(shots)
    shaky = sum("shaky" in f for f in flagsets)
    dark = sum("dark" in f for f in flagsets)
    clipped = sum(bool(f & {"clipped_high", "clipped_low"}) for f in flagsets)
    menu = median is not None and median > 0 and any(
        "still" in f and row["end"] - row["start"] >= MENU_SECONDS and (_f(row["value"].get("detail")) or 0.0) >= MENU_DETAIL * median
        for f, row in zip(flagsets, shots))
    seen = [name for row in labels for name in _seen(row)]
    named = [name for row in labels for name in _named(row)]
    emotional = {search.fold(name) for name in EMOTION}
    peaks = [_f(row["value"].get("peak_db")) for row in sounds]
    energy = max((peak for peak in peaks if peak is not None), default=None)
    motion_peaks = [_f(row["value"].get("motion_peak")) for row in shots]
    impacts = [_f(row["value"].get("strength")) for row in transients]
    parts = []
    if energy is not None:
        parts.append(_clamp((energy + 40) / 40))
    if any(value is not None for value in impacts):
        parts.append(max(value for value in impacts if value is not None))
    span = max(end - start, 1e-6)
    picture = [m for m in moments if m["t"] < end and start < m["end"]]
    shake_share = _clamp(sum(min(m["end"], end) - max(m["t"], start) for m in picture if m["kind"] == "sustained_motion") / span)
    picture_menu = any(m["kind"] == "static_screen" for m in picture)
    measures = [m["strength"] for m in picture if m["kind"] in ("light_rise", "motion_onset")]
    if measures:
        parts.append(max(measures))
    if any(value is not None for value in motion_peaks):   # motion that is a shake is a readability cost, never intensity: alone it counts for none
        if not shaky and not shake_share:
            parts.append(_clamp(max(value for value in motion_peaks if value is not None) / MOTION_FULL))
        elif not parts:
            parts.append(0.0)
    dims = {}
    dims["intensity"] = (sum(parts) / len(parts) if parts else None, "high" if energy is not None or any(v is not None for v in motion_peaks) else "medium",
                         "sound, motion or impact measured here" if parts else "no sound, motion or impact measured here")
    if count or measured:
        dims["readability"] = (_clamp(1 - 0.6 * max(shaky / count if count else 0.0, shake_share) - 0.3 * (dark / count if count else 0.0)
                                      - (0.3 if menu or picture_menu else 0.0)), "high" if count else "medium",
                               "from shake, dark and static-UI flags of the shots and the picture signal" if count else "from the picture signal only")
    else:
        dims["readability"] = (None, None, "no shot measured here")
    if count:
        dims["quality"] = (_clamp(1 - 0.5 * clipped / count - (0.3 if unreadable else 0.0)), "medium", "from clipped highlights or shadows and unreadable spans")
    else:
        dims["quality"] = (None, None, "no shot measured here")
    if seen:
        dims["relevance"] = (1.0, "medium", "viewed label: " + ", ".join(sorted(set(seen))[:3]))
    elif named:
        dims["relevance"] = (0.5, "low", "label from the file name or not viewed")
    else:
        dims["relevance"] = (None, None, "no label observation covers this range")
    if "manual" in {anchor[1] for anchor in group}:   # a moment the user placed is relevant by the user's own statement
        dims["relevance"] = (1.0, "high", "moment named by the user")
    if [name for name in seen if search.fold(name) in emotional]:
        dims["emotion"] = (1.0, "medium", "viewed emotional label")
    elif [name for name in named if search.fold(name) in emotional]:
        dims["emotion"] = (0.5, "low", "emotional label not viewed")
    elif seen:
        dims["emotion"] = (0.0, "medium", "viewed labels in range name no emotion")
    else:
        dims["emotion"] = (None, None, "no viewed label covers this range")
    music_value, music_why = None, "no music map given" if music_doc is None else "no beat, downbeat or accent near the anchor"
    if music_doc is not None:
        near = music.nearest(music_doc, t, kinds=("beat", "downbeat", "accent"))
        deltas = [abs(value["delta_ms"]) for value in near.values() if value]
        if deltas:
            music_value, music_why = _clamp(1 - min(min(deltas), MUSIC_MS) / MUSIC_MS), f"nearest accent {min(deltas):.0f} ms away"
    dims["music_fit"] = (music_value, "medium" if music_value is not None else None, music_why)
    if speech:
        last = max(speech, key=lambda row: row["end"])
        if any(row["start"] < end < row["end"] for row in speech):
            dims["narrative"] = (0.0, "high", "speech is cut at the payoff end")
        else:
            done = str(last["value"].get("text", "")).strip().endswith(TERMINAL)
            dims["narrative"] = (1.0 if done else 0.5, "medium", "spoken phrase ends at a boundary" if done else "spoken phrase has no terminal mark")
    else:
        dims["narrative"] = (None, None, "no transcript covers this range")
    if not count and not measured:
        flags.append("picture_unmeasured")
    if shaky or shake_share > 0:
        flags.append("shaky")
    if menu or picture_menu:
        flags.append("menu_like")
    if count and clipped * 2 >= count:
        flags.append("clipped")
    if unreadable:
        flags.append("unreadable")
    if not (clock or {}).get("audio"):
        flags.append("no_audio")
    if named and not seen:
        flags.append("unverified_label")
    reasons = [f"{kind} at {at:.2f} s: {text}" for at, kind, _strength, _ids, text in group[:3]] + ctx["notes"][:2]
    reasons += [f"{m['kind']} {m['t']:.2f} to {m['end']:.2f} s: {m['text']}" for m in picture[:2]]
    if energy is not None:
        reasons.append(f"peak {energy:.1f} dB")
    if seen:
        reasons.append("viewed label: " + ", ".join(sorted(set(seen))[:3]))
    members = [ident for anchor in group for ident in anchor[3]]
    observations = list(dict.fromkeys(members + [row["id"] for row in labels + speech]))[:12]
    cid = "cand_" + hashlib.sha256(json.dumps([sid, clocks.text(clocks.exact(t)), recipe]).encode("utf-8")).hexdigest()[:12]
    stop = min([row["start"] for row in search._near(lanes["silence"], t, end) if row["start"] > t] + [end])   # the aftermath ends at the next silence
    return {"id": cid, "source": sid, "start": start, "end": end, "anchor": t, "setup": ctx["setup"], "payoff": ctx["payoff"],
            "aftermath": [t, stop] if stop > t else None, "shot": shot["start"] if shot else None, "energy": energy, "reasons": reasons[:6], "observations": observations,
            "flags": list(dict.fromkeys(flags))[:12], "dims": dims}


def _flash(shot):
    return shot["end"] - shot["start"] <= FLASH_SECONDS and bool({"bright", "clipped_high"} & set(shot["value"].get("flags", [])))


def _settle(shots, at, step):
    """Index of the first shot from at, going step, that is not a flash; None at the edge of the source."""
    while 0 <= at < len(shots) and _flash(shots[at]):
        at += step
    return at if 0 <= at < len(shots) else None


def _scene(shots, starts, shot, duration):
    """Bounds for setup and payoff. A flash touching the anchor's shot belongs to the moment, so the scene beyond it bounds the context."""
    if shot is None:
        return None
    at = bisect.bisect_left(starts, shot["start"])
    before = _settle(shots, at - 1, -1) if _flash(shot) or (at > 0 and _flash(shots[at - 1])) else at
    after = _settle(shots, at + 1, 1) if _flash(shot) or (at + 1 < len(shots) and _flash(shots[at + 1])) else at
    return (shots[before]["start"] if before is not None else 0.0), (shots[after]["end"] if after is not None else duration)


def _source_pool(item, rows, recipe, setup_s, payoff_s, music_doc, moments=(), measured=False):
    """Raw candidates of one source, and how many anchors were dropped by the cap."""
    lanes = _lanes(rows)
    shots = lanes["shot"][0]
    details = sorted(v for v in (_f(row["value"].get("detail")) for row in shots) if v is not None)
    median = details[len(details) // 2] if details else None
    anchors = _anchors(lanes) + [(m["t"], m["kind"], m["strength"], [], m["text"]) for m in moments]
    total = len(anchors)
    anchors = sorted(anchors, key=lambda a: (-a[2], a[0]))[:MAX_ANCHORS]
    out = []
    starts = [row["start"] for row in shots]
    for group in _fuse(anchors, starts):
        head = min(group, key=lambda a: (PRIORITY[a[1]], a[0]))
        t = head[0]
        shot = next(iter(search._near(lanes["shot"], t, t + 1e-9)), None)
        bounds = _scene(shots, starts, shot, item["duration"])
        ctx = _context(t, head[1], bounds, lanes, item["duration"], setup_s, payoff_s)
        out.append(_raw(item["id"], item["clock"], t, group, ctx, lanes, shot, median, music_doc, recipe, moments, measured))
    return out, total - len(anchors), total


def _finish(pool, weights):
    """Normalise the raw values over the pool and score each candidate; returns stored candidates."""
    counts = Counter((c["source"], c["shot"]) for c in pool if c["shot"] is not None)
    for c in pool:
        c["dims"]["novelty"] = (1.0 / counts[(c["source"], c["shot"])], "medium", f"{counts[(c['source'], c['shot'])]} candidate(s) in this shot") if c["shot"] is not None \
            else (None, None, "no shot to compare with")
    known = sorted(c["dims"]["intensity"][0] for c in pool if c["dims"]["intensity"][0] is not None)
    for c in pool:
        raw, confidence, _why = c["dims"]["intensity"]
        c["intensity_raw"] = None if raw is None else round(raw, 4)   # the absolute measure: the rank below is relative to this pool only
        if raw is None:
            continue
        less = bisect.bisect_left(known, raw)
        equal = bisect.bisect_right(known, raw) - less
        value = 0.5 if len(known) == 1 else (less + 0.5 * equal) / len(known)
        # the absolute measure (raw) is kept beside the pool rank in the why text: two rankings compare raw values, not ranks
        c["dims"]["intensity"] = (value, confidence, f"percentile {value:.2f} of raw {raw:.2f} among {len(known)} with evidence")
    out = []
    for c in pool:
        dims = {name: {"value": None if c["dims"][name][0] is None else round(c["dims"][name][0], 4), "confidence": c["dims"][name][1],
                       "why": c["dims"][name][2][:120]} for name in DIMENSIONS}
        present = {name: dims[name]["value"] for name in DIMENSIONS if dims[name]["value"] is not None}
        coverage = round(sum(weights[name] for name in present), 4)
        score = round(sum(weights[name] * value for name, value in present.items()) / coverage, 4) if present else None
        out.append({"id": c["id"], "source": c["source"], "start": round(c["start"], 6), "end": round(c["end"], 6), "anchor": round(c["anchor"], 6),
                    "setup": None if c["setup"] is None else [round(v, 6) for v in c["setup"]],
                    "payoff": None if c["payoff"] is None else [round(v, 6) for v in c["payoff"]],
                    "aftermath": None if c["aftermath"] is None else [round(v, 6) for v in c["aftermath"]],
                    "dimensions": dims, "score": score, "coverage": coverage if present else 0.0,
                    "energy_db": None if c["energy"] is None else round(c["energy"], 2), "intensity_raw": c["intensity_raw"],
                    "reasons": c["reasons"], "observations": c["observations"],
                    "flags": c["flags"]})
    return out


def _decision_state(decisions):
    """The effective state of each candidate after its decisions, in order: rejected, pinned, and the last range given."""
    state = {}
    for item in decisions:
        entry = state.setdefault(item["candidate"], {"rejected": False, "pinned": False, "start": None, "end": None})
        if item["decision"] == "reject":
            entry.update(rejected=True, pinned=False)
        elif item["decision"] == "pin":
            entry.update(rejected=False, pinned=True)
        if item["decision"] in ("pin", "trim"):
            entry["start"] = item.get("start", entry["start"])
            entry["end"] = item.get("end", entry["end"])
    return state


def _carry(decisions, cands):
    """A decision whose candidate id is not in this ranking follows its moment by content (same source, same anchor), so pins and
    rejects survive a change of recipe. The original id stays in carried_from. Decisions without an anchor (older) are not moved."""
    ids = {c["id"] for c in cands}
    out = []
    for item in decisions:
        if item["candidate"] in ids or "anchor" not in item:
            out.append(item)
            continue
        match = [c["id"] for c in cands if c["source"] == item["source"] and abs(c["anchor"] - item["anchor"]) < 1e-6]
        out.append({**item, "candidate": match[0], "carried_from": item.get("carried_from", item["candidate"])} if len(match) == 1 else item)
    return out


def _groups(groups):
    """Group membership: candidate -> group id, group id -> state."""
    member, state = {}, {}
    for group in groups:
        state[group["id"]] = group["state"]
        for cid in group["members"]:
            member.setdefault(cid, group["id"])
    return member, state


def _members(record):
    """The candidate ids a group names, or the two ids of a relation."""
    return record["members"] if "members" in record else [record["a"], record["b"]]


def _latest(call):
    doc_id, doc = call.latest("selection")
    if doc is None:
        raise ToolError("No selection in this workspace yet: run highlights rank first.")
    return doc_id, doc


def _selection(call, request):
    if "selection" in request:
        doc, _info = call.document(request["selection"], "selection")
        return request["selection"], doc
    return _latest(call)


def _write(call, prev_id, prev, **changes):
    """Store a new selection version that supersedes prev_id, keeping every other field of prev."""
    fields = {name: prev[name] for name in FIELDS if name in prev}
    fields.update(changes)
    return call.put("selection", fields, supersedes=prev_id)


def _observations(call):
    with index.open_index(call.ws) as idx:
        idx.conn.execute("BEGIN")            # one snapshot: no writer commits between these reads
        try:
            generation, items, found = idx.generation, idx.sources("current"), idx.observations(kinds=list(KINDS))
        finally:
            idx.conn.execute("COMMIT")
    return generation, items, found


def _recipe(call, request):
    brief = request.get("brief")
    genre = call.document(brief, "brief")[0].get("genre") if brief else None
    recipe = request.get("recipe") or GENRE_RECIPE.get(genre)
    if recipe is None:
        raise ToolError("rank needs a recipe: pass recipe (gaming@1, cinematic@1, vertical@1 or vlog@1), or a brief with a genre.")
    return recipe, brief


def _order(c):
    """Thin evidence ranks after sufficient evidence: the score is normalised over known dimensions, so one known value must not win."""
    return (c["coverage"] < MIN_COVERAGE, c["score"] is None, -(c["score"] or 0.0), c["source"], c["start"], c["id"])


def _row(c, member, pinned=None, start=None, end=None):
    start = c["start"] if start is None else start
    end = c["end"] if end is None else end
    row = {"id": c["id"], "source": c["source"], "start": start, "end": end, "length": round(end - start, 3), "anchor": c["anchor"],
           "score": c["score"], "coverage": c["coverage"], "flags": c["flags"][:4], "group": member.get(c["id"])}
    if pinned is not None:
        row["pinned"] = pinned
    return row


NONE_KEPT = (("not_probed", "source(s) not probed"), ("picture_not_measured", "source(s) without a measured picture"), ("anchors", "anchor(s) found"),
             ("anchors_dropped", "anchor(s) dropped"), ("candidates", "candidate(s) built"), ("rejected", "rejected by a decision"),
             ("forbidden", "inside a forbidden range"), ("outside_length", "longer than the recipe keeps"), ("below_cut", "below the cut"))


def _none_kept(pool):
    """The counts that emptied the shortlist, named from the ranking's own tally (never a fixed cause)."""
    parts = [f"{pool[key]} {label}" for key, label in NONE_KEPT if pool.get(key)]
    return "No candidate kept: " + ("; ".join(parts) if parts else "the ranking found no anchor in these sources") + ". See coverage in cutbridge_index."


def _rank(call, request):
    if call.cursor:   # a continuation reads the latest selection; it never ranks again
        prev_id, prev = _latest(call)
        member, _state = _groups(prev["groups"])
        page = call.page("candidates", [_row(c, member) | {"dimensions": {k: v["value"] for k, v in c["dimensions"].items()}} for c in
                                        sorted(prev["candidates"], key=lambda c: c.get("rank", 0)) if not c.get("held")], prev_id)
        return {**page, "selection": prev_id, "next": "Pages of the latest selection. Shortlist, inspect or decide on these ids."}
    recipe, brief = _recipe(call, request)
    setup_s, payoff_s = float(request.get("setup_seconds", SETUP)), float(request.get("payoff_seconds", PAYOFF))
    generation, items, found = _observations(call)
    current = {item["id"]: item for item in items}
    wanted = list(dict.fromkeys(request.get("sources", [])))
    missing = [sid for sid in wanted if sid not in current]
    if missing:
        raise ToolError(f"Not current in this index: {', '.join(missing)}. Scan their folder again (cutbridge_index scan); nothing was ranked.")
    scope = [current[sid] for sid in wanted] if wanted else items
    if len(scope) > MAX_SOURCES:
        raise ToolError(f"Rank at most {MAX_SOURCES} sources at once: pass sources.")
    music_doc = music.load_map(call, request["music_map"]) if "music_map" in request else None
    by_source = {}
    for row in found:
        by_source.setdefault(row["source"], []).append(row)
    counts, pool, anchors, picture_reasons = Counter(), [], 0, []
    for item in sorted(scope, key=lambda entry: entry["id"]):
        if item["duration"] is None:
            counts["not_probed"] += 1
            continue
        with index.open_index(call.ws) as idx:
            signal = idx.picture_signal(item["id"], PICTURE_STEP)
            damaged = signal is None and bool(idx.observations(source=item["id"], kinds=["unreadable"]))
        if damaged:   # the index read this picture and could not decode part of it: decoding it again would claim moments from that part
            moments, why = None, "picture unreadable in the index: no moment is claimed from it"
        else:
            moments, why = _picture_moments(item, call.cache, signal)
        if moments is None:
            counts["picture_not_measured"] += 1
            picture_reasons.append(why)
        raw, lost, total = _source_pool(item, by_source.get(item["id"], []), recipe, setup_s, payoff_s, music_doc, moments or (), moments is not None)
        pool.extend(raw)
        counts["anchors_dropped"] += lost
        anchors += total
    cands = _finish(pool, RECIPES[recipe])
    pool_ids = {c["id"] for c in cands}
    prev_id, prev = call.latest("selection")
    prev_rows = {c["id"]: c for c in prev["candidates"]} if prev else {}
    where = {cid: (row["source"], row["anchor"]) for cid, row in prev_rows.items()}
    for record in (prev["groups"] + prev["relations"]) if prev else []:
        for cid, place in zip(_members(record), record.get("places", [])):
            where.setdefault(cid, (place["source"], place["anchor"]))
    by_place = {(c["source"], c["anchor"]): c["id"] for c in cands}
    scope_ids = {item["id"] for item in scope}

    def carry(cid):
        """The id an earlier candidate has now: itself, the same moment under this recipe, or itself when its source is not ranked here."""
        if cid in pool_ids:
            return cid
        if cid not in where:
            return None
        source, anchor = where[cid]
        if source not in scope_ids and cid in prev_rows:
            return cid
        return by_place.get((source, anchor))

    groups, dropped = [], 0   # a group or relation that cannot be carried is dropped and counted, never kept with a stale id
    for record in (prev["groups"] if prev else []):
        new = [carry(cid) for cid in record["members"]]
        if None in new or len(set(new)) < len(new):
            dropped += 1
        else:
            groups.append({**record, "members": new})
    relations = []
    for record in (prev["relations"] if prev else []):
        new = [carry(record["a"]), carry(record["b"])]
        if None in new or new[0] == new[1]:
            dropped += 1
        else:
            relations.append({**record, "a": new[0], "b": new[1]})
    decisions = _carry(list(prev["decisions"]) if prev else [], cands)
    state = _decision_state(decisions)
    forbidden = request.get("forbidden", [])
    longest = RECIPE_MAX_SECONDS[recipe]
    alive, excluded = [], []
    for c in cands:
        entry = state.get(c["id"], {})
        span = c["end"] - c["start"]
        if entry.get("rejected"):
            key, why = "rejected", "rejected by a decision"
        elif any(f["source"] == c["source"] and f["start"] < c["end"] and c["start"] < f["end"] for f in forbidden):
            key, why = "forbidden", "inside a forbidden range"
        elif span > longest and not entry.get("pinned"):
            key, why = "outside_length", f"{span:.1f} s long: the {recipe} recipe keeps at most {longest:g} s (a pin overrides)"
        else:
            alive.append(c)
            continue
        counts[key] += 1
        excluded.append({"id": c["id"], "source": c["source"], "anchor": c["anchor"], "reason": why})
    order = sorted(alive, key=_order)
    pinned_ids = {cid for cid, entry in state.items() if entry["pinned"]}
    keep = {c["id"] for c in order[:MAX_KEPT]} | {c["id"] for c in order if c["id"] in pinned_ids}
    kept = [c for c in order if c["id"] in keep]
    counts["below_cut"] = len(order) - len(kept)
    for rank, c in enumerate(kept, 1):
        c["rank"] = rank
    held_ids = {cid for cid in {m for record in groups + relations for m in _members(record)} | pinned_ids
                if cid not in pool_ids and cid in prev_rows and prev_rows[cid]["source"] not in scope_ids}
    held = [{**prev_rows[cid], "held": True} for cid in sorted(held_ids)][:MAX_HELD]   # earlier rows kept for a source outside this ranking
    stale = [{"candidate": cid, "why": "not produced by this ranking: its source changed or the anchor moved; reconfirm before relying on it"}
             for cid in dict.fromkeys(d["candidate"] for d in decisions
                                      if d["candidate"] not in pool_ids and d["candidate"] not in held_ids and d["source"] in scope_ids)][:50]
    pool_counts = {"anchors": anchors, "candidates": len(pool), "kept": len(kept), "unscored": sum(c["score"] is None for c in kept),
                   "not_probed": counts["not_probed"], "anchors_dropped": counts["anchors_dropped"], "rejected": counts["rejected"],
                   "forbidden": counts["forbidden"], "outside_length": counts["outside_length"], "below_cut": counts["below_cut"],
                   "picture_not_measured": counts["picture_not_measured"], "groups_not_carried": dropped}
    fields = {"generation": generation, "recipe": recipe, "weights": dict(RECIPES[recipe]), "sources": sorted(item["id"] for item in scope),
              "candidates": kept + held, "decisions": decisions, "groups": groups, "relations": relations, "pool": pool_counts,
              "normalisation": NORMALISATION, "constraints": {"max_length_seconds": longest}}
    if brief:
        fields["brief"] = brief
    result = call.put("selection", fields, supersedes=prev_id)
    member, _state = _groups(groups)
    page = call.page("candidates", [_row(c, member) | {"dimensions": {k: v["value"] for k, v in c["dimensions"].items()}} for c in kept], result["id"])
    return {**page, "selection": result["id"], "recipe": recipe, "weights": RECIPES[recipe], "generation": generation, "pool": pool_counts,
            "stale_decisions": stale, "excluded": excluded[:MAX_EXCLUDED], "constraints": fields["constraints"], "not_measured": [NOT_MEASURED],
            "normalisation": NORMALISATION, "picture_reasons": sorted(set(picture_reasons))[:3],
            "next": "Shortlist with count or seconds; inspect one id; decide to pin, reject or trim. Verify candidates before a required action." if kept else
            _none_kept(pool_counts)}


def _shortlist(call, request):
    sel_id, doc = _selection(call, request)
    if ("count" in request) == ("seconds" in request):
        raise ToolError("shortlist needs count or seconds: one of them, not both and not neither.")
    if "brief" in request and request["brief"] != doc.get("brief"):
        raise ToolError("This selection was ranked for another brief (or none): rank it again for that brief.")
    cands = {c["id"]: c for c in doc["candidates"]}
    state = _decision_state(doc["decisions"])
    member, _state = _groups(doc["groups"])
    with index.open_index(call.ws) as idx:
        current = {item["id"] for item in idx.sources("current")}
    misses, pins = [], []
    for cid, entry in state.items():
        if not entry["pinned"]:
            continue
        if cid not in cands:
            misses.append({"candidate": cid, "kind": "not_in_selection",
                           "why": "not produced by the latest ranking (source changed or moved): reconfirm with decide on a current candidate"})
            continue
        c = cands[cid]
        if c["source"] not in current:
            misses.append({"candidate": cid, "kind": "source_not_current", "why": "its source changed or is missing: rank again and decide before relying on it"})
            continue
        pins.append((c, entry["start"] if entry["start"] is not None else c["start"], entry["end"] if entry["end"] is not None else c["end"]))
    pins.sort(key=lambda item: (item[0]["source"], item[1]))
    count, seconds = request.get("count"), request.get("seconds")
    used = round(sum(e - s for _c, s, e in pins), 3)
    conflict = None
    if count is not None and len(pins) > count:
        conflict = {"budget": f"{count} picks", "pinned": len(pins), "excess": len(pins) - count}
    if seconds is not None and used > seconds + 1e-9:
        conflict = {"budget": f"{seconds} s", "pinned_seconds": used, "excess_seconds": round(used - seconds, 3)}
    if conflict:
        conflict["pins"] = [c["id"] for c, _s, _e in pins]
        conflict["options"] = ["unpin one moment (decide reject or note)", "trim a pinned moment to its anchor (decide trim, keeping the anchor)",
                               "raise the budget"]
        misses.append({"kind": "over_budget", "why": "the pinned moments exceed the budget: all are kept, none is dropped silently", "shortfall": conflict})
    picked = {c["id"]: (c, s, e) for c, s, e in pins}
    links = _links(doc["groups"])
    taken = set(picked)
    eligible = []
    for c in doc["candidates"]:
        entry = state.get(c["id"], {})
        if entry.get("rejected") or c["id"] in picked or c["score"] is None or c["coverage"] < MIN_COVERAGE or c["source"] not in current or c.get("held"):
            continue
        start = entry["start"] if entry.get("start") is not None else c["start"]
        end = entry["end"] if entry.get("end") is not None else c["end"]
        if end > start and start <= c["anchor"] < end:
            eligible.append((c, start, end))
    chosen = [(c, s, e) for c, s, e in pins]
    while count is None or len(chosen) < count:
        best = None
        for c, s, e in eligible:
            if c["id"] in picked or any(x["id"] == c["id"] for x, _, _ in chosen):
                continue
            if any(other in taken for other in links.get(c["id"], {})):
                continue
            if seconds is not None and used + (e - s) > seconds + 1e-9:
                continue
            similar = max((_similar(c, s, e, x, xs, xe) for x, xs, xe in chosen), default=0.0)
            value = MMR_LAMBDA * c["score"] - (1 - MMR_LAMBDA) * similar
            key = (-value, c["id"])
            if best is None or key < best[0]:
                best = (key, c, s, e)
        if best is None:
            break
        _key, c, s, e = best
        chosen.append((c, s, e))
        taken.add(c["id"])
        used = round(used + (e - s), 3)
    pinned_ids = {c["id"] for c, _s, _e in pins}
    rows = [_row(c, member, pinned=c["id"] in pinned_ids, start=s, end=e) for c, s, e in sorted(chosen, key=lambda item: (item[0]["id"] not in pinned_ids, item[0]["source"], item[1]))]
    picked_ids = {c["id"] for c, _s, _e in chosen}
    alternates = []
    for c in sorted((c for c in doc["candidates"] if c["id"] not in picked_ids and c["score"] is not None and not c.get("held")),
                    key=lambda c: (-c["score"], c["id"]))[:10]:
        if state.get(c["id"], {}).get("rejected"):
            why = "rejected by a decision"
        elif any(other in taken for other in links.get(c["id"], {})):
            other = next(o for o in links[c["id"]] if o in taken)
            why = f"{links[c['id']][other]} of {other}"
        elif c["coverage"] < MIN_COVERAGE:
            why = f"evidence coverage {c['coverage']:.2f} below {MIN_COVERAGE}"
        else:
            why = "ranked below the picks or out of budget"
        alternates.append({**_row(c, member), "why": why})
    budget = {"mode": "count" if count is not None else "seconds", "requested": count if count is not None else seconds, "picks": len(chosen),
              "seconds": used}
    budget["unfilled"] = max(0, count - len(chosen)) if count is not None else round(max(0.0, seconds - used), 3)
    return {"selection": sel_id, "recipe": doc["recipe"], "misses": misses, "conflict": conflict,
            "mandatory": [row for row in rows if row.get("pinned")], "picks": [row for row in rows if not row.get("pinned")],
            "alternates": alternates, "budget": budget,
            "next": "Pinned moments are kept whatever the budget. Unfilled budget means no eligible candidate: rank with more sources or other settings."}


def _links(groups):
    """candidate -> {other candidate: state} for groups that stop a second pick (duplicate, replay, alternate, slowed). Uncertain ones do not."""
    links = {}
    for group in groups:
        if group["state"] in ("duplicate", "replay", "alternate", "slowed"):
            for a in group["members"]:
                for b in group["members"]:
                    if a != b:
                        links.setdefault(a, {})[b] = group["state"]
    return links


def _similar(c, s, e, other, os_, oe):
    """Two candidates of one source are at least half similar (a source penalty), fully when their ranges overlap; another source shares nothing."""
    if c["source"] != other["source"]:
        return 0.0
    overlap = max(0.0, min(e, oe) - max(s, os_))
    shorter = min(e - s, oe - os_)
    return 0.5 + 0.5 * (overlap / shorter if shorter > 0 else 0.0)


def _inspect(call, request):
    sel_id, doc = _latest(call)
    cand = next((c for c in doc["candidates"] if c["id"] == request["candidate"]), None)
    if cand is None:
        raise ToolError(f"{request['candidate']} is not in the latest selection ({sel_id}): rank again, then inspect an id it returned.")
    decisions = [d for d in doc["decisions"] if d["candidate"] == cand["id"]]
    member, _state = _groups(doc["groups"])
    with index.open_index(call.ws) as idx:
        item = idx.source(cand["source"])
        rows = idx.observations(source=cand["source"], start=cand["start"], end=cand["end"]) if item else []
    wanted = set(cand["observations"])
    observations = [search._summary(row) for row in rows if row["id"] in wanted][:20]
    not_verified = [f"{name}: {value['why']}" for name, value in cand["dimensions"].items() if value["value"] is None]
    status = item["status"] if item else "missing"
    if status != "current":
        not_verified.append(f"source is {status}: nothing about it is verified now")
    not_verified += [f"flag {flag}" for flag in cand["flags"] if flag in ("unverified_label", "no_audio", "picture_unmeasured", "phrase_end_unknown")]
    return {"candidate": cand, "source_status": status, "decisions": decisions, "group": member.get(cand["id"]),
            "observations": observations, "observations_total": len(wanted), "not_verified": not_verified,
            "next": "decide pins, rejects and trims by id; duplicates compares candidates by content."}


def _decide(call, request):
    sel_id, doc = _latest(call)
    cand = next((c for c in doc["candidates"] if c["id"] == request["candidate"]), None)
    if cand is None:
        raise ToolError(f"{request['candidate']} is not in the latest selection ({sel_id}): rank again, then decide on a returned id.")
    kind, start, end = request["decision"], request.get("start"), request.get("end")
    if kind == "trim" and (start is None or end is None):
        raise ToolError("trim needs start and end, in file seconds inside the candidate.")
    if kind in ("reject", "note") and (start is not None or end is not None):
        raise ToolError("start and end apply to pin and trim only.")
    if start is not None or end is not None:
        s = cand["start"] if start is None else start
        e = cand["end"] if end is None else end
        if not (cand["start"] - 1e-6 <= s < e <= cand["end"] + 1e-6):
            raise ToolError(f"start and end must lie inside the candidate ({cand['start']} to {cand['end']} s) and end after start.")
        if not s <= cand["anchor"] < e:
            raise ToolError("The range must keep the anchor: a trim that drops it would change the moment. Nothing was stored.")
    with index.open_index(call.ws) as idx:
        item = idx.source(cand["source"])
    status = item["status"] if item else "missing"
    if status != "current":
        raise ToolError(f"{cand['source']} is {status}: rank again; a decision needs the current source. Nothing was stored.")
    if len(doc["decisions"]) >= MAX_DECISIONS:
        raise ToolError(f"The decision history is full ({MAX_DECISIONS}): rank again to start a new selection.")
    decision = {"candidate": cand["id"], "decision": kind, "reason": request["reason"], "by": request["by"], "source": cand["source"], "anchor": cand["anchor"]}
    if start is not None:
        decision["start"] = start
    if end is not None:
        decision["end"] = end
    result = _write(call, sel_id, doc, decisions=[*doc["decisions"], decision])
    kept = None if cand["payoff"] is None or end is None else end >= cand["payoff"][1] - 1e-6
    return {"selection": result["id"], "supersedes": sel_id, "decision": decision, "decisions": len(doc["decisions"]) + 1,
            **({"payoff_kept": kept} if kept is not None else {}),
            "next": "Shortlist again to use this decision. The previous selection stays readable."}


def _frames(path, start, length):
    """Sampled 9x8 grey frames at 2 a second, one FFmpeg call, each reduced to a 64-bit difference hash."""
    try:
        data = media._run([media._tool("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error", "-ss", f"{start:.6f}", "-t", f"{length:.6f}",
                           "-i", str(path), "-map", "0:v:0", "-an", "-vf", "fps=2,scale=9:8,format=gray", "-f", "rawvideo", "-pix_fmt", "gray", "-"], 300).stdout
    except ToolError as error:
        return None, f"picture not compared: {error}"
    hashes = []
    for offset in range(0, len(data) - 71, 72):
        block, bits = data[offset:offset + 72], 0
        for row in range(8):
            for col in range(8):
                bits = (bits << 1) | (block[row * 9 + col] > block[row * 9 + col + 1])
        hashes.append(bits)
    return hashes, None


def _envelope(path, start, length):
    """RMS of 0.1 s blocks of the first audio stream (one decode)."""
    try:
        samples = media.band_channels(path, start, start + length, 0)["full"]
    except ToolError as error:
        return None, f"sound not compared: {error}"
    block = int(media.TRANSIENT_RATE * ENVELOPE_SECONDS)
    return [math.sqrt(sum(v * v for v in samples[i:i + block]) / block) for i in range(0, len(samples) - block + 1, block)], None


def _pearson(a, b):
    """Correlation of two envelopes; None when one is too flat to match (a steady tone's envelope is noise)."""
    n = min(len(a), len(b))
    if n < 3:
        return None
    ma, mb = sum(a[:n]) / n, sum(b[:n]) / n
    if ma <= 0 or mb <= 0 or math.sqrt(sum((x - ma) ** 2 for x in a[:n]) / n) / ma < FLAT_ENVELOPE or math.sqrt(sum((y - mb) ** 2 for y in b[:n]) / n) / mb < FLAT_ENVELOPE:
        return None
    da, db = [x - ma for x in a[:n]], [y - mb for y in b[:n]]
    sa, sb = math.sqrt(sum(x * x for x in da)), math.sqrt(sum(y * y for y in db))
    return sum(x * y for x, y in zip(da, db)) / (sa * sb)


def _signature(path, cand):
    length = min(cand["end"] - cand["start"], SAMPLE_SECONDS)
    if length <= 0.05:
        return {"frames": None, "envelope": None, "notes": ["too short to compare"]}
    frames, note = _frames(path, cand["start"], length)
    envelope, other = _envelope(path, cand["start"], length)
    return {"frames": frames, "envelope": envelope, "notes": [text for text in (note, other) if text]}


def _pair(a, b, sa, sb):
    visual = None
    if sa["frames"] and sb["frames"]:
        n = min(len(sa["frames"]), len(sb["frames"]))
        visual = sum(1 for x, y in zip(sa["frames"][:n], sb["frames"][:n]) if bin(x ^ y).count("1") <= VISUAL_BITS) / n
    audio = _pearson(sa["envelope"], sb["envelope"]) if sa["envelope"] and sb["envelope"] else None
    exact = a["source"] == b["source"] and a["start"] == b["start"] and a["end"] == b["end"]
    if visual is None and audio is None:
        state = "unverified"
    elif visual is not None and visual >= 0.9 and audio is not None and audio >= 0.9:
        state = "duplicate"
    elif (visual is not None and visual >= 0.5) or (audio is not None and audio >= 0.5):
        state = "uncertain"
    else:
        state = "distinct"
    return {"a": a["id"], "b": b["id"], "state": state, "visual": None if visual is None else round(visual, 3),
            "audio": None if audio is None else round(audio, 3), "exact": exact}


def _duplicates(call, request):
    sel_id, doc = _latest(call)
    cands = {c["id"]: c for c in doc["candidates"]}
    ids = list(dict.fromkeys(request["candidates"]))
    unknown = [cid for cid in ids if cid not in cands]
    if len(ids) < 2 or unknown:
        raise ToolError(f"duplicates needs 2 to 8 distinct candidates of the latest selection; not there: {', '.join(unknown) or 'none'}.")
    for relation in request.get("relations", []):
        if relation["a"] == relation["b"] or relation["a"] not in cands or relation["b"] not in cands:
            raise ToolError("a relation needs two different candidates of the latest selection.")
    with index.open_index(call.ws) as idx:
        sources = {cid: idx.source(cands[cid]["source"]) for cid in ids}
    for cid in ids:
        if sources[cid] is None or sources[cid]["status"] != "current":
            raise ToolError(f"{cands[cid]['source']} is not current: rank again before comparing its candidates. Nothing was stored.")
    signatures = {cid: _signature(sources[cid]["path"], cands[cid]) for cid in ids}
    pairs = [_pair(cands[a], cands[b], signatures[a], signatures[b]) for a, b in itertools.combinations(ids, 2)]
    # One group per pair that passed a check: similarity is not transitive (a~b and b~c do not make a~c), so no component is claimed.
    groups = [{"members": [p["a"], p["b"]], "state": p["state"], "exact": p["exact"], "visual": p["visual"], "audio": p["audio"]}
              for p in pairs if p["state"] in ("duplicate", "uncertain")]
    for relation in request.get("relations", []):
        groups.append({"members": [relation["a"], relation["b"]], "state": relation["kind"], "exact": False, "visual": None, "audio": None})
    def place(cid):   # source and anchor name a moment across rankings, whatever its id under another recipe
        return {"source": cands[cid]["source"], "anchor": cands[cid]["anchor"]}

    for group in groups:
        group["id"] = "grp_" + hashlib.sha256(json.dumps([sorted(group["members"]), group["state"]]).encode("utf-8")).hexdigest()[:12]
        group["places"] = [place(cid) for cid in group["members"]]
    kept = [g for g in doc["groups"] if not set(g["members"]) <= set(ids)]   # a pair checked again is replaced; every other group stays
    fresh = [{**r, "places": [place(r["a"]), place(r["b"])]} for r in request.get("relations", [])]
    relations = doc["relations"] + [r for r in fresh if r not in doc["relations"]]
    result = _write(call, sel_id, doc, groups=kept + groups, relations=relations)
    notes = sorted({note for sig in signatures.values() for note in sig["notes"]})
    return {"selection": result["id"], "supersedes": sel_id, "groups": groups, "pairs": pairs, "not_verified": notes,
            "ffmpeg_calls": 2 * len(ids),
            "next": "Duplicate groups keep one picks slot; replay, alternate and slowed members stay as alternates, never dropped."}


def _metrics(preds, labels, k):
    """Precision at k over the returned denominator, mandatory recall, duplicates, truncation and diversity for one ranked list."""
    matched, used = {}, set()
    for pred in preds:
        options = []
        for i, label in enumerate(labels):
            if i in used or pred["source"] != label["source"]:
                continue
            if "anchor" in label:
                if abs(pred["anchor"] - label["anchor"]) <= ANCHOR_TOLERANCE:
                    options.append((abs(pred["anchor"] - label["anchor"]), i))
            else:
                share = max(0.0, min(pred["end"], label["end"]) - max(pred["start"], label["start"])) / (label["end"] - label["start"])
                if share >= 0.5:
                    options.append((-share, i))
        if options:
            i = min(options)[1]
            used.add(i)
            matched[pred["id"]] = i
    top = preds[:k]
    seen_groups, seen_label_groups, duplicates = set(), set(), 0
    for pred in top:
        group, i = pred.get("group"), matched.get(pred["id"])
        label_group = labels[i].get("group") if i is not None else None
        if (group and group in seen_groups) or (label_group and label_group in seen_label_groups):
            duplicates += 1
        if group:
            seen_groups.add(group)
        if label_group:
            seen_label_groups.add(label_group)
    hits = [pred for pred in top if pred["id"] in matched]
    mandatory = [i for i, label in enumerate(labels) if label.get("mandatory")]
    shown = {matched[pred["id"]] for pred in hits}      # recall counts what the k returned moments show, not the whole ranking
    recalled = sum(1 for i in mandatory if i in shown)
    truncation = {"setup_cut": 0, "payoff_cut": 0}
    for pred in hits:
        label = labels[matched[pred["id"]]]
        if pred["start"] > label["start"] + BOUNDARY:
            truncation["setup_cut"] += 1
        if pred["end"] < label["end"] - BOUNDARY:
            truncation["payoff_cut"] += 1
    return {"returned": len(top), "precision_at_k": round(len(hits) / len(top), 3) if top else None, "hits": len(hits),
            "mandatory_recall": round(recalled / len(mandatory), 3) if mandatory else None, "mandatory": len(mandatory),
            "mandatory_recalled": recalled, "duplicate_rate": round(duplicates / len(top), 3) if top else None, "duplicates": duplicates,
            "setup_cut": truncation["setup_cut"], "payoff_cut": truncation["payoff_cut"],
            "diversity": round(len({pred["source"] for pred in top}) / len(top), 3) if top else None}


def _evaluate(call, request):
    if request.get("report") and (request["split"] != "held_out" or request["origin"] != "human"):
        raise ToolError("A reported score needs human-labelled held_out labels. These are calibration or unreviewed labels: a score on them "
                        "tunes the ranking or is synthetic evidence, so nothing was computed. Evaluate a held-out human set, or drop report.")
    sel_id, doc = _latest(call)
    member, _state = _groups(doc["groups"])
    rejected = {cid for cid, entry in _decision_state(doc["decisions"]).items() if entry["rejected"]}
    cands = [c for c in doc["candidates"] if c["id"] not in rejected and not c.get("held")]   # a held row keeps another recipe's score
    labels = request["labels"]
    for label in labels:
        if label["end"] <= label["start"]:
            raise ToolError("every label needs end after start.")
    k = request.get("k", 10)
    ranked = sorted((c for c in cands if c["score"] is not None), key=_order)
    chronological = sorted(cands, key=lambda c: (c["source"], c["start"], c["id"]))
    energy = sorted((c for c in cands if c["energy_db"] is not None), key=lambda c: (-c["energy_db"], c["id"]))
    preds = {"recipe": [dict(c, group=member.get(c["id"])) for c in ranked], "chronological": [dict(c, group=member.get(c["id"])) for c in chronological],
             "energy": [dict(c, group=member.get(c["id"])) for c in energy]}
    systems = {name: _metrics(items, labels, k) for name, items in preds.items()}
    by_genre = {}   # the same lists judged against each genre's own labels: the denominators are the genre's labels and mandatory ones
    for genre in GENRE_RECIPE:
        subset = [label for label in labels if label.get("genre") == genre]
        if subset:
            by_genre[genre] = {"labels": len(subset), "mandatory": sum(1 for label in subset if label.get("mandatory")),
                               "systems": {name: _metrics(items, subset, k) for name, items in preds.items()}}
    insufficient = [genre for genre in GENRE_RECIPE if by_genre.get(genre, {"labels": 0})["labels"] < MIN_GENRE_LABELS]
    split, origin = request["split"], request["origin"]
    if origin == "human" and split == "held_out":
        claim = f"human-labelled held-out set, n={len(labels)}: these numbers describe only this set"
    elif origin != "human":
        claim = "none: labels are not human-reviewed, so no editorial quality is claimed"
    else:
        claim = f"calibration set, n={len(labels)}: constants may have been tuned on it; not held-out evidence"
    return {"split": split, "origin": origin, "k": k, "labels": len(labels), "candidates": len(cands), "systems": systems, "claim": claim,
            "by_genre": by_genre, "genres_insufficient": insufficient, "labels_without_genre": sum(1 for label in labels if "genre" not in label),
            "not_verified": ["human preference by genre", "reviewer disagreement and ties", "labels made before ranking (check the label dates)"],
            "next": "Each prediction matches at most one label. Compare recipe with both baselines before tuning."}


def _rating_sheet(call, request):
    """Picks of three systems (recipe, chronological, energy only) as blind ids for a person to rate. The sheet shows the window and source
    only; the key (blind id to candidate and system) is stored as a rating document, and the blind ids are hashed with a fresh salt."""
    sel_id, doc = _latest(call)
    count = request.get("count", 10)
    rejected = {cid for cid, entry in _decision_state(doc["decisions"]).items() if entry["rejected"]}
    cands = [c for c in doc["candidates"] if c["id"] not in rejected and not c.get("held")]
    systems = {"recipe": sorted((c for c in cands if "rank" in c), key=lambda c: c["rank"]),
               "chronological": sorted(cands, key=lambda c: (c["source"], c["start"], c["id"])),
               "energy": sorted((c for c in cands if c["energy_db"] is not None), key=lambda c: (-c["energy_db"], c["id"]))}
    named = {}
    for name, rows in systems.items():
        for row in rows[:count]:
            named.setdefault(row["id"], {"candidate": row, "systems": []})["systems"].append(name)
    if not named:
        raise ToolError("No picks to rate: rank the sources first, then make the sheet.")
    salt = secrets.token_hex(8)
    key, sheet = [], []
    for cid, entry in named.items():
        blind, c = "rate_" + hashlib.sha256((salt + cid).encode("utf-8")).hexdigest()[:10], entry["candidate"]
        key.append({"blind": blind, "candidate": cid, "systems": entry["systems"], **({"rank": c["rank"]} if "rank" in c else {})})
        sheet.append({"blind": blind, "source": c["source"], "start": c["start"], "end": c["end"], "anchor": c["anchor"]})
    sheet.sort(key=lambda row: row["blind"])
    stored = call.put("rating", {"selection": sel_id, "salt": salt, "key": sorted(key, key=lambda row: row["blind"])})
    return {"selection": sel_id, "rating": stored["id"], "sheet": sheet, "shown": len(sheet),
            "next": "A person rates each blind id from its window and records a score per id; nothing here is rated. The key stays in the rating document."}


ACTIONS = {
    "rank": Action(_rank, RANK, "Score candidate moments of the indexed sources for a recipe and store the ranking as a new selection version.",
                   access="store", pages="candidates", example={"recipe": "gaming@1", "setup_seconds": 4, "payoff_seconds": 3},
                   conditions=("A brief with a genre or an explicit recipe. Scores compare candidates only within one recipe.",
                               "Pins and rejects of the latest selection are binding; rejects stay out and pins are kept whatever the score.",
                               "A missing measure is null with its reason, never a zero; coverage is reported apart.",
                               "Continue with cursor: the latest selection is paged, nothing is ranked again.")),
    "shortlist": Action(_shortlist, SHORTLIST, "Choose a duration-aware, varied set of picks: pinned moments first, misses before picks, alternates kept.",
                        access="read", example={"count": 10},
                        conditions=("count or seconds, not both.", "Pinned moments are never dropped: an overfilled budget is named as a conflict.",
                                    "Duplicate groups keep one pick; replays and alternates are listed as alternates.")),
    "inspect": Action(_inspect, INSPECT, "Show one candidate with its dimensions, reasons, flags, decisions, duplicate group and the observations behind it.",
                      access="read", example={"candidate": "cand_0123456789ab"},
                      conditions=("The id comes from the latest selection.", "Unverified dimensions are listed in not_verified.")),
    "decide": Action(_decide, DECIDE, "Pin, reject, trim or note one candidate: stores a new selection version and keeps the old one.",
                     access="store", example={"candidate": "cand_0123456789ab", "decision": "pin", "reason": "The reveal lands on the beat", "by": "user"},
                     conditions=("A trim keeps the anchor and lies inside the candidate.", "A source that changed needs a new rank before any decision.")),
    "duplicates": Action(_duplicates, DUPLICATES, "Compare candidates by sampled frames and audio envelope; group duplicates, keep replays and uncertain matches.",
                         access="store", example={"candidates": ["cand_0123456789ab", "cand_ba9876543210"]},
                         conditions=("Two to eight candidates of the latest selection.", "Replay and alternate relations are stated, never inferred.",
                                     "Each candidate costs two FFmpeg reads of at most 30 s.")),
    "evaluate": Action(_evaluate, EVALUATE, "Score the ranking against labels: precision at k, mandatory recall, duplicates, truncation and baselines.",
                       access="read", example={"labels": [{"source": "src_0123456789ab", "start": 10.0, "end": 14.0, "anchor": 12.0, "mandatory": True}],
                                              "split": "held_out", "origin": "human"},
                       conditions=("Labels are made before ranking; split and origin are declared.", "Synthetic or unreviewed labels claim no editorial quality.")),
    "rating_sheet": Action(_rating_sheet, RATING_SHEET, "Blinded sheet of the picks of three systems for a person to rate; the key is stored apart.",
                           access="store", example={"count": 10}),
}
