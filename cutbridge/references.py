"""Reference analysis (lot L): what a reference file measures, the traits a person or an agent carries over, and a draft kit.

A reference is a file's identity (path, size, time, sha256) and the permission it was given. Its measures are stored as an analysis of
one set of bytes over one set of ranges, so two paths to the same bytes share it. Nothing here copies media, writes a preference or
grades similarity.
"""

import math
from bisect import bisect_right
from collections import Counter, defaultdict
from fractions import Fraction
from pathlib import Path

from . import analysis, clocks, direction, media, music, profiles
from .editorial import Action, BACKGROUND, IN_FILE
from .records.common import BOOL, ID, strings
from .records.reference import RANGE, TRAIT, TRAITS
from .schemas import TEXT, ToolError, obj, validate

KIT_FIELDS = {"colour": "palette", "pacing": "rhythm", "loudness": "loudness"}   # the traits a kit field can hold (direction.KIT)
NOTE_MEASURES = {"light": ("picture", "luma"), "saturation": ("picture", "saturation"), "motion": ("picture", "motion"),
                 "pauses": ("sound", "pauses"), "beat_offset": ("music", "cut_to_beat_ms")}
MEASURE_TRAIT = {"motion": "motion", "luma": "light", "contrast": "light", "saturation": "saturation", "shot_seconds": "pacing",
                 "rms_db": "loudness", "pause_seconds": "pauses", "beat_offset_ms": "beat_offset"}
PICTURE_KEYS = ("motion", "luma", "contrast", "saturation", "detail")
SHORT_SHOTS, SHORT_SECONDS = 20, 60.0   # a sample below either is reported as short
PAUSE_SECONDS = 0.5                      # shorter silences are not pauses
TRIM = 0.1                               # the trimmed mean drops this share of shots at each end
SIMILAR = 40.0                           # RGB distance (of 441) under which two dominant colours are one look
CUT_BIN, MAX_SAMPLES, MAX_CHANGES, MAX_PALETTE = 10.0, 1000, 500, 6
KS_DIFFERENT = 0.3                       # Kolmogorov-Smirnov distance from which two distributions are reported as different
TOLERANCE_LU = 1.0                       # the loudness tolerance of a drafted kit (stated, not measured)
BPM_RANGE = (60, 200)                    # music.analyze's default tempo range
MUSIC_SECTIONS, MUSIC_SEGMENTS = 64, 64  # provisional sections and pulse segments kept in an analysis
USE_TRAITS = "traits"                    # the only allowed_use that lets a trait be carried over
RECIPE = {"reference": 1, **analysis.RECIPES}
TRANSITIONS = {"status": "provisional", "hard_cuts": None, "gradual": None,
               "reason": "boundaries are scene changes; a dissolve or a fade can be one of them and is not classified"}
STEMS_NOTE = "one mixed track: dialogue and music stems are not separated, so neither is measured"
STEMS_ALIGNED = "the user states that the stems share the reference's timeline; the alignment is not checked"
DEPARTURES_NOTE = "a difference is a distribution gap (two-sample Kolmogorov-Smirnov distance), not a grade; equal means can differ in shape."
LIMITS = ("colour: 8-bit RGB as FFmpeg decodes it; no colour-space conversion or calibration; HDR and wide-gamut sources are not compared.",
          "palette: dominant colours of sampled pictures (about 2 per second per shot), not a full palette.",
          "motion: mean frame-to-frame luma change; a camera move and an object moving look alike; scene changes are excluded.",
          "texture: detail is sharpness only; film grain and compression noise are not separated from it.",
          "shots: boundaries inherit the scene detector's threshold; fades and dissolves may be missed or counted as cuts; transition kinds are provisional.",
          "music: cut-to-beat offsets come from music.analyze's pulse, only for cuts inside a medium or high confidence segment; sections are provisional.",
          "colour: dominant colours are not compared by distribution (packed RGB has no order); compare them through the palette.",
          "loudness: whole-file figures even when ranges are given; the ranges clip picture and shot measures only.")
ADD = obj({"path": IN_FILE, "ranges": {"type": "array", "maxItems": 32, "items": RANGE}, "allowed_use": strings("measure", "traits", "unknown"),
           "attribution": TEXT, "title": TEXT}, ("path",))
STEMS_REQUEST = obj({"aligned": BOOL, "dialogue": IN_FILE, "music": IN_FILE}, ("aligned",))
MEASURE = obj({"reference": ID, "background": BACKGROUND, "stems": STEMS_REQUEST}, ("reference",))
CANDIDATE = obj({"path": IN_FILE, "analysis": ID, "profile": ID, "audit": ID})   # exactly one, checked in _candidate
COMPARE = obj({"references": {"type": "array", "minItems": 1, "maxItems": 8, "items": ID}, "candidate": CANDIDATE}, ("references",))
SELECT = obj({"reference": ID, "traits": {"type": "array", "minItems": 1, "maxItems": 16, "items": TRAIT}}, ("reference", "traits"))
KIT_REQUEST = obj({"selections": {"type": "array", "minItems": 1, "maxItems": 16, "items": ID}, "name": TEXT,
                   "choices": {"type": "array", "maxItems": 16, "items": obj({"trait": strings(*TRAITS), "reference": ID, "selection": ID}, ("trait",))},
                   "store": BOOL}, ("selections",))
DEPARTURES = obj({"reference": ID, "selection": ID, "candidate": CANDIDATE, "store": BOOL}, ("candidate",))
LIST = obj({"status": strings("current", "changed", "missing"), "verify": BOOL})


def _identity(path):
    stat = path.stat()
    return {"path": str(path), "bytes": stat.st_size, "modified_ns": str(stat.st_mtime_ns), "sha256": media.file_sha256(path)}


