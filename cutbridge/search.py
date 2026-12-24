"""Search the media index (1.5.0, lot C: C11, C12 and the search part of C13).

query runs predicates over the indexed sources and returns hits: spans with a score, the reasons, a status (confirmed, proxy or
unknown), the observations used and a context range. parse turns a French or English sentence into inspectable predicates and lists
the words it did not understand. inspect shows the facts, coverage and proposed evidence calls of one span. Nothing here decodes
media, runs a VEGAS job or writes: a query reads one snapshot of the index, and a cursor is refused once the index changes.

A label is confirmed only when viewed evidence covers its span; a label from a file name is a proxy. A span without a measure is
unknown, never silence or zero: an unknown hard predicate excludes the span and is counted in `unknown`.
"""

import bisect
import hashlib
import json
import math
import re
import unicodedata
from collections import Counter

from . import analysis, clocks, index
from .editorial import Action
from .records.common import SECONDS, strings
from .schemas import BOOL, ToolError, obj

KINDS = ("shot", "sound", "silence", "label", "speech", "unreadable")
FLAGS = ("dark", "bright", "still", "clipped_high", "clipped_low", "shaky", "borders")
COVERED_SPEECH = 0.9         # a transcript must cover this share of a span before its words or density are judged
SILENT_SHARE = 0.5           # a span is silent when silence covers at least this share of it
WEIGHT = {"confirmed": 1.0, "proxy": 0.5}
CONTEXT, MAX_OBS, MAX_WHY, SHEET_SECONDS = 2.0, 16, 12, 600.0   # *_total fields count what the lists leave out
NUMBER = {"type": "number", "minimum": -300, "maximum": 300}
FIELDS = {"time": ("start", "end"), "source": ("ids",), "origin": ("origins",), "label": ("labels", "semantic"), "motion": ("min", "max"),
          "light": ("min", "max", "proxy"), "saturation": ("min", "max"), "shot_length": ("min", "max"), "flag": ("flags", "present"),
          "sound": ("min", "max", "measure"), "silence": ("present",), "speech": ("words",), "speech_density": ("min", "max")}
COMMON = ("type", "hard", "negate", "proxy")
RANGED = ("motion", "light", "saturation", "shot_length", "sound", "speech_density")
REQUIRED = {"time": ("start", "end"), "source": ("ids",), "origin": ("origins",), "label": ("labels",), "flag": ("flags",), "speech": ("words",)}

PREDICATE = obj({"type": strings(*FIELDS), "hard": BOOL, "negate": BOOL, "proxy": {"type": "string", "minLength": 1, "maxLength": 40},
                 "start": SECONDS, "end": SECONDS, "ids": {"type": "array", "maxItems": 64, "items": index.SOURCE_ID},
                 "origins": {"type": "array", "maxItems": 4, "items": strings("measured", "user", "agent", "metadata")},
                 "labels": {"type": "array", "maxItems": 16, "items": {"type": "string", "minLength": 1, "maxLength": 80}}, "semantic": BOOL,
                 "min": NUMBER, "max": NUMBER, "measure": strings("rms", "peak"), "present": BOOL,
                 "flags": {"type": "array", "maxItems": len(FLAGS), "items": strings(*FLAGS)},
                 "words": {"type": "array", "maxItems": 16, "items": {"type": "string", "minLength": 1, "maxLength": 40}}}, ("type",))
QUERY = obj({"predicates": {"type": "array", "maxItems": 12, "items": PREDICATE},
             "text": {"type": "string", "minLength": 1, "maxLength": 500},
             "sources": {"type": "array", "maxItems": 64, "items": index.SOURCE_ID}})
HIT_ID = {"type": "string", "pattern": r"^src_[0-9a-f]{12}@[0-9]{1,15}(/[1-9][0-9]{0,11})?\.\.[0-9]{1,15}(/[1-9][0-9]{0,11})?$"}
INSPECT = obj({"hit": HIT_ID, "source": index.SOURCE_ID, "start": SECONDS, "end": SECONDS})
PARSE = obj({"text": {"type": "string", "minLength": 1, "maxLength": 500}}, ("text",))

# Words in a sentence. Media terms and function words carry no predicate and are never listed as not understood.
ALIASES = {"rire": "laugh", "rires": "laugh", "laughter": "laugh", "lol": "laugh", "mdr": "laugh", "ptdr": "laugh", "haha": "laugh", "hahaha": "laugh"}
NEGATIONS = {"sans", "without", "no", "pas", "not"}
IGNORED = {"de", "du", "des", "le", "la", "les", "un", "une", "l", "d", "et", "en", "a", "au", "aux", "avec", "sur", "dans", "pour", "ou",
           "the", "an", "and", "of", "in", "on", "at", "to", "with", "is", "it", "video", "clip", "clips", "moment", "moments", "scene", "scenes",
           "plan", "plans", "passage", "gameplay", "stream", "twitch", "montage", "qui", "que", "tres", "trop", "plus", "very", "some"} | NEGATIONS
NIGHT = [("label", {"labels": ["night"], "semantic": True}), ("light", {"max": 60, "hard": False, "proxy": "night"})]
DAY = [("light", {"min": 120, "hard": False, "proxy": "day"})]
DRIVING = [("label", {"labels": ["driving"], "semantic": True, "hard": False})]
CAR = [("label", {"labels": ["car"], "semantic": True, "hard": False})]
BLAST = [("label", {"labels": ["explosion"], "semantic": True, "hard": False})]
LAUGH = [("label", {"labels": ["laugh"], "semantic": True, "hard": False})]
ACTION = [("label", {"labels": ["action"], "semantic": True, "hard": False})]
FIGHT = [("label", {"labels": ["fight"], "semantic": True, "hard": False})]
DARK = [("light", {"max": 60, "hard": False, "proxy": "dark"})]
BRIGHT = [("light", {"min": 170, "hard": False, "proxy": "bright"})]
LOUD = [("sound", {"min": -12, "hard": False})]
QUIET = [("sound", {"max": -40, "hard": False})]
FAST = [("shot_length", {"max": 2.0, "hard": False})]
SLOW = [("shot_length", {"min": 4.0, "hard": False})]
STILL = [("flag", {"flags": ["still"], "present": True, "hard": False})]
SHAKY = [("flag", {"flags": ["shaky"], "hard": False})]
SILENT = [("silence", {"present": True, "hard": False})]
TALK = [("speech_density", {"min": 0.5, "hard": False})]
CHATTY = [("speech_density", {"min": 2.0, "hard": False})]
FEW = [("speech_density", {"max": 1.0, "hard": False})]
NONE = [("speech_density", {"max": 0.05, "hard": False})]
MANY = [("speech_density", {"min": 2.0, "hard": False})]
CONCEPTS = {"nuit": NIGHT, "night": NIGHT, "nocturne": NIGHT, "jour": DAY, "day": DAY, "daylight": DAY, "conduite": DRIVING, "conduire": DRIVING,
            "driving": DRIVING, "drive": DRIVING, "voiture": CAR, "car": CAR, "explosion": BLAST, "boum": BLAST, "blast": BLAST, "rire": LAUGH,
            "rires": LAUGH, "laugh": LAUGH, "lol": LAUGH, "mdr": LAUGH, "action": ACTION, "combat": FIGHT, "fight": FIGHT, "sombre": DARK,
            "dark": DARK, "lumineux": BRIGHT, "clair": BRIGHT, "bright": BRIGHT, "fort": LOUD, "forte": LOUD, "loud": LOUD, "bruyant": LOUD,
            "calme": QUIET, "quiet": QUIET, "doux": QUIET, "rapide": FAST, "fast": FAST, "vite": FAST, "lent": SLOW, "slow": SLOW,
            "statique": STILL, "still": STILL, "fixe": STILL, "secousse": SHAKY, "shaky": SHAKY, "tremblant": SHAKY, "silence": SILENT,
            "silencieux": SILENT, "silencieuse": SILENT, "silent": SILENT, "muet": SILENT, "muette": SILENT, "mute": SILENT,
            "paroles": TALK, "parole": TALK, "parler": TALK, "dialogue": TALK, "dialogues": TALK, "speech": TALK, "talk": TALK,
            "talking": TALK, "bavard": CHATTY, "bavarde": CHATTY, "chatty": CHATTY}
PHRASES = {("peu", "de", "paroles"): FEW, ("peu", "de", "parole"): FEW, ("peu", "de", "dialogue"): FEW, ("few", "words"): FEW,
           ("little", "speech"): FEW, ("little", "talking"): FEW, ("sans", "paroles"): NONE, ("sans", "parole"): NONE,
           ("sans", "dialogue"): NONE, ("without", "speech"): NONE, ("no", "speech"): NONE, ("no", "dialogue"): NONE,
           ("beaucoup", "de", "paroles"): MANY, ("lot", "of", "talking"): MANY, ("lots", "of", "talking"): MANY,
           ("lots", "of", "speech"): MANY}