def _stat_matches(target):
    """The file's size and modified time are the ones recorded: the bytes are then taken as the same unless the caller asks to verify."""
    stat = Path(target["path"]).stat()
    return stat.st_size == target["bytes"] and str(stat.st_mtime_ns) == target["modified_ns"]


def _status(target, verify=True):
    """current, changed (the bytes differ from the stored identity) or missing. With verify false, a file whose size and time match is
    current without being read (a same-size rewrite that keeps its time needs verify); otherwise the bytes are hashed."""
    path = Path(target["path"])
    if not path.is_file():
        return "missing"
    if not verify and _stat_matches(target):
        return "current"
    return "current" if media.file_sha256(path) == target["sha256"] else "changed"


def _number(value):
    """The value as a float when it is a finite number (not a bool), else None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def _intact(call, doc_type):
    """(id, document, info) of the intact documents of a type, oldest first. A modified or unreadable document is skipped."""
    rows = []
    for doc_id, info in call.ws.index().items():
        if info.get("type") == doc_type:
            document, modified = call.ws.read(doc_id, info)
            if document is not None and not modified:
                rows.append((info.get("seq") or 0, doc_id, document, info))
    return [(doc_id, document, info) for _seq, doc_id, document, info in sorted(rows, key=lambda row: row[0])]


def _stored(call, reference_id):
    """(document, index entry) of a reference document. A document deleted from the workspace is named as such: its analyses still
    read by id, but nothing can be selected or drafted from it (the index keeps the entry, so the generic message would mislead)."""
    info = call.ws.index().get(reference_id)
    if info is not None and info.get("type") == "reference" and call.ws.read(reference_id, info)[0] is None:
        raise ToolError(f"{reference_id}: its reference document is missing from the workspace (deleted or unreadable). Its analyses still "
                        "read by id, but no trait can be selected or drafted from it; add the file again to make a new reference (nothing was stored).")
    return call.document(reference_id, "reference")


def _reference(call, reference_id):
    """The stored reference, refused when it is superseded (its successor is the one to use)."""
    document, info = _stored(call, reference_id)
    if "superseded_by" in info:
        raise ToolError(f"{reference_id} is superseded by {info['superseded_by']}; use that reference (nothing was changed).")
    return document


def _successor(call, reference_id):
    """(id, document) of the reference that stands now: supersession leads to the newest description of the same path."""
    seen = set()
    while True:
        document, info = _stored(call, reference_id)
        if "superseded_by" not in info or reference_id in seen:
            return reference_id, document
        seen.add(reference_id)
        reference_id = info["superseded_by"]


def _analyses(call, sha, ranges):
    """(id, document) of the intact analyses of one set of bytes over these ranges, oldest first."""
    return [(doc_id, document) for doc_id, document, _ in _intact(call, "reference_analysis")
            if document["target"]["sha256"] == sha and document.get("clipped_to", []) == ranges and document.get("recipe") == RECIPE]


def _latest(call, document):
    """(id, document) of the newest analysis of a reference's bytes over its ranges, or (None, None)."""
    found = _analyses(call, document["target"]["sha256"], document.get("ranges", []))
    return found[-1] if found else (None, None)


def _thin(values):
    """Up to MAX_SAMPLES values, evenly chosen, and whether any were left out."""
    values = [round(float(value), 3) if isinstance(value, float) else value for value in values if value is not None]
    if len(values) <= MAX_SAMPLES:
        return values, False
    step = len(values) / MAX_SAMPLES
    return [values[int(k * step)] for k in range(MAX_SAMPLES)], True


def _dist(values):
    """Quantiles (linear), mean and trimmed mean of the values; a missing distribution says why, it is never 0."""
    kept = sorted(float(value) for value in values if value is not None and not math.isnan(float(value)))
    if not kept:
        return {"n": 0, "reason": "no value was measured"}
    count = len(kept)

    def at(share):
        place = (count - 1) * share
        low = math.floor(place)
        high = min(count - 1, low + 1)
        return kept[low] + (kept[high] - kept[low]) * (place - low)

    cut = int(count * TRIM)
    trimmed = kept[cut:count - cut] or kept
    return {"n": count, **{f"p{int(share * 100)}": round(at(share), 3) for share in (0.1, 0.25, 0.5, 0.75, 0.9)},
            "mean": round(sum(kept) / count, 3), "trimmed_mean": round(sum(trimmed) / len(trimmed), 3)}


def distance(first, second):
    """Two-sample Kolmogorov-Smirnov distance: the largest gap between the two empirical distributions (0 for equal samples).
    Both samples need at least one value."""
    left, right = sorted(first), sorted(second)
    if not left or not right:
        raise ValueError("distance needs at least one value in each sample")
    return max((abs(bisect_right(left, x) / len(left) - bisect_right(right, x) / len(right)) for x in set(left) | set(right)), default=0.0)


def _rgb(colour):
    return [int(colour[at:at + 2], 16) for at in (1, 3, 5)]


def _pieces(shots, spans):
    """(start, end, value) of each shot clipped to the measured spans; a shot across two spans is counted once per span.
    A shot with no decoded frame (unreadable picture) is not a measured shot and is left out."""
    found = []
    for shot in shots:
        if not shot["value"].get("frames"):
            continue
        for low, high in spans:
            start, end = max(shot["start"], float(low)), min(shot["end"], float(high))
            if end > start + 1e-9:
                found.append((start, end, shot["value"]))
    return found


def _alternation(colours):
    """Share of shots that resemble the shot two before and differ from the one before. A shot without a dominant colour
    (None) takes part in no triple."""
    triples = [(colours[k - 2], colours[k - 1], colours[k]) for k in range(2, len(colours))]
    usable = [triple for triple in triples if None not in triple]
    if not usable:
        return {"share": None, "triples": 0, "reason": "fewer than three consecutive shots with a dominant colour"}
    hits = sum(1 for first, second, third in usable if math.dist(_rgb(third), _rgb(first)) < SIMILAR and math.dist(_rgb(third), _rgb(second)) >= SIMILAR)
    return {"share": round(hits / len(usable), 3), "triples": len(usable), "reason": None,
            "note": "provisional: a shot resembling the one two before, unlike the one before"}