def fold(text):
    """Lower case without accents: 'Conduite de Nuit' and 'conduité de nuit' compare equal."""
    return unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode("ascii").casefold()


def tokens(text):
    return re.findall(r"[a-z0-9]+", fold(text))


def canon(word):
    return ALIASES.get(word, word)


def _negated(words, at):
    before = words[at - 1] if at else ""
    return before in NEGATIONS or (before in ("de", "d", "du", "des") and at >= 2 and words[at - 2] in NEGATIONS)


def check(predicates):
    """Closed, typed predicates with their defaults. Refuses a field that does not apply to its type, and a range that is empty."""
    checked = []
    for number, raw in enumerate(predicates):
        where, kind = f"predicates[{number}] ({raw['type']})", raw["type"]
        extra = sorted(set(raw) - set(COMMON) - set(FIELDS[kind]))
        if extra:
            raise ToolError(f"{where} has fields that do not apply to its type: {', '.join(extra)}.")
        for key in REQUIRED.get(kind, ()):
            if raw.get(key) in (None, []):
                raise ToolError(f"{where} needs {key}.")
        if kind in RANGED and "min" not in raw and "max" not in raw:
            raise ToolError(f"{where} needs min or max.")
        if "min" in raw and "max" in raw and raw["min"] > raw["max"]:
            raise ToolError(f"{where}: min is above max; nothing can match.")
        if kind == "time" and raw["start"] >= raw["end"]:
            raise ToolError(f"{where}: start must be before end.")
        if raw.get("negate") and kind in ("time", "origin"):
            raise ToolError(f"{where} cannot be negated: only label, source and measure predicates can.")
        if kind == "label" and not any(text.strip() for text in raw["labels"]):
            raise ToolError(f"{where} has no label text.")
        if kind == "speech" and not any(tokens(word) for word in raw["words"]):
            raise ToolError(f"{where} has no word to match after reading it.")
        pred = {**raw, "hard": raw.get("hard", True), "negate": raw.get("negate", False)}
        if kind == "label":
            pred.setdefault("semantic", True)
        if kind in ("silence", "flag"):
            pred.setdefault("present", True)
        if kind == "sound":
            pred.setdefault("measure", "rms")
        checked.append(pred)
    return checked


def parse_words(text):
    """(predicates, not understood) for a sentence. Phrases first, then single words; a word that is neither a concept nor a
    function word is listed as not understood, never guessed."""
    words, found, unknown, at = tokens(text), [], [], 0
    while at < len(words):
        size = next((n for n in (3, 2) if tuple(words[at:at + n]) in PHRASES), 0)
        if size:
            found += [{"type": kind, **fields} for kind, fields in PHRASES[tuple(words[at:at + size])]]
            at += size
            continue
        word = words[at]
        if word in CONCEPTS:
            negated = _negated(words, at)
            found += [{"type": kind, **fields, **({"negate": True} if negated else {})} for kind, fields in CONCEPTS[word]]
        elif word not in IGNORED and word not in unknown:
            unknown.append(word)
        at += 1
    seen, unique = set(), []
    for pred in found:
        key = json.dumps(pred, sort_keys=True)
        if key not in seen:
            seen.add(key)
            unique.append(pred)
    return check(unique), unknown[:20]


def parse_text(text):
    """The predicates a sentence means (see parse_words for the words it did not understand)."""
    return parse_words(text)[0]


def hit_id(sid, start, end):
    return f"{sid}@{clocks.text(clocks.exact(start))}..{clocks.text(clocks.exact(end))}"


def _parse_hit(text):
    sid, _, span = text.partition("@")
    first, _, second = span.partition("..")
    return sid, float(clocks.exact(first)), float(clocks.exact(second))


def _lane(rows):
    rows = sorted(rows, key=lambda row: (row["start"], row["end"], row["id"]))
    return rows, [row["start"] for row in rows], max((row["end"] - row["start"] for row in rows), default=0.0)


def _near(lane, start, end):
    """Rows of a lane that overlap [start, end): a bisect bounded by the longest row, not a scan of the whole lane."""
    rows, starts, longest = lane
    return [row for row in rows[bisect.bisect_left(starts, start - longest):bisect.bisect_left(starts, end)] if row["end"] > start]


def _covered(spans, start, end):
    """The share of [start, end) that the spans cover (each instant once)."""
    merged = []
    for a, b in sorted(spans):
        a, b = max(a, start), min(b, end)
        if b <= a:
            continue
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return sum(b - a for a, b in merged) / (end - start) if end > start else 0.0