def _picture(pieces):
    seconds = [end - start for start, end, _ in pieces]
    values = {key: _dist([value.get(key) for _, _, value in pieces]) for key in PICTURE_KEYS}
    weight = Counter()
    for start, end, value in pieces:
        for item in value.get("palette") or []:
            weight[item["color"]] += (end - start) * item["share"]
    spread = sum(weight.values())
    # floored, so the rounded shares can never add up to more than 1 (direction._kit_rules refuses that)
    palette = {"colours": [{"color": colour, "share": math.floor(part / spread * 1000) / 1000} for colour, part in weight.most_common(MAX_PALETTE)] if spread else [],
               "reason": None if spread else "no sampled picture in the measured spans"}
    return {**values, "palette": palette, "flags": dict(Counter(flag for _, _, value in pieces for flag in value.get("flags", []))),
            "frames": sum(value.get("frames", 0) for _, _, value in pieces)}, seconds


def _sound(observations, spans, loudness):
    def inside(moment):
        return any(float(low) <= moment < float(high) for low, high in spans)

    blocks = [obs["value"]["rms_db"] for obs in observations if obs["kind"] == "sound" and obs["value"].get("rms_db") is not None
              and inside((obs["start"] + obs["end"]) / 2)]
    pauses = [min(obs["end"], float(high)) - max(obs["start"], float(low)) for obs in observations if obs["kind"] == "silence"
              for low, high in spans if min(obs["end"], float(high)) - max(obs["start"], float(low)) >= PAUSE_SECONDS]
    level = loudness["integrated_lufs"]
    return {"loudness": {"scope": "whole file (reference ranges are not applied to loudness)", "integrated_lufs": level,
                         "loudness_range_lu": loudness["loudness_range_lu"], "true_peak_dbfs": loudness["true_peak_dbfs"],
                         "reason": None if level is not None else loudness.get("reason") or "silent, or too short to measure (needs 0.4 s above the gate)"},
            "rms_db": _dist(blocks), "pauses": {"count": len(pauses), "seconds": _dist(pauses)},
            "stems": {"dialogue": None, "music": None, "reason": STEMS_NOTE}}, blocks, pauses


def _loudness_of(path, cache):
    """Integrated loudness, range and true peak of the first audio stream; a file that cannot be measured gives nulls and a reason."""
    try:
        return media.loudness(path, cache)["ranges"][0]
    except ToolError as error:
        return {"integrated_lufs": None, "loudness_range_lu": None, "true_peak_dbfs": None, "reason": f"not measured: {str(error)[:160]}"}


def _pulses(path, cache, stream=0):
    """music.analyze's pass without a stored map: the track's pulse segments, gaps and sections in file seconds, from its first audio
    sample (None with a reason when the track is shorter than music's minimum). At most music.MAX_SECONDS are read."""
    meta = media.info(path, cache)
    audio = media._need_audio(meta)
    _video, lead = profiles.leads(meta)
    start = float(lead)
    end = media._span(meta, start, None)
    if audio.get("duration") is not None:
        end = min(end, start + audio["duration"])
    end = min(end, start + music.MAX_SECONDS)
    if end - start < music.MIN_SECONDS:
        return None, f"the track is {round(end - start, 1)} s long: music measures at least {music.MIN_SECONDS} s"
    low, full = music._decode(path, cache, stream, start, end)
    core = music._shift(music._analysis(low, full, *BPM_RANGE), start)
    return {"start": round(start, 4), "end": round(start + len(low) / media.BEAT_RATE, 4), "segments": core["segments"], "gaps": core["gaps"],
            "sections": core["sections"], "pins": []}, None


def _music(path, cache, cuts):
    """Cut-to-beat offsets (ms, absolute) read with music.nearest, the pulse's sections and the uncertainty music reports. A cut counts
    only inside a segment of medium or high confidence: a cut in a weak or missing pulse is counted, never measured. Returns (measures, offsets)."""
    try:
        doc, reason = _pulses(path, cache)
    except ToolError as error:
        return {"cut_to_beat_ms": None, "reason": f"the beat pass failed: {str(error)[:160]}"}, []
    if doc is None:
        return {"cut_to_beat_ms": None, "reason": reason}, []
    segments = doc["segments"]
    if not segments:
        found = ", ".join(sorted({gap["reason"] for gap in doc["gaps"]})) or "none"
        return {"cut_to_beat_ms": None, "reason": f"no pulse: no stable beat was found (gaps: {found})"}, []
    offsets, weak, outside = [], 0, 0
    for cut in cuts:
        segment = next((seg for seg in segments if seg["start"] <= cut < seg["end"]), None)
        if segment is None:
            outside += 1
        elif segment["confidence"] == "low":
            weak += 1
        else:
            offsets.append(abs(music.nearest(doc, cut, kinds=("beat",))["beat"]["delta_ms"]))
    tempos = sorted({seg["bpm"] for seg in segments})
    confidence = {level: sum(1 for seg in segments if seg["confidence"] == level) for level in ("high", "medium", "low")}
    return {"cut_to_beat_ms": _dist(offsets), "cuts": {"measured": len(offsets), "weak_pulse": weak, "outside_pulse": outside},
            "pulse": {"segments": len(segments), "bpm": [tempos[0], tempos[-1]], "confidence": confidence, "uncovered_seconds": music._uncovered(doc)},
            "tempo": "variable: each segment keeps its own tempo and phase; read each segment's confidence" if len(tempos) > 1 else "one tempo",
            "segments": [{"start": round(seg["start"], 3), "end": round(seg["end"], 3), "bpm": seg["bpm"], "confidence": seg["confidence"]}
                         for seg in segments[:MUSIC_SEGMENTS]],   # the tempo of each stretch, so a change of tempo is visible
            "segments_total": len(segments),
            "sections": [{"start": item["start"], "end": item["end"], "confidence": item["confidence"], "origin": "inferred"}
                         for item in doc["sections"][:MUSIC_SECTIONS]],
            "reason": None if offsets else "no cut lies in a pulse of medium or high confidence"}, offsets