def _status(pred):
    return "proxy" if pred.get("proxy") else "confirmed"


def _in_range(value, pred):
    return (pred.get("min") is None or value >= pred["min"]) and (pred.get("max") is None or value <= pred["max"])


def _bounds(pred):
    return f"[{pred.get('min', '-inf')}, {pred.get('max', 'inf')}]"


def _unreadable_here(ctx, measure):
    """True when an unreadable interval of the lane for this measure (picture or sound) overlaps the span."""
    return any(row["recipe"].startswith(f"{measure}@") for row in _near(ctx["lanes"]["unreadable"], *ctx["seg"]))


def _shot_of(ctx):
    """(shot, None) or (None, the reason the picture cannot be judged here). A span that no decoded frame or an unreadable
    interval covers is unknown, never a measured shot (C11, the failed decode of C6)."""
    clock = ctx["item"]["clock"]
    if clock is None:
        return None, "source not probed"
    if not clock.get("video"):
        return None, "no picture stream"
    if _unreadable_here(ctx, "picture"):
        return None, "picture unreadable here"
    if ctx["shot"] is None:
        return None, "picture not measured here"
    if not ctx["shot"]["value"].get("frames"):
        return None, "no decoded frame in this shot"
    return ctx["shot"], None


def _audio_gap(ctx):
    clock = ctx["item"]["clock"]
    if clock is None:
        return "source not probed"
    if not clock.get("audio"):
        return "no audio stream: silence is not measured"
    return None


def _measure(field):
    def run(pred, ctx):
        shot, gap = _shot_of(ctx)
        if shot is None:
            return "unknown", None, gap, []
        value = shot["value"].get(field)
        if value is None:
            return "unknown", None, f"{field} not measured for this shot", [shot["id"]]
        ok = _in_range(value, pred)
        return ("yes" if ok else "no"), (_status(pred) if ok else None), f"{field} {value} {'in' if ok else 'outside'} {_bounds(pred)}", [shot["id"]]
    return run


def _shot_length(pred, ctx):
    shot, gap = _shot_of(ctx)
    if shot is None:
        return "unknown", None, gap, []
    length = round(shot["end"] - shot["start"], 3)
    ok = _in_range(length, pred)
    return ("yes" if ok else "no"), (_status(pred) if ok else None), f"shot length {length} s {'in' if ok else 'outside'} {_bounds(pred)}", [shot["id"]]


def _flag(pred, ctx):
    shot, gap = _shot_of(ctx)
    if shot is None:
        return "unknown", None, gap, []
    found = sorted(set(pred["flags"]) & set(shot["value"].get("flags", [])))
    ok = bool(found) == pred["present"]
    return ("yes" if ok else "no"), (_status(pred) if ok else None), f"flags {', '.join(found) or 'none'}", [shot["id"]]


def _sound(pred, ctx):
    gap = _audio_gap(ctx)
    if gap:
        return "unknown", None, gap, []
    if _unreadable_here(ctx, "sound"):
        return "unknown", None, "sound unreadable here", []
    field = "peak_db" if pred["measure"] == "peak" else "rms_db"
    rows = _near(ctx["lanes"]["sound"], *ctx["seg"])
    if any(row["start"] != ctx["seg"][0] or row["end"] != ctx["seg"][1] for row in rows):
        # A block's level is for the whole block: a span inside it (cut by another measure) has no level of its own (search.py:279)
        return "unknown", None, f"span shorter than its {analysis.BLOCK_SECONDS} s sound block: no level for it", [row["id"] for row in rows]
    values = [(row["value"][field], row["id"]) for row in rows if row["value"].get(field) is not None]
    if not values:
        return "unknown", None, "no sound measure here", []
    loudest, row_id = max(values)
    ok = _in_range(loudest, pred)
    return ("yes" if ok else "no"), (_status(pred) if ok else None), f"{field} {loudest} {'in' if ok else 'outside'} {_bounds(pred)}", [row_id]


def _silence(pred, ctx):
    gap = _audio_gap(ctx)
    if gap:
        return "unknown", None, gap, []
    if _unreadable_here(ctx, "sound"):
        return "unknown", None, "sound unreadable here", []
    if not _near(ctx["lanes"]["sound"], *ctx["seg"]):
        return "unknown", None, "no sound measure here", []
    silent = _near(ctx["lanes"]["silence"], *ctx["seg"])
    share = _covered([(row["start"], row["end"]) for row in silent], *ctx["seg"])
    ok = (share >= SILENT_SHARE) == pred["present"]
    return ("yes" if ok else "no"), ("confirmed" if ok else None), f"silent for {share:.0%} of the span", [row["id"] for row in silent]