def _stems(call, request):
    """The user's stems as identities and loudness. Nothing separates or aligns them here: the user's word is kept as the alignment."""
    found = {"aligned": True, "note": STEMS_ALIGNED, "dialogue": None, "music": None}
    for role in ("dialogue", "music"):
        if role in request:
            path = Path(request[role])
            if not path.is_file():
                raise ToolError(f"the {role} stem is not a file: {path} (nothing was stored).")
            found[role] = {"target": _identity(path), "loudness": _loudness_of(path, call.cache)}
    return found


def _analyse(call, path, ranges, cancelled, stems=None):
    """Measures and samples of one file (no document is written). Raises ToolError for a file without a picture or a cancel."""
    cache = call.cache
    clock = analysis.clock(path, cache)
    if clock["video"] is None:
        raise ToolError("measure needs a picture stream; this file has none (nothing was stored).")
    duration = clocks.exact(clock["duration"])
    spans = [(clocks.exact(span["start"]), clocks.exact(span["end"])) for span in ranges] or [(Fraction(0), duration)]
    cores = analysis.windows(clock["duration"])
    try:
        picture = [analysis.analyse(path, cache, clock, {"kind": "picture", "stream": clock["video"]["stream"], **window}, cancelled) for window in cores]
        sound = [analysis.analyse(path, cache, clock, {"kind": "sound", "stream": clock["audio"][0]["stream"], **window}, cancelled)
                 for window in cores] if clock["audio"] else []
    except analysis.Cancelled:
        raise ToolError("measure was cancelled before it stored anything; nothing was stored.") from None
    shots = analysis.assemble_shots(clock, picture)
    pieces = _pieces(shots, spans)
    picture_measures, seconds = _picture(pieces)
    total = sum(seconds)
    unread = sum(max(0.0, min(float(high), float(stop)) - max(float(low), float(start))) for unit in picture for low, high in unit["unreadable"]
                 for start, stop in spans)
    reasons = sorted({obs["value"]["reason"] for unit in picture for obs in unit["observations"] if obs["kind"] == "unreadable"})
    cuts = [shot["start"] for shot in shots if shot["start"] > 0 and any(float(low) < shot["start"] < float(high) for low, high in spans)]
    colours = [value["palette"][0]["color"] if value.get("palette") else None for _, _, value in pieces]
    dominant = [int(colour[1:], 16) for colour in colours if colour]
    bins = Counter(int(cut // CUT_BIN) for cut in cuts)
    cutting = {"shots": len(seconds), "boundaries": len(cuts), "boundaries_per_minute": round(len(cuts) * 60 / total, 2) if total else None,
               "shot_seconds": _dist(seconds), "longest_share": round(max(seconds) / total, 3) if total else None,
               "cut_density_per_10s": [bins.get(k, 0) for k in range(math.ceil(float(max(high for _, high in spans)) / CUT_BIN))],
               "alternation": _alternation(colours), "change_points": [round(cut, 3) for cut in cuts[:MAX_CHANGES]], "transitions": dict(TRANSITIONS)}
    observations = analysis.assemble_sound(sound) if sound else []
    loudness = _loudness_of(path, cache) if clock["audio"] else None
    if loudness is not None:
        sound_measures, blocks, pauses = _sound(observations, spans, loudness)
    else:
        sound_measures, blocks, pauses = {"reason": "the file has no audio stream"}, [], []
    if stems is not None:
        sound_measures["stems"] = {"origin": "user", "aligned": STEMS_ALIGNED, "reason": None,
                                   **{role: stems[role]["loudness"] if stems[role] else None for role in ("dialogue", "music")}}
    music_stem = stems["music"]["target"]["path"] if stems and stems.get("music") else None   # the user's aligned music stem carries the beats
    music, beats = _music(Path(music_stem) if music_stem else path, cache, cuts) if music_stem or clock["audio"] else ({"cut_to_beat_ms": None, "reason": "the file has no audio stream"}, [])
    music["source"] = "user stem, aligned as the user states" if music_stem else "mixed track"
    sample = {"shots": len(seconds), "picture_seconds": round(total, 3), "unreadable_seconds": round(unread, 3), "sound_blocks": len(blocks),
              "short": len(seconds) < SHORT_SHOTS or total < SHORT_SECONDS}
    measures = {"picture": picture_measures, "cutting": cutting, "sound": sound_measures, "music": music, "sample": sample}
    series = {**{key: [value.get(key) for _, _, value in pieces] for key in PICTURE_KEYS}, "shot_seconds": seconds, "rms_db": blocks,
              "pause_seconds": pauses, "beat_offset_ms": beats, "dominant_rgb": dominant}
    samples, subsampled = {}, False
    for key, numbers in series.items():
        samples[key], cut = _thin(numbers)
        subsampled = subsampled or cut
    notes = list(LIMITS) + ([f"samples: evenly chosen, at most {MAX_SAMPLES} values per measure"] if subsampled else [])
    if clock["video"].get("variable"):
        notes.append("variable frame rate: shot durations come from the decoded picture times; frame addressing is not exact.")
    if unread > 0:
        notes.append(f"unreadable picture: {round(unread, 3)} s could not be decoded ({'; '.join(reasons) or 'no reason given'}); "
                     "the shots and distributions leave it out.")
    if sample["short"]:
        notes.append(f"short sample: {len(seconds)} shot(s) over {round(total, 1)} s; distributions say little about the whole material.")
    return {"measures": measures, "samples": samples, "limits": notes, "end": clocks.text(duration), "cutting": cutting, "music": music}


def _candidate(call, candidate, cancelled):
    """The measures a departure or comparison reads: a stored analysis, a stored profile, a stored audit, or a file measured now and not stored."""
    if not isinstance(candidate, dict) or len(candidate) != 1:
        raise ToolError("candidate needs exactly one of path (a media file, measured now, not stored), analysis, profile or audit (stored ids).")
    if "analysis" in candidate:
        document, _info = call.document(candidate["analysis"], "reference_analysis")
        return {"source": candidate["analysis"], "measures": document["measures"], "samples": document["samples"], "stored": True}
    if "profile" in candidate:   # the profile keeps frames and offsets, not per-sample picture or sound: those distributions are not measured
        document, _info = call.document(candidate["profile"], "profile")
        rate = Fraction(document["rate"])
        shots = [frames / rate for frames in document["tracks"].get("shot_durations", [])]
        offsets = [abs(item["ms"]) for item in document["tracks"].get("cut_to_beat", [])]
        return {"source": candidate["profile"], "measures": {"cutting": {"shot_seconds": _dist(shots)}, "music": {"cut_to_beat_ms": _dist(offsets)}},
                "samples": {"shot_seconds": [float(value) for value in shots], "beat_offset_ms": [float(value) for value in offsets]}, "stored": True}
    if "audit" in candidate:   # an audit holds a verdict and counts: no distribution can be compared with it
        document, _info = call.document(candidate["audit"], "audit")
        return {"source": candidate["audit"], "measures": {}, "samples": {}, "stored": True,
                "reason": f"an audit holds the verdict {document['verdict']} and counts, not distributions: nothing to compare"}
    path = Path(candidate["path"])
    if not path.is_file():
        raise ToolError(f"candidate path is not a file: {path}")
    return {"source": str(path), **_analyse(call, path, [], cancelled), "stored": False}


def _add(call, request):
    path = Path(request["path"])
    if not path.is_file():
        raise ToolError(f"{path} is not a file: a reference needs a file that exists now (nothing was stored).")
    duration = clocks.exact(analysis.clock(path, call.cache)["duration"])
    ranges = request.get("ranges", [])
    for index, span in enumerate(ranges):
        start, end = clocks.exact(span["start"]), clocks.exact(span["end"])
        if start < 0 or end <= start or end > duration:
            raise ToolError(f"ranges[{index}] must satisfy 0 <= start < end <= {clocks.text(duration)} s (got {span['start']} to {span['end']}); nothing was stored.")
    target = _identity(path)
    fields = {"title": request.get("title", path.stem), "target": target, "allowed_use": request.get("allowed_use", "unknown"), "ranges": ranges,
              **({"attribution": request["attribution"]} if "attribution" in request else {})}
    current = [(doc_id, document) for doc_id, document, info in _intact(call, "reference") if "superseded_by" not in info and document["target"]["path"] == str(path)]
    if current and current[-1][1]["target"]["sha256"] == target["sha256"] and all(current[-1][1].get(key) == fields.get(key)
                                                                                    for key in ("title", "allowed_use", "attribution", "ranges")):
        return {"reference": current[-1][0], "reused": True, "status": _status(target), "next": "measure {reference}"}
    old = current[-1][0] if current else None
    stored = call.put("reference", fields, supersedes=old)
    return {"reference": stored["id"], "reused": False, "superseded": old, "status": "current", "sha256": target["sha256"], "bytes": target["bytes"],
            "duration": clocks.text(duration), "analyses_for_these_bytes": len(_analyses(call, target["sha256"], ranges)),
            "next": "measure {reference} (a background job for long files)"}


def _measured(reference_id, analysis_id, document, reused):
    sample, cutting = document["measures"]["sample"], document["measures"]["cutting"]
    return {"analysis": analysis_id, "reused": reused, "reference": reference_id, "shots": sample["shots"], "boundaries": cutting["boundaries"],
            "short_sample": sample["short"], "unreadable_seconds": sample["unreadable_seconds"],
            "stems": "given by the user, loudness only" if document.get("stems") else "not measured (one mixed track)",
            "music": document["measures"]["music"]["reason"] or "measured",
            "next": "select {reference, traits} to choose traits, or compare {references} to read the distributions."}


def _measure(call, request):
    reference_id = request["reference"]
    document = _reference(call, reference_id)
    path, target, stems_request = Path(document["target"]["path"]), document["target"], request.get("stems")
    if stems_request is not None and not stems_request["aligned"]:
        raise ToolError("stems need aligned: true (the user states that they share the reference's timeline). Nothing was measured.")

    def work(progress, cancelled):
        if not path.is_file():
            raise ToolError(f"{path} is missing: the reference keeps its description and earlier analyses; put the file back, or add the new file, then measure.")
        if media.file_sha256(path) != target["sha256"]:
            raise ToolError(f"{path} changed since it was added: add it again (the new reference supersedes this one), then measure. Nothing was stored.")
        stems = _stems(call, stems_request) if stems_request else None
        ranges = document.get("ranges", [])
        for doc_id, existing in _analyses(call, target["sha256"], ranges):   # the same bytes, ranges and stems: the measured facts are reused
            if existing.get("stems") == stems:
                return _measured(reference_id, doc_id, existing, True)
        result = _analyse(call, path, ranges, cancelled, stems)
        if media.file_sha256(path) != target["sha256"]:   # publication check: the file must not change while it is read
            raise ToolError(f"{path} changed during the measure; nothing was stored. Add the file again and measure.")
        fields = {"reference": reference_id, "target": target, "measured": {"start": "0", "end": result["end"]}, "clipped_to": ranges,
                  "measures": result["measures"], "samples": result["samples"], "limits": result["limits"], "recipe": RECIPE,
                  **({"stems": stems} if stems else {})}
        stored = call.put("reference_analysis", fields)
        return _measured(reference_id, stored["id"], fields, False)

    if request.get("background"):
        return call.job("measure reference", work, 1800, None)
    return work(lambda *_: None, lambda: False)


def _compare(call, request):
    sources = []
    for reference_id in request["references"]:
        document = _reference(call, reference_id)
        analysis_id, measured = _latest(call, document)
        if measured is None:
            sources.append({"source": reference_id, "analysis": None, "reason": "no analysis: run measure first"})
        else:
            sources.append({"source": reference_id, "analysis": analysis_id, "status": _status(document["target"]), "measures": measured["measures"]})
    if request.get("candidate"):
        sources.append(_candidate(call, request["candidate"], lambda: False))
    warnings = [f"{source['source']}: the file is {source['status']}; its analysis describes the bytes measured at add time, not the file now"
                for source in sources if source.get("status") not in (None, "current")]
    table = []
    for label in ("picture.motion", "picture.luma", "picture.contrast", "picture.saturation", "cutting.shot_seconds", "sound.rms_db", "music.cut_to_beat_ms"):
        rows = []
        for source in sources:
            value = source.get("measures")
            for part in label.split("."):
                value = value.get(part) if isinstance(value, dict) else None
            if not isinstance(value, dict):
                value = {"n": 0, "reason": "no analysis" if "measures" not in source else "not measured"}
            rows.append({"source": source["source"], **{key: value[key] for key in ("n", "p10", "p50", "p90", "reason") if key in value}})
        table.append({"measure": label, "rows": rows})
    keep = ("source", "analysis", "status", "reason", "stored")
    return {"sources": [{key: source[key] for key in keep if key in source} for source in sources], "table": table, "warnings": warnings,
            "grade": None, "note": "distributions side by side; no similarity grade. Read the sample counts and limits before comparing.",
            "limits": list(LIMITS)}


def _select(call, request):
    reference_id = request["reference"]
    document = _reference(call, reference_id)
    if document["allowed_use"] != USE_TRAITS:
        raise ToolError(f"allowed_use is {document['allowed_use']}: no trait can be carried over from this reference (nothing was stored). "
                        "Add the reference again with allowed_use traits, if the rights allow it.")
    analysis_id, measured = _latest(call, document)
    if measured is None:
        raise ToolError("measure the reference before choosing traits: there is nothing measured to choose from (nothing was stored).")
    traits = []
    for item in request["traits"]:
        if not item["why"].strip():
            raise ToolError(f"trait {item['trait']} needs a why: the reason it is carried over (nothing was stored).")
        value = item.get("value")
        if "value" in item and _number(value) is None and not (isinstance(value, str) and 0 < len(value) <= 256):
            raise ToolError(f"trait {item['trait']}: value must be a finite number or text of 256 characters at most (nothing was stored).")
        if item["trait"] in ("pacing", "loudness") and "value" in item and _number(value) is None:   # kit drafts use only numbers here
            raise ToolError(f"trait {item['trait']} takes a number as its value (a text value would be dropped): give seconds or LUFS (nothing was stored).")
        traits.append(dict(item))
    stored = call.put("reference_selection", {"reference": reference_id, "analysis": analysis_id, "traits": traits})
    unclassified = sorted({item["trait"] for item in traits if "category" not in item})
    return {"selection": stored["id"], "reference": reference_id, "analysis": analysis_id,
            "traits": [{"trait": item["trait"], "use": item["use"], "category": item.get("category"), "kit_field": KIT_FIELDS.get(item["trait"]),
                        "note_only": item["trait"] not in KIT_FIELDS} for item in traits],
            **({"questions": [{"trait": trait, "question": f"Is {trait} a style preference, a one-off constraint or specific to the content? "
                                                          "Answer with category on that trait."} for trait in unclassified]} if unclassified else {}),
            "next": "kit {selections: [...]} drafts a kit; nothing is adopted until a later explicit choice."}


def _conflict(trait, rows, why):
    """One question for a trait that more than one selection offers and no choice settles."""
    return {"trait": trait, "selections": [row[0] for row in rows], "references": sorted({row[1] for row in rows}), "why": why,
            "question": f"Which {trait} should the kit follow? Name one reference or selection in choices."}


def _kit(call, request):
    choices = request.get("choices", [])
    selections, notes, conflicts, files = [], [], [], []
    entries = defaultdict(list)   # trait -> [(selection id, reference id, trait item, analysis document)]
    for selection_id in dict.fromkeys(request["selections"]):
        selection, _info = call.document(selection_id, "reference_selection")
        measured, _info = call.document(selection["analysis"], "reference_analysis")
        current_id, current = _successor(call, selection["reference"])
        if current["allowed_use"] != USE_TRAITS:
            raise ToolError(f"{selection_id}: its reference allows {current['allowed_use']}, not traits, so no trait of it goes into a kit (nothing was stored).")
        selections.append(selection_id)
        status = _status(current["target"])
        if status == "changed" or measured["target"]["sha256"] != current["target"]["sha256"]:   # the analysis describes other bytes
            raise ToolError(f"{selection_id}: its reference {current_id} no longer holds the bytes it was measured from ({current['target']['path']}): "
                            "select the traits again from the current reference (nothing was stored).")
        files.append({"reference": current_id, "status": status, **({"note": "the file is missing: the kit uses the analysis stored when it was measured"}
                                                                    if status == "missing" else {})})
        for item in selection["traits"]:
            if item["use"] != "ignore":
                entries[item["trait"]].append((selection_id, selection["reference"], item, measured))
    chosen = {}
    for trait, rows in entries.items():
        if len(rows) > 1:
            pick = next((item for item in choices if item["trait"] == trait), None)
            if pick is None:
                conflicts.append(_conflict(trait, rows, "more than one selection offers this trait; pass choices [{trait, reference or selection}]"))
                continue
            rows = [row for row in rows if pick.get("reference", row[1]) == row[1] and pick.get("selection", row[0]) == row[0]]
            if not rows:
                raise ToolError(f"choices: {trait} names a reference or selection that offers no selected {trait} (nothing was stored).")
            if len(rows) > 1:
                conflicts.append(_conflict(trait, rows, "the choice names a reference that offers this trait in more than one selection; name the selection"))
                continue
        chosen[trait] = rows[0]
    draft = {"name": request.get("name", "reference kit"), "by": "agent"}
    for trait, (selection_id, reference_id, item, measured) in sorted(chosen.items()):
        value = _number(item.get("value"))
        chooser = "the user's" if item["by"] == "user" else "the agent's"      # who chose the value, never the person by default
        if trait == "colour":
            colours = measured["measures"]["picture"]["palette"]["colours"]
            if colours:
                draft["palette"] = {"colours": [{"color": c["color"], "share": c["share"]} for c in colours],
                                    "tolerance_distance": _tolerance(colours, measured["samples"]["dominant_rgb"])}
            else:
                notes.append(_note(trait, reference_id, selection_id, f"not drafted: {measured['measures']['picture']['palette']['reason']}"))
        elif trait == "pacing":
            shots = measured["measures"]["cutting"]["shot_seconds"]
            if shots.get("n"):
                average = value if value is not None else shots["p50"]
                draft["rhythm"] = {"average_shot_seconds": round(average, 3), "tolerance_seconds": round(max(0.05, (shots["p75"] - shots["p25"]) / 2), 3)}
                reading = (f"average_shot_seconds is the median of {shots['n']} measured shots, not a mean, so one long take does not move it" if value is None
                           else f"{chooser} {value} s is used; the reference's median shot is {shots['p50']} s over {shots['n']} shots")
                notes.append(_note(trait, reference_id, selection_id, reading))
            else:
                notes.append(_note(trait, reference_id, selection_id, f"not drafted: {shots['reason']}"))
        elif trait == "loudness":
            loud = measured["measures"]["sound"].get("loudness")
            measured_level = loud["integrated_lufs"] if loud else None
            level = value if value is not None else measured_level
            if level is None:
                reason = loud["reason"] if loud else measured["measures"]["sound"].get("reason", "not measured")
                notes.append(_note(trait, reference_id, selection_id, f"not drafted: {reason}"))
            else:
                draft["loudness"] = {"integrated_lufs": round(level, 1), "tolerance_lu": TOLERANCE_LU}
                if value is not None:
                    reading = (f"the reference measures {measured_level} LUFS over the whole file, a difference of {round(value - measured_level, 1)} LU"
                               if measured_level is not None else "no measured level to compare with")
                    notes.append(_note(trait, reference_id, selection_id, f"{chooser} {value} LUFS is used; {reading}"))
        else:
            notes.append(_note(trait, reference_id, selection_id, f"kept as a note, not a kit field: {_describe(measured, trait)}"))
    validate(draft, obj(direction.KIT, ("name",)), "kit")
    direction._rules("kit", draft)
    stored = None
    if request.get("store"):
        kit = call.put("kit", draft)
        link = call.put("reference_kit", {"kit": kit["id"], "selections": selections, "notes": notes})
        stored = {"kit": kit["id"], "reference_kit": link["id"]}
    return {"draft": draft, "notes": notes, "conflicts": conflicts, "references": files, "stored": stored, "adopted": False,
            "next": "nothing is adopted: a later intention put with kit set to the stored id is the explicit choice."}


def _tolerance(colours, dominant):
    """Explicit tolerance: the 75th percentile distance of each sampled dominant colour to the nearest kit colour, 20 to 200."""
    palette = [_rgb(item["color"]) for item in colours]
    gaps = sorted(min(math.dist(_rgb(f"#{value:06x}"), entry) for entry in palette) for value in dominant)
    if not gaps:
        return 60
    return round(min(200, max(20, gaps[int((len(gaps) - 1) * 0.75)])), 1)


def _describe(measured, trait):
    """The measured distribution a trait names, in words: its median and sample count, or the reason it is absent."""
    part, key = NOTE_MEASURES[trait]
    found = measured["measures"][part].get(key)
    if part == "sound" and key == "pauses" and found:
        found = found["seconds"]
    if isinstance(found, dict) and found.get("n"):
        return f"median {found['p50']} over {found['n']} values"
    return found.get("reason") if isinstance(found, dict) and found.get("reason") else "not measured"


def _note(trait, reference_id, selection_id, text):
    return {"trait": trait, "reference": reference_id, "selection": selection_id, "text": f"{trait}: {text}"}


def _departures(call, request):
    if bool(request.get("reference")) == bool(request.get("selection")):
        raise ToolError("departures needs exactly one of reference or selection (nothing was measured).")
    exceptions, followed = {}, set()
    if "selection" in request:
        selection, _info = call.document(request["selection"], "reference_selection")
        reference_id, base_id = selection["reference"], selection["analysis"]
        base, _info = call.document(base_id, "reference_analysis")
        exceptions = {item["trait"]: item["why"] for item in selection["traits"] if item["use"] != "follow"}
        followed = {item["trait"] for item in selection["traits"] if item["use"] == "follow"}
    else:
        reference_id = request["reference"]
        base_id, base = _latest(call, _reference(call, reference_id))
        if base is None:
            raise ToolError("measure the reference first: there is no analysis to compare with (nothing was stored).")
    candidate = _candidate(call, request["candidate"], lambda: False)
    rows, unintended, intentional, unchosen = [], [], [], []
    for measure, trait in MEASURE_TRAIT.items():
        first, second = base["samples"].get(measure) or [], candidate["samples"].get(measure) or []
        if not first or not second:
            rows.append({"measure": measure, "trait": trait, "different": None, "reason": "a sample is missing on one side"})
            continue
        gap = distance(first, second)
        row = {"measure": measure, "trait": trait, "distance": round(gap, 3), "different": gap >= KS_DIFFERENT,
               "reference": _dist(first), "candidate": _dist(second), "followed": trait in followed}
        if row["different"]:
            if trait in exceptions:
                row["exception"], row["intentional"] = exceptions[trait], True
                intentional.append(measure)
            elif trait in followed:
                unintended.append(measure)
            else:
                unchosen.append(measure)
        rows.append(row)
    result = {"reference": reference_id, "candidate": candidate["source"], "rows": rows, "unintended": unintended, "intentional": intentional,
              "not_chosen": unchosen, "exceptions": exceptions, "threshold": KS_DIFFERENT, "note": DEPARTURES_NOTE, "limits": list(LIMITS)}
    if request.get("store"):
        stored = call.put("reference_departures", {"reference": reference_id, "analysis": base_id, "candidate": candidate["source"], "rows": rows,
                                                   "unintended": unintended, "intentional": intentional, "not_chosen": unchosen,
                                                   "exceptions": exceptions, "note": DEPARTURES_NOTE})
        result["stored"] = stored["id"]
    return result


def _list(call, request):
    rows = []
    for doc_id, document, info in _intact(call, "reference"):
        if "superseded_by" in info:
            continue
        verify = request.get("verify", False)
        status = _status(document["target"], verify)
        if "status" in request and request["status"] != status:
            continue
        checked = "none" if status == "missing" else "hash" if verify or not _stat_matches(document["target"]) else "stat"
        rows.append({"reference": doc_id, "title": document["title"], "path": document["target"]["path"], "status": status, "checked": checked,
                     "allowed_use": document["allowed_use"], "analyses": len(_analyses(call, document["target"]["sha256"], document.get("ranges", []))),
                     "sha256": document["target"]["sha256"][:16]})
    return call.page("references", rows, direction.digest([row["reference"] + row["status"] for row in rows]))


ACTIONS = {
    "add": Action(_add, ADD, "Record a reference file: its identity (sha256), ranges, allowed use and attribution. Nothing is measured yet.", access="store",
                  example={"path": "D:\\Media\\reference\\trailer.mp4", "ranges": [{"start": "0", "end": "30"}], "allowed_use": "traits",
                           "attribution": "Creator on file, licence noted by the user", "title": "Trailer A"},
                  conditions=("the file must exist now and be readable media; a changed file at the same path is added again and supersedes the old reference.",
                              "the same bytes at another path share their measured analyses.",
                              "first use: nothing is measured yet; next call measure, then select the traits you want, then kit.")),
    "measure": Action(_measure, MEASURE, "Measure shots (motion, light, contrast, saturation, palette), cutting, sound and beats of a reference; store the analysis.",
                      access="index", example={"reference": "0123456789abcdef", "background": False},
                      conditions=("the file must still match its stored sha256; a missing or changed file is refused.",
                                  "an analysis of the same bytes, ranges and stems is reused, not measured again.",
                                  "stems need aligned: true; only their loudness is measured, nothing is separated or aligned here.",
                                  "the analysis keeps the file identity, so it stays readable after the file is deleted.")),
    "compare": Action(_compare, COMPARE, "Distributions of references (and a candidate) side by side, with sample counts and limits; no similarity grade.",
                      access="index", example={"references": ["0123456789abcdef"], "candidate": {"path": "D:\\Media\\cut.mp4"}},
                      conditions=("a candidate path is measured now and not stored; a missing analysis is reported, not measured.",
                                  "a candidate may be a stored analysis, a stored profile (shot lengths and cut offsets) or a stored audit (a verdict: nothing is compared).",
                                  "a missing or changed reference file is reported in warnings; its analysis is still read.")),
    "select": Action(_select, SELECT, "Choose which traits of a reference a person or an agent carries over, each with a reason.", access="store",
                     example={"reference": "0123456789abcdef", "traits": [{"trait": "pacing", "use": "follow", "why": "fast cuts suit the gameplay", "by": "user"}]},
                     conditions=("allowed_use must be traits; a reference gives no global preference and never reuses its media.",
                                 "a value is a finite number or text of 256 characters at most.",
                                 "category (style, constraint or content) is optional; a trait without one is asked about in questions.")),
    "kit": Action(_kit, KIT_REQUEST, "Draft a style kit from selections (palette, rhythm, loudness); other traits become notes. Stored only when asked; never adopted.",
                  access="store", example={"selections": ["0123456789abcdef"], "store": False},
                  conditions=("two selections offering one trait are a conflict until choices names a reference or a selection.",
                              "a trait with no measured value is not drafted; the note says why.")),
    "departures": Action(_departures, DEPARTURES, "Compare a candidate with a reference or selection: distributions, meaningful differences and intentional exceptions.",
                         access="store", example={"reference": "0123456789abcdef", "candidate": {"path": "D:\\Media\\cut.mp4"}, "store": False},
                         conditions=("exactly one of reference or selection; the candidate is measured now and not stored, unless it is a stored analysis, profile or audit.",
                                     "store: true writes a reference_departures document, shown in the review page.")),
    "list": Action(_list, LIST, "Reference descriptions with status (current, changed or missing), analyses and selections, as pages.", access="read",
                   example={"status": "current"}, pages="references",
                   conditions=("a file whose size and time match is current without a read (checked: stat); verify true reads every file (checked: hash).",)),
}