def _label(pred, ctx):
    rows = _near(ctx["lanes"]["label"], *ctx["seg"])
    if not rows:
        return "unknown", None, "no label observation covers this span", []
    wanted = {index.label_key(text) for text in pred["labels"]}
    matches = [(row, item) for row in rows for item in row["value"].get("labels", []) if index.label_key(item.get("text", "")) in wanted]
    ids = [row["id"] for row in rows]
    if not pred["semantic"]:
        if not matches:
            return "no", None, "tag absent", ids
        viewed_match = any(row["value"].get("viewed") is True and item.get("origin") != "metadata" for row, item in matches)
        return "yes", ("confirmed" if viewed_match else "proxy"), f"tag {matches[0][1]['text']}", [matches[0][0]["id"]]
    seen = [(row, item) for row, item in matches if row["value"].get("viewed") is True and item.get("origin") != "metadata"]
    if seen:
        return "yes", _status(pred), f"viewed label {seen[0][1]['text']}", [seen[0][0]["id"]]
    viewed_other = [row for row in rows if row["value"].get("viewed") is True
                    and not any(index.label_key(item.get("text", "")) in wanted for item in row["value"].get("labels", []))]
    if viewed_other:
        return "no", None, f"viewed evidence without {'/'.join(sorted(wanted))}", [row["id"] for row in viewed_other]
    if matches and all(item.get("origin") == "metadata" for _, item in matches):
        # A file name is a proxy: it never satisfies a hard semantic predicate.
        verdict = "yes" if not pred["hard"] else "unknown"
        return verdict, ("proxy" if verdict == "yes" else None), "label only from the file name, not a view", [matches[0][0]["id"]]
    return "unknown", None, "labelled but not viewed", ids


def _cues(ctx):
    rows = _near(ctx["lanes"]["speech"], *ctx["seg"])
    if not rows:
        return None, "no transcript covers this span"
    if _covered([(row["start"], row["end"]) for row in rows], *ctx["seg"]) < COVERED_SPEECH:
        return None, "transcript does not fully cover this span"
    return rows, None


def _speech(pred, ctx):
    rows, gap = _cues(ctx)
    if rows is None:
        return "unknown", None, gap, []
    wanted = {canon(t) for word in pred["words"] for t in tokens(word)}
    said = [row for row in rows if wanted & {canon(t) for t in tokens(row["value"].get("text", ""))}]
    if not said:
        return "no", None, "transcript has none of the words", [row["id"] for row in rows]
    origin = "proxy" if any(row["origin"] == "inferred" for row in said) else "confirmed"
    return "yes", origin, f"said in cue {said[0]['value'].get('cue')}", [row["id"] for row in said]


def _density(pred, ctx):
    rows, gap = _cues(ctx)
    if rows is None:
        return "unknown", None, gap, []
    a, b = ctx["seg"]
    words = 0.0
    for row in rows:
        length = row["end"] - row["start"]
        if length > 0:
            words += len(tokens(row["value"].get("text", ""))) * max(0.0, min(b, row["end"]) - max(a, row["start"])) / length
    density = words / (b - a)
    ok = _in_range(density, pred)
    origin = "proxy" if any(row["origin"] == "inferred" for row in rows) else "confirmed"
    return ("yes" if ok else "no"), (origin if ok else None), f"{density:.2f} words per second {'in' if ok else 'outside'} {_bounds(pred)}", [row["id"] for row in rows]


EVALUATE = {"label": _label, "motion": _measure("motion"), "light": _measure("luma"), "saturation": _measure("saturation"),
            "shot_length": _shot_length, "flag": _flag, "sound": _sound, "silence": _silence, "speech": _speech, "speech_density": _density}
SCORED = tuple(EVALUATE)


def _judge(scored, ctx):
    """(state, payload) for one span: rejected (a hard predicate is false), unknown (a hard one cannot be judged) or hit."""
    results = []
    for number, pred in enumerate(scored):
        verdict, status, detail, ids = EVALUATE[pred["type"]](pred, ctx)
        if pred["negate"] and verdict != "unknown":
            verdict, status = ("no", None) if verdict == "yes" else ("yes", _status(pred))   # a negated proxy stays a proxy
        results.append((number, pred, verdict, status, detail, ids))
    for _, pred, verdict, _, detail, _ in results:
        if verdict == "no" and pred["hard"]:
            return "rejected", {"reason": f"rejected: {pred['type']}: {detail}"}
    for _, pred, verdict, _, detail, ids in results:
        if verdict == "unknown" and pred["hard"]:
            return "unknown", {"reason": detail, "ids": ids}
    earned, soft_unknown, proxied, why, ids, signature = 0.0, False, False, [], [], []
    for number, pred, verdict, status, detail, found in results:
        signature.append((number, verdict, status))
        if verdict == "yes":
            earned += WEIGHT[status]
            proxied = proxied or status == "proxy"
            why.append(f"{pred['type']}: {detail}")
            ids.extend(found)
        elif verdict == "unknown":
            soft_unknown = True
            why.append(f"{pred['type']}: unknown, {detail}")
    if results and not any(verdict == "yes" for _, _, verdict, _, _, _ in results):
        # A span is a hit only when a predicate answered yes: a soft no or an empty earned score never makes a confirmed match (C11).
        if soft_unknown:
            return "unknown", {"reason": "no predicate answered yes: " + "; ".join(why)[:300], "ids": ids}
        return "rejected", {"reason": "rejected: no predicate answered yes"}
    status = "unknown" if soft_unknown else "proxy" if proxied else "confirmed"
    return "hit", {"score": round(earned / len(results), 4) if results else 1.0, "status": status, "why": why, "ids": ids,
                   "signature": tuple(signature)}


def _filters(predicates, sources):
    found = {"start": 0.0, "end": math.inf, "ids": set(sources) if sources else None, "exclude": set(), "origins": None}
    for pred in predicates:
        if pred["type"] == "time":
            found["start"], found["end"] = max(found["start"], pred["start"]), min(found["end"], pred["end"])
        elif pred["type"] == "source":
            if pred["negate"]:
                found["exclude"] |= set(pred["ids"])
            else:
                found["ids"] = set(pred["ids"]) if found["ids"] is None else found["ids"] & set(pred["ids"])
        elif pred["type"] == "origin":
            found["origins"] = set(pred["origins"]) if found["origins"] is None else found["origins"] & set(pred["origins"])
    if found["start"] >= found["end"]:
        raise ToolError("The time predicates leave no span to search: their intersection is empty.")
    return found


def _hit(group):
    item, payload = group["item"], group["payload"]
    sid, start, end = item["id"], group["start"], group["end"]
    video = (item["clock"] or {}).get("video")
    frame = clocks.snap(start, video["rate"]).frame if video and video.get("rate") and not video.get("variable") else None
    status, ids = payload["status"], list(dict.fromkeys(group["ids"]))
    return {"id": hit_id(sid, start, end), "source": sid, "start": start, "end": end, "frame": frame, "score": payload["score"], "status": status,
            "confidence": "low" if status == "unknown" else "medium" if status == "proxy" else "high",
            "why": payload["why"][:MAX_WHY], "why_total": len(payload["why"]),
            "context": [round(max(0.0, start - CONTEXT), 3), round(min(item["duration"], end + CONTEXT), 3)],
            "observations": ids[:MAX_OBS], "observations_total": len(ids)}


def _search(items, found, scored, filters):
    """Hits and unknown spans of one snapshot. Spans are the cut points of every measure, so each judged span has one answer;
    adjacent spans with the same answer inside one shot join into one hit."""
    by_source = {}
    for row in found:
        if filters["origins"] is None or row["origin"] in filters["origins"]:
            by_source.setdefault(row["source"], {}).setdefault(row["kind"], []).append(row)
    groups, examined = [], Counter()
    rejected = {"spans": 0, "seconds": 0.0, "by_reason": Counter()}   # spans a hard predicate excluded, with why: never silent
    for item in sorted(items, key=lambda entry: entry["id"]):
        sid = item["id"]
        if (filters["ids"] is not None and sid not in filters["ids"]) or sid in filters["exclude"]:
            continue
        examined["sources"] += 1
        if item["duration"] is None:
            examined["not_probed"] += 1
            continue
        lo, hi = max(0.0, filters["start"]), min(item["duration"], filters["end"])
        if hi <= lo:
            examined["outside_window"] += 1
            continue
        kinds = by_source.get(sid, {})
        lanes = {kind: _lane(kinds.get(kind, [])) for kind in KINDS}
        cuts = {lo, hi}
        for rows in kinds.values():
            for row in rows:
                cuts.update(min(max(edge, lo), hi) for edge in (row["start"], row["end"]))
        last, points = None, sorted(cuts)
        for a, b in zip(points, points[1:]):
            examined["segments"] += 1
            mid = (a + b) / 2
            shot = next(iter(_near(lanes["shot"], mid, mid + 1e-9)), None)
            state, payload = _judge(scored, {"seg": (a, b), "lanes": lanes, "shot": shot, "item": item})
            if state == "rejected":
                last = None
                rejected["spans"] += 1
                rejected["seconds"] += b - a
                rejected["by_reason"][payload["reason"]] += b - a
                continue
            key = (state, shot["id"] if shot else None, payload["signature"] if state == "hit" else payload["reason"])
            if last is not None and last["key"] == key and last["end"] == a:
                last["end"] = b
                last["ids"].extend(payload["ids"])
            else:
                last = {"key": key, "state": state, "start": a, "end": b, "payload": payload, "ids": list(payload["ids"]), "item": item}
                groups.append(last)
    hits, unknown = [], {"spans": 0, "seconds": 0.0, "by_reason": Counter()}
    for group in groups:
        if group["state"] == "hit":
            hits.append(_hit(group))
        else:
            length = group["end"] - group["start"]
            unknown["spans"] += 1
            unknown["seconds"] += length
            unknown["by_reason"][group["payload"]["reason"]] += length
    hits.sort(key=lambda hit: (-hit["score"], hit["source"], hit["start"]))
    unknown = {"spans": unknown["spans"], "seconds": round(unknown["seconds"], 3),
               "by_reason": {reason: round(seconds, 3) for reason, seconds in unknown["by_reason"].most_common(8)}}
    rejected = {"spans": rejected["spans"], "seconds": round(rejected["seconds"], 3),
                "by_reason": {reason: round(seconds, 3) for reason, seconds in rejected["by_reason"].most_common(8)}}
    return hits, unknown, {**examined, "spans": len(groups)}, rejected


def _query(call, request):
    if ("predicates" in request) == ("text" in request):
        raise ToolError("query needs predicates (a list) or text (one sentence), and not both.")
    parsed = None
    if "text" in request:
        predicates, unknown_words = parse_words(request["text"])
        parsed = {"predicates": predicates, "not_understood": unknown_words}
        if not predicates:
            raise ToolError(f"No predicate was understood (not understood: {', '.join(unknown_words) or 'nothing'}). Send predicates instead; help lists the fields.")
    else:
        predicates = check(request["predicates"])
    filters = _filters(predicates, request.get("sources"))
    scored = [pred for pred in predicates if pred["type"] in SCORED]
    digest = hashlib.sha256(json.dumps([predicates, request.get("sources")], sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]
    with index.open_index(call.ws) as idx:
        idx.conn.execute("BEGIN")            # one snapshot: no writer can commit between the reads below
        try:
            generation = idx.generation
            items = idx.sources("current")
            found = idx.observations(kinds=list(KINDS))
        finally:
            idx.conn.execute("COMMIT")
    hits, unknown, examined, rejected = _search(items, found, scored, filters)
    page = call.page("hits", hits, f"{generation}.{digest}")
    reply = {**page, "unknown": unknown, "rejected": rejected, "examined": examined, "generation": generation}
    if parsed:
        reply["parsed"] = parsed
    if page["next_cursor"]:
        reply["next"] = "More hits: repeat the same query with the cursor. A changed index refuses the cursor."
    return reply


def _summary(row):
    value, kind = row["value"], row["kind"]
    if kind == "shot":
        keep = {key: value.get(key) for key in ("motion", "luma", "saturation", "flags", "frames")}
    elif kind == "sound":
        keep = {key: value.get(key) for key in ("rms_db", "peak_db")}
    elif kind == "silence":
        keep = {"threshold_db": value.get("threshold_db")}
    elif kind == "label":
        keep = {"labels": [item.get("text") for item in value.get("labels", [])][:16], "viewed": value.get("viewed") is True, "observer": value.get("observer")}
    elif kind == "speech":
        keep = {"text": str(value.get("text", ""))[:300], "source_format": value.get("source_format")}
    else:
        keep = {"reason": value.get("reason")}
    return {"id": row["id"], "kind": kind, "start": row["start"], "end": row["end"], "origin": row["origin"], "confidence": row["confidence"], **keep}


def _inspect(call, request):
    if "hit" in request:
        if {"source", "start", "end"} & request.keys():
            raise ToolError("inspect takes hit, or source with start and end: not both.")
        sid, start, end = _parse_hit(request["hit"])
    else:
        if not {"source", "start", "end"} <= request.keys():
            raise ToolError("inspect needs hit, or source with start and end.")
        sid, start, end = request["source"], float(request["start"]), float(request["end"])
    if end <= start:
        raise ToolError("end must be greater than start.")
    with index.open_index(call.ws) as idx:
        item = idx.source(sid)
        if item is None:
            raise ToolError(f"No source {sid} in this workspace's index: scan its folder first.")
        if item["status"] != "current":
            raise ToolError(f"{sid} is {item['status']}: scan its folder again; nothing is inspected for a changed or missing file.")
        if item["duration"] is None:
            raise ToolError(f"{sid} has no measured clock: run cutbridge_index analyze first.")
        if end > item["duration"] + 1e-6:
            raise ToolError(f"The span ends after the file ({item['duration']} s).")
        rows = idx.observations(source=sid, start=start, end=end)
        coverage = idx.coverage(sid)
    shares = [{"level": row["level"], "kind": row["kind"], "share": round(_covered(row["covered"], start, end), 3)} for row in coverage]
    counts = Counter(row["kind"] for row in rows)
    evidence = next((row["share"] for row in shares if row["level"] == "evidence" and row["kind"] == "label"), 0.0)
    speech = next((row["share"] for row in shares if row["level"] == "semantic" and row["kind"] == "speech"), 0.0)
    clock, path = item["clock"] or {}, item["path"]
    proposed = []
    if evidence < 1.0 and clock.get("video"):
        if end - start <= SHEET_SECONDS:
            proposed.append({"tool": "cutbridge_contact_sheet", "arguments": {"path": path, "start": start, "end": end, "count": 12},
                             "why": "view the span: no viewed label covers all of it"})
        clip = index._clip_arguments(item, start, end)
        if clip:
            proposed.append({"tool": "cutbridge_evidence", "arguments": clip, "why": "a clip a viewer can watch (at most 20 s)"})
    elif not clock.get("video") and clock.get("audio"):
        proposed.append({"tool": "cutbridge_audio_levels", "arguments": {"path": path, "start": start, "end": end},
                         "why": "measure the sound in a span with no picture"})
    not_verified = []
    if not clock.get("audio"):
        not_verified.append("no audio stream: silence is not measured here")
    if counts["label"] == 0:
        not_verified.append("no label observation: what is on screen is not described")
    if evidence < 1.0:
        not_verified.append(f"viewed evidence covers {evidence:.0%} of the span")
    if speech < 1.0:
        not_verified.append(f"transcript covers {speech:.0%} of the span")
    return {"hit": hit_id(sid, start, end), "source": sid, "path": path, "start": start, "end": end, "duration": item["duration"],
            "video": clock.get("video") and {"rate": clock["video"].get("rate"), "variable": clock["video"].get("variable")},
            "audio_streams": len(clock.get("audio") or []), "coverage": shares, "counts": dict(counts),
            "observations": [_summary(row) for row in rows[:20]], "observations_total": len(rows), "proposed": proposed,
            "not_verified": not_verified, "next": "Proposals are not run: each writes files on this disk when called."}


def _parse(call, request):
    predicates, unknown_words = parse_words(request["text"])
    return {"predicates": predicates, "not_understood": unknown_words,
            "next": "Send these predicates to query (a hard semantic label needs viewed evidence)." if predicates else "Nothing was understood: send predicates to query."}


ACTIONS = {
    "query": Action(_query, QUERY,
                    "Find spans in the indexed sources by predicates or one sentence: scored hits with reasons, status and context; unknown spans counted.",
                    access="read", pages="hits",
                    example={"predicates": [{"type": "label", "labels": ["night"]}, {"type": "speech_density", "max": 1.0, "hard": False}]},
                    conditions=("Predicates or text, not both.", "A hard label is confirmed only by viewed evidence; a file name is a proxy.",
                                "A span without a measure is unknown, never silence or zero.", "The cursor is bound to this query and the index generation.")),
    "parse": Action(_parse, PARSE, "Turn one French or English sentence into inspectable predicates and list the words not understood.",
                    access="read", workspace=False, example={"text": "conduite de nuit avec peu de paroles"},
                    conditions=("Words not understood are listed, never guessed.",)),
    "inspect": Action(_inspect, INSPECT, "Facts, coverage, observations and proposed evidence calls for one span (a hit id or source with start and end).",
                      access="read", example={"source": "src_0123456789ab", "start": 12.5, "end": 14.0},
                      conditions=("Proposals are not run.", "A changed or missing source is refused.")),
}
