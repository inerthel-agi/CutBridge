"""Brief (lot B): a draft from text that stores nothing, rules for stored briefs, the constraint ledger, the questions worth asking, mode
gates, budgets, and the seal and amendment of an agreed brief. Reads change nothing. See records/brief.py and docs/editorial-tools.md.
Text in a request is data: it is quoted and measured, never run.
"""

import hashlib
import json
import re
from fractions import Fraction

from . import direction, preferences
from .bridge import media_transfer
from .editorial import Action
from .records import brief as rb
from .records.common import ID, REVISION, TOKEN, strings
from .schemas import TEXT, ToolError, obj

DECISIONS = ("view", "selects", "structure", "effects", "revision", "variant_choice", "repair", "protected_change", "export", "overwrite", "transfer")
MODES = ("guided", "collaborative", "autonomous")
# Per decision, one rule per mode: "may" proceeds on the brief, "delegated" only under a user delegation of that decision, "needs" waits for the person.
GATE = {"view": ("needs", "may", "delegated"), "selects": ("needs", "may", "delegated"), "structure": ("needs", "may", "delegated"),
        "effects": ("needs", "may", "delegated"), "revision": ("needs", "needs", "needs"), "variant_choice": ("needs", "needs", "needs"),
        "repair": ("needs", "needs", "delegated"), "protected_change": ("needs", "needs", "needs"), "export": ("needs", "needs", "needs"),
        "overwrite": ("needs", "needs", "needs"), "transfer": ("needs", "needs", "needs")}
VIEWS = ("view", "transfer")   # media reaching the model: refused when the viewing permission is none; other decisions proceed on measurements
SPEND_KINDS = {"direction": "directions", "sketch": "sketches", "iteration": "iterations", "alternative": "alternatives", "unsolicited": "unsolicited"}
SCALARS = ("mode", "request", "title", "genre", "series", "audience", "references", "constraints", "budget")   # media_transfer is the server's copy
COLLECTIONS = {"statements": lambda item: item["topic"], "answers": lambda item: item["question"],   # unknowns are questions, not content
               "deliveries": lambda item: "deliveries", "delegations": lambda item: item["what"]}
DELIVERY_TOPIC = {"duration_seconds": "duration", "tolerance_seconds": "duration", "aspect": "aspect", "width": "resolution", "height": "resolution",
                  "rate": "frame_rate"}
ORDER = ("irreversible", "rights", "selection", "timing")
TIMING = ("duration", "duration_min", "frame_rate", "resolution")   # statements that are not a moment the edit must contain
MAX_SECONDS = 86400
EFFECT = {"duration": "timing", "aspect": "timing", "frame_rate": "timing", "feasibility": "timing", "music_rights": "rights",
          "media_permission": "rights", "export": "irreversible", "overwrite": "irreversible", "transfer": "irreversible"}
CONSEQUENCE = {"irreversible": "Controls export, overwrite or transfer. Never assumed; the answer is the person's.",
               "rights": "Decides whether material may enter the edit at all. No default authorizes it.",
               "selection": "Changes which moments are ranked first and what is shortlisted.",
               "timing": "Sets the frame budget and the length of each sequence; a later change reopens dependent decisions."}
DEFAULT = {"duration": "plan a 60 s preview cut (reversible, not an authorization)", "aspect": "one 16:9 delivery; add others later",
           "frame_rate": "source rate, no conversion", "genre": "no genre: generic ranking", "mode": "guided (the most restrictive)",
           "audience": "not assumed", "required_moments": "none required: candidates stay suggestions",
           "reference_traits": "no trait transferred", "music_rights": "music excluded until rights are declared"}
OPTIONS = {"duration": [{"answer": "a number of seconds", "consequence": "sets the frame budget"},
                        {"answer": "no target", "consequence": "budget stays open; story checks cannot run"}],
           "music_rights": [{"answer": "own or licensed music", "consequence": "music may enter the edit"},
                            {"answer": "unknown or unlicensed", "consequence": "music is excluded"}],
           "aspect": [{"answer": "a list of formats", "consequence": "one delivery per format, each planned separately"}]}
TOPIC_WORDS = (("music", r"musi[cq]|soundtrack|bande son|\bson\b"), ("spoiler", r"spoil"), ("subtitle", r"sous.titre|subtitle|caption"),
               ("language", r"langue|language|anglais|english|francais|french"), ("face", r"visage|face|webcam"), ("logo", r"logo"),
               ("swearing", r"gros mots|juron|swear|profan|curse"), ("hook", r"hook|accroche"))
GENRE_WORDS = (("gaming", r"gaming|gameplay|let'?s play|jeux? video|speedrun"), ("trailer", r"trailer|bande.annonce|teaser"),
               ("vlog", r"\bvlog"), ("short", r"\bshorts?\b"), ("interview", r"interview|entretien|podcast"),
               ("cinematic", r"cinematic|cinematiq|cinematograph|\bfilm\b"))
NUMBER_WORDS = {"un": 1, "une": 1, "a": 1, "deux": 2, "trois": 3, "quatre": 4, "cinq": 5, "six": 6, "sept": 7, "huit": 8, "neuf": 9, "dix": 10,
                "onze": 11, "douze": 12, "quinze": 15, "vingt": 20, "trente": 30, "quarante": 40, "cinquante": 50, "soixante": 60, "one": 1,
                "two": 2, "three": 3, "five": 5, "ten": 10, "fifteen": 15, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60}
NUMBER_WORDS.update({"treize": 13, "quatorze": 14, "seize": 16, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "sixteen": 16, "seventeen": 17, "eighteen": 18,
                     "nineteen": 19, "seventy": 70, "eighty": 80, "ninety": 90, "quatre-vingt": 80, "quatre-vingts": 80})
_FR, _EN = ("un", "deux", "trois", "quatre", "cinq", "six", "sept", "huit", "neuf"), ("one", "two", "three", "four", "five", "six", "seven", "eight", "nine")
NUMBER_WORDS.update({word: value for value, word in enumerate(_EN, 1)})
NUMBER_WORDS.update({f"dix-{_FR[n - 1]}": 10 + n for n in (7, 8, 9)})
for _ten in ("vingt", "trente", "quarante", "cinquante", "soixante", "quatre-vingt"):   # "vingt-cinq", "vingt et un", "soixante-dix", "soixante-douze"
    _base = NUMBER_WORDS[_ten]
    NUMBER_WORDS.update({f"{_ten}-{word}": _base + value for value, word in enumerate(_FR, 1)})
    NUMBER_WORDS[f"{_ten} et un"] = _base + 1
    if _ten in ("soixante", "quatre-vingt"):
        NUMBER_WORDS.update({f"{_ten}-{word}": _base + value for word, value in list(NUMBER_WORDS.items()) if 10 <= value <= 19 and " " not in word and word not in _EN
                             and not word.endswith("teen") and word not in ("ten", "eleven", "twelve")})
for _ten in ("twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"):
    NUMBER_WORDS.update({f"{_ten}{joint}{word}": NUMBER_WORDS[_ten] + value for joint in "- " for value, word in enumerate(_EN, 1)})
NUM = r"(?:\d+(?:[.,]\d+)?|" + "|".join(sorted(NUMBER_WORDS, key=len, reverse=True)) + ")"
NUM_SECONDS = r"(?:\d+(?:[.,]\d+)?(?:e\d+)?|" + "|".join(sorted((word for word in NUMBER_WORDS if word != "a"), key=len, reverse=True)) + ")"   # "1e9 secondes" is read, then refused as absurd, never dropped
MINUTES = re.compile(rf"(?<![\w.,:])(?P<n>{NUM})\s*(?:minutes?|min|mn)(?!\w)", re.I)
# An interval: "entre 30 et 45 secondes", "30-45 s", "de 15 à 30 s". The lower bound takes no unit, so "45 s et 90 s" stays two durations.
RANGE = re.compile(rf"(?<![\w.,:])(?P<a>{NUM_SECONDS})\s*(?:-|–|à|a|to|et|and)\s*(?P<b>{NUM_SECONDS})\s*(?P<unit>minutes?|min|mn|secondes?|seconds?|secs?|s)(?!\w)", re.I)
UNIT = r"minutes?|min|mn|secondes?|seconds?|secs?|s"
RANGE_UNIT = re.compile(rf"(?<![\w.,:])(?P<a>{NUM_SECONDS})\s*(?P<ua>{UNIT})(?!\w)\s*(?:-|–|à|to)\s*(?P<b>{NUM_SECONDS})\s*(?P<unit>{UNIT})(?!\w)", re.I)   # "de 3 min à 5 min"
MOMENT = re.compile(r"(?:à|\bat|\bvers|\bfrom|@|partir\s+de|starts?\s+at|starting\s+at)\s*$", re.I)   # a place in the film, not a length
FLOOR = re.compile(r"(?:(?<!pas\s)plus\s+de|(?<!no\s)(?<!not\s)more\s+than|au\s+moins|at\s+least|pas\s+moins\s+(?:de|que)|no\s+less\s+than|not\s+less\s+than|minimum|minimal\w*)\s*$", re.I)
KEEP = re.compile(r"\b(?:garder|garde[rzs]?|keep|include|inclure|inclus|conserv\w*)\b[^,;:.!?]*$", re.I)   # material to keep, not the runtime
CLAUSE = re.compile(r"(?:[^.;!?\n,]|(?<=\d)[.,](?=\d))+")   # statements are read per clause: "pas de spoilers, il faut le hook" is two
HALF = re.compile(r"\s*(?:et\s+demie?|and\s+a\s+half)(?!\w)", re.I)
TAIL = re.compile(rf"\s*(?:et\s+|and\s+)?(?P<n>{NUM_SECONDS})(?![\w:/]|[.,]\d)(?P<unit>\s*(?:secondes?|seconds?|secs?|s)(?!\w))?", re.I)
FORMAT_AFTER = re.compile(r"\s*(?:fps|ips|i/s|images?|k|p|x)(?!\w)", re.I)
HOURS = re.compile(r"(?<![\w.,:])\d+(?:[.,]\d+)?\s*(?:h|heures?|hours?)(?:\s*(?:et\s+|and\s+)?\d{1,2}(?:\s*(?:minutes?|min|mn|m))?)?(?!\w)", re.I)   # "1h30": a length the draft does not read, but says so
NEGATIVE = re.compile(r"(?:^|[^\w.,:)])[-−]$")   # a minus on a length: "-45 s" is refused, not read as 45; "Trailer - 45 s" is a dash
SINGLE_FILE = re.compile(r"fichier unique|un seul fichier|seul fichier|single file|one file|une seule video|seule video")
MINUTE_NEXT = re.compile(r"\s*(?:minutes?|min|mn)(?!\w)", re.I)   # "3 min et 5 min": the 5 is minutes, not seconds
SECONDS = re.compile(rf"(?<![\w.,:])(?P<n>{NUM_SECONDS})[\s-]*(?:secondes?|seconds?|secs?|s)(?!\w)", re.I)
CLOCK = re.compile(r"(?<![\w.,:])(?P<m>\d{1,2}):(?P<s>\d{2})(?![\w:])")
RATE = re.compile(r"(?<![\w.,])(?P<r>\d{2}(?:[.,]\d{1,3})?)\s*(?:fps|ips|i/s|images?\s*(?:par|/)\s*s(?:econde)?s?)(?!\w)", re.I)
SIZE = re.compile(r"(?<!\d)(?P<w>\d{3,5})\s*[x×]\s*(?P<h>\d{3,5})(?!\d)", re.I)
HEIGHT = re.compile(r"(?<![\d.])(?P<h>2160|1440|1080|720|576|480|360)p(?P<fps>\d{2}(?:[.,]\d{1,3})?)?(?![^\W\d_])|(?P<uhd>\b4\s*k\b|\buhd\b)", re.I)   # 1080p60: height and rate
SENTENCE = re.compile(r"(?:[^.;!?\n]|(?<=\d)\.(?=\d))+")
ASPECTS = ((re.compile(r"(?<![\d.,])9\s*:\s*16(?!\d)|\bvertical(?:e|es|aux)?\b|\bportrait\b|\btiktok\b", re.I), "9:16"),
           (re.compile(r"(?<![\d.,])16\s*:\s*9(?!\d)|\bhorizontal(?:e|es|aux)?\b|\bpaysage\b|\blandscape\b", re.I), "16:9"),
           (re.compile(r"(?<![\d.,])1\s*:\s*1(?!\d)|\bcarr[eé]e?s?\b|\bsquare\b", re.I), "1:1"),
           (re.compile(r"(?<![\d.,])4\s*:\s*5(?!\d)", re.I), "4:5"),
           (re.compile(r"(?<![\d.,])2[.,]39\s*:\s*1(?!\d)|\bcinemascope\b", re.I), "2.39:1"))
FORBID = re.compile(r"\b(?:pas\s+de|pas\s+d['’]|sans|ne\s+pas|jamais|interdit\w*|[eé]viter|no|not|never|avoid|without|must\s+not|do\s+not|"
                    r"don['’]t|forbidden)\b", re.I)
# "musique non libre", "pas libre de droits": music that is not cleared, so it is excluded until rights are declared.
NOT_FREE = re.compile(r"\b(?:non|pas|not|n['’]est\s+pas|isn['’]t)\s+(?:\w+\s+){0,2}?(?:libres?|free|royalty[\s-]?free|licen[cs]ed|sous\s+licence|autoris\w*)(?!\w)", re.I)
MUST =re.compile(r"\b(?:il\s+faut|faut|doit|doivent|obligatoire\w*|absolument|imp[eé]rativement|must|need\s+to|needs\s+to|required|"
                  r"mandatory|have\s+to|has\s+to|include\w*|inclure|garder|garde[rzs]?|conserv\w*|keep)\b", re.I)
SHOULD = re.compile(r"\b(?:id[eé]alement|si\s+possible|de\s+pr[eé]f[eé]rence|should|ideally|preferably)\b", re.I)
MAY = re.compile(r"\b(?:peut|peuvent|pourrait|optionnel\w*|facultatif\w*|bonus|may|might|optional|could)\b", re.I)
APPROX = re.compile(r"(?:environ|about|around|approx\w*|roughly|\bvers|~)\s*$")
CAP = re.compile(r"(?:\bmax\w*|au plus|moins de|moins que|sous|under|less than|up to|jusqu\w*|no more than|pas plus de)\s*$")
CONTEXT = obj({"project": TEXT, "series": TEXT, "genre": TEXT, "sequence": TEXT, "effect": TEXT})
DECLARED = {"project_token": TOKEN, "expected_revision": REVISION}
KNOWN_DRAFT = ("title", "genre", "series", "audience", "mode", "references", "constraints", "deliveries")


def _number(token):
    token = token.lower()
    return float(token.replace(",", ".")) if token[:1].isdigit() else float(NUMBER_WORDS[token])


def _num(value):
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _slug(aspect):
    return re.sub(r"[^0-9]+", "_", aspect).strip("_")


def _rate(token):
    value = float(token.replace(",", "."))
    for known, rate in ((23.976, "24000/1001"), (29.97, "30000/1001"), (59.94, "60000/1001")):
        if abs(value - known) < 0.01:
            return rate
    fraction = Fraction(value).limit_denominator(1001)
    return f"{fraction.numerator}/{fraction.denominator}"


def _topic(sentence):
    folded = direction.fold(sentence)
    for name, pattern in TOPIC_WORDS:
        if re.search(pattern, folded):
            return name
    return "req_" + hashlib.sha1(sentence.encode("utf-8")).hexdigest()[:8]


def _music_wish(item):
    """A music statement that wants music, or says it is not cleared: the rights question follows it. A plain "no music" does not."""
    return item["topic"] == "music" and (not item.get("forbids") or NOT_FREE.search(item.get("text", "")) is not None)


def _bounded(seconds):
    """A length a short edit can have: None beyond 24 h, and for a number too long to be finite (it would not be valid JSON)."""
    return seconds if seconds is not None and seconds <= MAX_SECONDS else None


def _durations(text):
    """Durations in the text, in order and without overlap: {start, end, text, seconds (None when out of range), floor (lower bound of an
    interval or None), topic (duration, duration_min or keep), strength}. A place in the film ("à 1:32") is no duration."""
    spans, hours = [], [m.span() for m in HOURS.finditer(text)]   # (start, end, seconds, floor)
    for m in [*RANGE.finditer(text), *RANGE_UNIT.finditer(text)]:
        if text[m.start("a"):m.end("b")].lower() in NUMBER_WORDS:   # "vingt-cinq secondes" is one number, not twenty to five
            continue
        low = _number(m["a"]) * (60 if (m.groupdict().get("ua") or m["unit"])[0] in "mM" else 1)
        high = _number(m["b"]) * (60 if m["unit"][0] in "mM" else 1)
        spans.append((m.start(), m.end(), high if low <= high else None, low))
    for m in MINUTES.finditer(text):
        minutes, end, seconds = _number(m["n"]), m.end(), 0.0
        half = HALF.match(text, end)
        tail = None if half else TAIL.match(text, end)
        if half:
            seconds, end = 30.0, half.end()
        elif tail and (tail["unit"] or not FORMAT_AFTER.match(text, tail.end())) and not MINUTE_NEXT.match(text, tail.end()):
            seconds, end = _number(tail["n"]), tail.end()
        spans.append((m.start(), end, minutes * 60 + seconds if seconds < 60 else None, None))
    spans += [(m.start(), m.end(), _number(m["n"]), None) for m in SECONDS.finditer(text)]
    spans += [(m.start(), m.end(), int(m["m"]) * 60 + int(m["s"]) if int(m["s"]) < 60 else None, None)
              for m in CLOCK.finditer(text) if m.group(0) != "9:16"]
    kept, last = [], 0
    for start, end, seconds, floor in sorted(spans, key=lambda row: (row[0], -row[1])):
        if start < last or MOMENT.search(text[max(0, start - 24):start]) or any(a < end and start < b for a, b in hours):
            continue   # "1 h 30 min" is not 30 minutes: the whole length is flagged as unread
        last = end
        before = text[max(0, start - 60):start]
        prefix = direction.fold(text[max(0, start - 30):start]).rstrip()
        if NEGATIVE.search(text[max(0, start - 3):start]):
            seconds = None
        # "keep it under 60 s" caps the runtime: a cap word after the keep verb makes it a duration
        topic = "keep" if KEEP.search(before) and not CAP.search(prefix) else "duration_min" if floor is None and FLOOR.search(before) else "duration"
        kept.append({"start": start, "end": end, "text": text[start:end], "seconds": _bounded(seconds), "floor": _bounded(floor), "topic": topic,
                     "strength": "must" if CAP.search(prefix) or not APPROX.search(prefix) else "should", "cap": bool(CAP.search(prefix))})
    return kept


def _problems(doc):
    """Impossible or incompatible facts in a brief: (code, where, why). The store refuses them; a draft reports them."""
    found, request, deliveries = [], doc.get("request"), doc.get("deliveries", [])
    names = [item["name"] for item in deliveries]
    for name in sorted({name for name in names if names.count(name) > 1}):
        found.append(("duplicate_delivery", f"deliveries[{name}]", "two deliveries have one name"))
    must = {}
    for index, item in enumerate(doc.get("statements", [])):
        where = f"statements[{index}]"
        if "span" in item:
            span = item["span"]
            if not isinstance(request, str) or not 0 <= span["start"] < span["end"] <= len(request) or request[span["start"]:span["end"]] != item.get("quote"):
                found.append(("span_mismatch", where, "its span does not hold its quote in request"))
        if "delivery" in item and item["delivery"] not in names:
            found.append(("unknown_delivery", where, f"delivery {item['delivery']} is not declared"))
        value = _num(item.get("value"))
        if "value" in item and value is None and not (isinstance(item["value"], str) and 0 < len(item["value"]) <= 256):
            found.append(("bad_value", where, "value must be a finite number or text of 256 characters at most"))
        if item["topic"] == "duration" and value is not None:
            if value <= 0:
                found.append(("zero_duration", where, "a duration must be positive"))
            elif item["strength"] == "must" and not item.get("forbids"):
                must.setdefault(item.get("delivery"), set()).add(value)
    for index, item in enumerate(deliveries):
        where = f"deliveries[{index}]"
        if "duration_seconds" in item:
            if item["duration_seconds"] <= 0:
                found.append(("zero_duration", where, "a duration must be positive"))
            else:
                must.setdefault(item["name"], set()).add(float(item["duration_seconds"]))
        if "width" in item and "height" in item:
            width, height = (float(part) for part in item["aspect"].split(":"))
            if abs((item["width"] / item["height"]) / (width / height) - 1) > 0.01:
                found.append(("aspect_contradicts_size", where, f"{item['width']}x{item['height']} is not {item['aspect']}"))
    for key in names or [None]:
        values = must.get(key, set()) | must.get(None, set()) if key else must.get(None, set())
        if len(values) > 1:
            found.append(("two_mandatory_durations", f"delivery {key}" if key else "brief",
                          f"mandatory durations {sorted(values)} apply to one delivery: keep one as must, mark the other should, or give each its own delivery"))
    if len(names) > 1 and isinstance(request, str) and SINGLE_FILE.search(direction.fold(request)):
        found.append(("single_file_formats", "deliveries", f"one file is asked in {len(names)} formats ({', '.join(names)}): give each format its own file, or drop one"))
    answered = [item["question"] for item in doc.get("answers", [])]
    for question in sorted({name for name in answered if answered.count(name) > 1}):
        found.append(("duplicate_answer", f"answers[{question}]", "one question is answered twice"))
    return found


def draft_brief(text, known=None):
    """A brief v2 draft from text: what the words state, with character spans; unknowns for what they do not. Returns (document, flags)."""
    known, flags, statements = known or {}, [], []
    sentences = []
    for m in SENTENCE.finditer(text):
        start, end = m.start(), m.end()
        while start < end and text[start].isspace():
            start += 1
        while end > start and text[end - 1].isspace():
            end -= 1
        if end > start:
            sentences.append((start, end))

    def sentence_of(position):
        return next((index for index, (start, end) in enumerate(sentences) if start <= position < end), None)

    hits = sorted((m.start(), m.end(), aspect) for pattern, aspect in ASPECTS for m in pattern.finditer(text))

    def delivery_at(position):
        index = sentence_of(position)
        if index is None:
            return None
        start, end = sentences[index]
        named = {aspect for pos, _, aspect in hits if start <= pos < end}
        return _slug(named.pop()) if len(named) == 1 else None

    deliveries = [{"name": _slug(aspect), "aspect": aspect} for aspect in dict.fromkeys(aspect for _, _, aspect in hits)]
    by_name = {item["name"]: item for item in deliveries}
    facts = _durations(text)
    for m in HOURS.finditer(text):
        flags.append({"code": "unread_duration", "where": "text", "why": f"'{m.group(0)}' is a length in hours: the draft does not read it; write it in seconds or minutes"})
    exact = any(fact["topic"] == "duration" and not fact["cap"] and fact["seconds"] is not None for fact in facts)
    for fact in facts:
        if fact["seconds"] is None:
            flags.append({"code": "invalid_duration", "where": "text", "why": f"'{fact['text']}' is not a usable duration (a length from 0 to 24 h; "
                                                                                "minutes and seconds below 60; an interval must rise; no minus sign)"})
            continue
        if fact["cap"] and fact["topic"] == "duration" and exact:   # "45 s, pas plus de 30 s": the bound is not a mandatory exact 30
            flags.append({"code": "bound_not_read", "where": "text", "why": f"'{fact['text']}' is an upper bound beside another duration: "
                                                                             "it is not recorded as a duration; say whether it is a limit"})
            continue
        pairs = [(fact["topic"], fact["seconds"])] + ([("duration_min", fact["floor"])] if fact["floor"] is not None else [])
        for topic, value in pairs:
            item = {"text": fact["text"], "topic": topic, "strength": fact["strength"], "origin": "quoted", "quote": fact["text"],
                    "value": value, "span": {"start": fact["start"], "end": fact["end"]}}
            if delivery_at(fact["start"]):
                item["delivery"] = delivery_at(fact["start"])
            statements.append(item)
    for m in RATE.finditer(text):
        name, span = delivery_at(m.start()), {"start": m.start(), "end": m.end()}
        if name and "rate" not in by_name[name]:
            by_name[name]["rate"] = _rate(m["r"])
        else:
            statements.append({"text": m.group(0), "topic": "frame_rate", "strength": "must", "origin": "quoted", "quote": m.group(0),
                               "value": _rate(m["r"]), "span": span})
    for m in SIZE.finditer(text):
        name = delivery_at(m.start())
        if name:
            by_name[name].setdefault("width", int(m["w"]))
            by_name[name].setdefault("height", int(m["h"]))
        else:
            statements.append({"text": m.group(0), "topic": "resolution", "strength": "must", "origin": "quoted", "quote": m.group(0),
                               "value": f"{m['w']}x{m['h']}", "span": {"start": m.start(), "end": m.end()}})
    for m in HEIGHT.finditer(text):
        name, height = delivery_at(m.start()), int(m["h"]) if m["h"] else 2160
        if name:
            by_name[name].setdefault("height", height)
        else:
            statements.append({"text": m.group(0), "topic": "resolution", "strength": "must", "origin": "quoted", "quote": m.group(0),
                               "value": f"{height}p", "span": {"start": m.start(), "end": m.end()}})
        if m["fps"]:
            if name:
                by_name[name].setdefault("rate", _rate(m["fps"]))
            else:
                statements.append({"text": m.group(0), "topic": "frame_rate", "strength": "must", "origin": "quoted", "quote": m.group(0),
                                   "value": _rate(m["fps"]), "span": {"start": m.start(), "end": m.end()}})
    clauses = []
    for m in CLAUSE.finditer(text):
        start, end = m.start(), m.end()
        while start < end and text[start].isspace():
            start += 1
        while end > start and text[end - 1].isspace():
            end -= 1
        if end > start:
            clauses.append((start, end))
    for start, end in clauses:
        raw = text[start:end]
        if FORBID.search(raw):
            strength, forbids = "must", True
        elif NOT_FREE.search(raw):
            strength, forbids = "must", True
        elif MUST.search(raw):
            strength, forbids = "must", False
        elif SHOULD.search(raw):
            strength, forbids = "should", False
        elif MAY.search(raw):
            strength, forbids = "may", False
        else:
            continue
        item = {"text": raw, "topic": _topic(raw), "strength": strength, "origin": "quoted", "quote": raw, "span": {"start": start, "end": end}}
        if forbids:
            item["forbids"] = True
        statements.append(item)
    if len(statements) > 128:
        flags.append({"code": "too_many_statements", "where": "statements", "why": f"{len(statements)} statements; the first 128 are kept"})
        statements = statements[:128]
    # A music wish that became no statement ("musique douce") still raises the rights question.
    music_wish = any(_music_wish(item) for item in statements) or any(_topic(text[s:e]) == "music" and not FORBID.search(text[s:e]) for s, e in clauses)
    genres =[name for name, pattern in GENRE_WORDS if re.search(pattern, direction.fold(text))]
    deliveries = known.get("deliveries", deliveries)
    names = {item["name"] for item in deliveries}
    for item in statements:
        if "delivery" in item and item["delivery"] not in names:
            del item["delivery"]
    doc = {"cutbridge_doc": {"type": "brief", "version": 2}, "request": text}
    doc.update({key: known[key] for key in ("title", "series", "audience", "mode", "constraints", "references") if key in known})
    genre = known.get("genre") or (genres[0] if len(genres) == 1 else None)
    if genre:
        doc["genre"] = genre
    if deliveries:
        doc["deliveries"] = deliveries
    if statements:
        doc["statements"] = statements
    timed = any(item["topic"] == "duration" for item in statements) or any("duration_seconds" in item for item in deliveries)
    unknowns = []

    def ask(topic, question, why):
        unknowns.append({"topic": topic, "question": question, "why": why})
    if not timed:
        ask("duration", "What target runtime, in seconds?", "Every sequence's frame budget depends on it.")
    if not deliveries:
        ask("aspect", "Which formats are needed (9:16, 16:9, 1:1, 4:5, 2.39:1)?", "Crop, frame size and safe areas depend on it.")
    if "genre" not in doc:
        ask("genre", "What kind of edit is this (gaming, trailer, vlog, short, interview, cinematic)?",
            "Ranking weights depend on the genre." + (f" Several are named: {', '.join(genres)}." if len(genres) > 1 else ""))
    if "mode" not in doc:
        ask("mode", "Which creative mode: guided, collaborative or autonomous?", "It decides which choices wait for you.")
    if "audience" not in doc:
        ask("audience", "Who is the audience?", "Pacing and tone depend on it.")
    if music_wish:
        ask("music_rights", "Are you allowed to use the music (own, licensed, or unknown)?", "Rights decide whether music can enter the edit.")
    if not any(item["strength"] == "must" and not item.get("forbids") and item["topic"] not in TIMING
               for item in statements):
        ask("required_moments", "Which moments must be in the edit?", "Selection needs mandatory anchors; none is stated.")
    if unknowns:
        doc["unknowns"] = unknowns
    flags += [{"code": code, "where": where, "why": why} for code, where, why in _problems(doc)]
    return doc, flags


def rules(document):
    """Refuses a brief whose facts are impossible or incompatible, or whose span does not hold its quote; checks statement sources on disk."""
    for item in document.get("statements", []):
        if "source" in item:
            direction._check_identity(item["source"], "arguments.document.statements")
    found = _problems(document)
    if found:
        raise ToolError("arguments.document refused: " + "; ".join(f"{where}: {why} ({code})" for code, where, why in found) + ". Nothing was stored.")


def _key(topic, delivery=None):
    return f"{topic}_at_{delivery}" if delivery else topic


def _canon(value):
    return json.dumps(_num(value) if _num(value) is not None else value, sort_keys=True, ensure_ascii=False)


def _tier(item):
    if item["origin"] == "quoted":
        return 2 if item["strength"] == "must" else 3
    return 6 if item["origin"] == "preference" else 4


def _memory_tier(row):
    if row.get("rank") in ("sequence", "effect", "project") or row.get("kind") == "exception":
        return 5
    return 6 if row.get("rank") in ("series", "genre") else 7


def _answer_value(question, text):
    if question.split("_at_")[0] == "duration":
        seconds = [fact["seconds"] for fact in _durations(text) if fact["seconds"] is not None]
        if seconds:
            return seconds[0]
        if re.fullmatch(r"\s*\d+(?:[.,]\d+)?\s*", text):
            return float(text.replace(",", "."))
    return direction.fold(text).strip()


def _newest(ws):
    """(id, document) of the newest brief that nothing supersedes, or (None, None). A newest brief changed outside CutBridge or unreadable
    is refused: an older brief must never answer for it (its budget and questions would be wrong)."""
    live = sorted((pair for pair in ws.index().items() if pair[1].get("type") == "brief" and "superseded_by" not in pair[1]),
                  key=lambda pair: -(pair[1].get("seq") or 0))
    if not live:
        return None, None
    doc_id, info = live[0]
    document, modified = ws.read(doc_id, info)
    if document is None or modified:
        raise ToolError(f"Brief {doc_id} was changed outside CutBridge or is unreadable, so it cannot be used. Read it with cutbridge_direction get.")
    return doc_id, document


def _brief_of(call, brief_id=None):
    if brief_id is None:
        brief_id, document = _newest(call.ws)
        if brief_id is None:
            raise ToolError("No brief in this workspace yet: store one first (action store).")
        return brief_id, document
    document, _ = call.document(brief_id, "brief")
    return brief_id, document


def _answers(call, brief_id, document):
    """question -> the newest answer, in this brief or in the briefs it supersedes: an answered question is never asked again."""
    found, current, current_id, seen = {}, document, brief_id, set()
    while True:
        for item in current.get("answers", []):
            found.setdefault(item["question"], {"text": item["text"], "by": item["by"], "source": current_id})
        previous = current.get("supersedes")
        if not previous or previous in seen:
            return found
        seen.add(previous)
        current, _ = call.document(previous, "brief")
        current_id = previous


def _material(ws):
    documents, items, sources = 0, 0, set()
    for doc_id, info in ws.index().items():
        if info.get("type") != "material" or "superseded_by" in info:
            continue
        document, modified = ws.read(doc_id, info)
        if document is None or modified:
            continue
        documents += 1
        items += len(document.get("items", []))
        sources |= {item["source"]["path"] for item in document.get("items", []) if "source" in item}
    return {"documents": documents, "items": items, "sources": len(sources)}


def _resolve_rows(rows):
    """One entry per topic. The best tier wins; equally authoritative values that differ stay unresolved, never picked."""
    by_topic = {}
    for row in rows:
        by_topic.setdefault(row["topic"], []).append(row)
    entries, conflicts = [], []
    for topic in sorted(by_topic):
        group = by_topic[topic]
        best = min(row["tier"] for row in group)
        top = [row for row in group if row["tier"] == best]
        lost = [{"what": row["chosen"], "why": f"{row['origin']} at tier {row['tier']} loses to tier {best} ({row['source']})"}
                for row in group if row["tier"] > best]
        if len({_canon(row["chosen"]) for row in top}) > 1:
            entries.append({"topic": topic, "chosen": None, "conflict": True, "priority": best, "lost": lost,
                            "options": [{"chosen": row["chosen"], "origin": row["origin"], "scope": row["scope"], "source": row["source"]} for row in top]})
            conflicts.append({"topic": topic, "why": "equally authoritative statements disagree", "sources": [row["source"] for row in top]})
        else:
            win = top[0]
            entries.append({"topic": topic, "chosen": win["chosen"], "origin": win["origin"], "scope": win["scope"], "priority": best,
                            "source": win["source"], "lost": lost, **({"text": win["text"]} if win.get("text") else {})})
    return entries, conflicts


def _ledger(call, brief_id, document, context, keywords):
    """Current requirements, answers, resolved memory and media permission merged by tier; conflicts stay open."""
    rows = [{"topic": "media_permission", "chosen": media_transfer()[0], "tier": 1, "origin": "user", "scope": "workspace",
             "source": "setting"}]   # the setting in force now: a brief stored under another setting does not keep it
    for item in document.get("statements", []):
        chosen = item["value"] if "value" in item else ("forbidden" if item.get("forbids") else "required")
        rows.append({"topic": _key(item["topic"], item.get("delivery")), "chosen": chosen, "tier": _tier(item), "origin": item["origin"],
                     "scope": "brief", "source": item["id"], "text": item.get("text", "")[:200] if item.get("forbids") else None})
    for question, answer in _answers(call, brief_id, document).items():
        rows.append({"topic": question, "chosen": _answer_value(question, answer["text"]), "tier": 2 if answer["by"] == "user" else 4,
                     "origin": answer["by"], "scope": "brief", "source": f"{answer['source']}/{question}"})
    memory = preferences.resolve(call.bridge, context, None, keywords)
    standing = []   # memory durations: they also compete with each delivery's own duration
    for row in memory.get("applicable", []):
        if "setting" in row:
            entry = {"topic": row["setting"]["parameter"], "chosen": row["setting"]["value"], "tier": _memory_tier(row),
                     "origin": row.get("kind", "preference"), "scope": row.get("scope") or row.get("reach"), "source": row["id"]}
            rows.append(entry)
            if entry["topic"] == "duration":
                standing.append(entry)
    for topic in sorted({row["topic"] for row in rows if row["topic"].startswith("duration_at_")}):
        rows += [{**entry, "topic": topic} for entry in standing]
    entries, conflicts = _resolve_rows(rows)
    keeps = [item for item in document.get("statements", []) if item["topic"] == "keep" and _num(item.get("value")) is not None and item["strength"] == "must"]
    total = sum(_num(item["value"]) for item in keeps)
    for entry in entries:   # every runtime in force: the unscoped one and each delivery's own (a standing exception is one of them)
        seconds = _num(entry["chosen"])
        if keeps and entry["topic"].split("_at_")[0] == "duration" and seconds is not None and total > seconds:
            conflicts.append({"topic": "feasibility", "why": f"mandatory material to keep totals {total:g} s; {entry['topic']} is {seconds:g} s",
                              "sources": [item["id"] for item in keeps]})
    summary = {"applicable": len(memory.get("applicable", [])), "left_out": memory.get("left_out", {}),
               "contradictions": len(memory.get("contradictions", [])), "warnings": memory.get("warnings", [])}
    if memory.get("question"):
        summary["question"] = memory["question"]
    digest = direction.digest({"entries": entries, "conflicts": conflicts})
    return {"entries": entries, "conflicts": conflicts, "memory": summary, "digest": digest, "material": _material(call.ws)}


def _questions(document, ledger, answers):
    """Open questions grouped by effect, ranked, each with its consequence and a reversible default that authorizes nothing."""
    asked, topics = {}, {entry["topic"] for entry in ledger["entries"]}
    # An agent's words never close a rights question: only the person's answer or a quoted statement does.
    closed = {entry["topic"] for entry in ledger["entries"] if entry.get("origin") not in ("agent", "assumption")}

    def ask(topic, question, why):
        base = topic.split("_at_")[0]
        effect = EFFECT.get(base, "selection")
        answer = answers.get(topic)
        if answer and (answer["by"] == "user" or effect not in ("rights", "irreversible")) or topic in asked:
            return
        asked[topic] = {"topic": topic, "question": question, "why": why, "effect": effect, "consequence": CONSEQUENCE[effect],
                        "default": {"value": DEFAULT.get(base, "no default: the item stays open until answered"), "reversible": True, "authorized": False},
                        **({"options": OPTIONS[base]} if base in OPTIONS else {})}
    for item in document.get("unknowns", []):
        ask(item["topic"], item["question"], item["why"])
    for conflict in ledger["conflicts"]:
        ask(conflict["topic"], f"Mandatory statements disagree on {conflict['topic']}: which one applies?", conflict["why"])
    if not any(topic == "duration" or topic.startswith("duration_at_") for topic in topics):
        ask("duration", "What target runtime, in seconds?", "Every sequence's frame budget depends on it.")
    if not document.get("deliveries"):
        ask("aspect", "Which formats are needed (9:16, 16:9, 1:1, 4:5, 2.39:1)?", "Crop, frame size and safe areas depend on it.")
    if "genre" not in document:
        ask("genre", "What kind of edit is this (gaming, trailer, vlog, short, interview, cinematic)?", "Ranking weights depend on the genre.")
    if "mode" not in document:
        ask("mode", "Which creative mode: guided, collaborative or autonomous?", "It decides which choices wait for you.")
    if "audience" not in document:
        ask("audience", "Who is the audience?", "Pacing and tone depend on it.")
    statements = document.get("statements", [])
    if any(_music_wish(item) for item in statements) and "music_rights" not in closed:
        ask("music_rights", "Are you allowed to use the music (own, licensed, or unknown)?", "Rights decide whether music can enter the edit.")
    if document.get("references") and "reference_traits" not in topics:
        ask("reference_traits", "Which traits of the reference should carry over (pacing, colour, sound)?", "A reference never transfers media; only chosen traits.")
    if ledger["memory"].get("question"):
        ask("memory_conflict", ledger["memory"]["question"], "Two standing memory cases disagree.")
    if not any(item["strength"] == "must" and not item.get("forbids") and item["topic"] not in TIMING
               for item in statements):
        ask("required_moments", "Which moments must be in the edit?", "Selection needs mandatory anchors; none is stated.")
    groups = [{"effect": name, "questions": sorted((q for q in asked.values() if q["effect"] == name), key=lambda q: q["topic"])} for name in ORDER]
    return [group for group in groups if group["questions"]]


def gate(brief, decision):
    """Whether the agent may proceed on one decision under the brief's mode: {allowed, why, needs}. Export, overwrite, transfer and
    protected changes always need the person; no mode and no delegation weakens that."""
    if decision not in GATE:
        raise ToolError(f"arguments.decision must be one of {', '.join(DECISIONS)}.")
    mode = brief.get("mode") or "guided"
    note = "" if brief.get("mode") else " (mode not set: guided applies)"
    if decision in VIEWS and brief.get("media_transfer", "none") == "none":
        return {"allowed": False, "why": f"{decision} needs the agent to look at media, and the viewing permission is none{note}", "needs": ["user"]}
    blind = " (from measurements, not viewed)" if brief.get("media_transfer", "none") == "none" and decision not in VIEWS else ""
    rule = GATE[decision][MODES.index(mode)]
    if rule == "may":
        return {"allowed": True, "why": f"{mode} lets the agent {decision} within the brief{note}{blind}", "needs": []}
    if rule == "delegated" and any(item["what"] == decision and item["by"] == "user" for item in brief.get("delegations", [])):
        return {"allowed": True, "why": f"{mode} with a user delegation for {decision}{note}{blind}", "needs": []}
    return {"allowed": False, "why": f"{mode}: {decision} needs the person" + ("" if rule == "needs" else " (no user delegation for it)") + note,
            "needs": ["user"]}


def _limits(document):
    """Budget kind -> declared limit, or None when not declared. Version 1's unsolicited flag: true is no count, false is zero."""
    budget = (document or {}).get("budget") or {}
    return {key: ((None if value else 0) if isinstance(value, bool) else value) for key, value in ((k, budget.get(k)) for k in SPEND_KINDS.values())}


def _root(docs, doc_id):
    seen = set()
    while "supersedes" in docs.get(doc_id, {}) and doc_id not in seen:
        seen.add(doc_id)
        doc_id = docs[doc_id]["supersedes"]
    return doc_id


def _stable(docs, kind, ref):
    """The stable id a spend counts under: a proposal named by any version of its chain counts as the chain's root, as its document does."""
    if kind != "sketch" and docs.get(ref, {}).get("type") == "proposal":
        return _root(docs, ref)
    return ref


def _counted(ws):
    """Kind -> the stable ids already counted: spend entries, and direction and alternative proposals (by chain root). A sketch is
    counted once, from its spend entry: a stored sketch document is not a second slot, since its ref may differ from its document id."""
    counted = {kind: set() for kind in SPEND_KINDS}
    docs = ws.index()
    for entry in ws.entries():
        if entry.get("kind") == "spend" and entry.get("spend") in counted and isinstance(entry.get("ref"), str):
            counted[entry["spend"]].add(_stable(docs, entry["spend"], entry["ref"]))
    for doc_id, info in docs.items():
        if info.get("type") == "proposal":
            # A proposal changed outside CutBridge still used its slot; one that cannot be read counts in both kinds, never in none.
            document = ws.read(doc_id, info)[0]
            unread = not isinstance(document, dict)
            if unread or document.get("scope") == "direction":
                counted["direction"].add(_root(docs, doc_id))
            if unread or document.get("kind") == "alternative":
                counted["alternative"].add(_root(docs, doc_id))
    return counted


def _current_brief(ws):
    """The newest brief. One changed outside CutBridge is refused: its budget is neither lifted nor taken from an older brief."""
    return _newest(ws)


def budget(ws):
    """Used, declared and remaining budgets of the newest brief, counted from the journal and documents by stable id."""
    brief_id, document = _current_brief(ws)
    counted, limits, rows = _counted(ws), _limits(document), {}
    if ws.skipped:   # a lost entry may hold the newest brief or its budget: the limit is unknown, not absent
        rows = {key: {"used": len(counted[kind]), "limit": None, "limit_known": False, "remaining": None, "exhausted": None}
                for kind, key in SPEND_KINDS.items()}
        return {"brief": brief_id, "budgets": rows, "journal_gap": list(ws.skipped), "review": "always available: review and reading are not budgeted",
                "note": "journal entries are unreadable or missing: the limit is unknown and spend is refused until action verify"}
    for kind, key in SPEND_KINDS.items():
        used, limit = len(counted[kind]), limits[key]
        rows[key] = {"used": used, "limit": limit, "remaining": None if limit is None else max(0, limit - used),
                     "exhausted": limit is not None and used >= limit}
    return {"brief": brief_id, "budgets": rows, "review": "always available: review and reading are not budgeted",
            "limit_source": "the newest brief's budget; null means not declared",
            **({} if brief_id else {"note": "no brief in this workspace: no budget is declared, so no limit applies"})}


def spend(call, kind, ref):
    """Count one actual use once per ref. Refused when the declared limit is reached; a spent slot is never returned silently."""
    if kind not in SPEND_KINDS:
        raise ToolError(f"arguments.kind must be one of {', '.join(SPEND_KINDS)}.")
    ws = call.ws
    with ws.lock():
        counted, limit = _counted(ws), _limits(_current_brief(ws)[1])[SPEND_KINDS[kind]]
        if ws.skipped:   # the limit cannot be read past a lost entry: refusing is the only safe answer
            raise ToolError(f"Journal entries {ws.skipped} are unreadable or missing, so the budget limit is unknown; nothing was spent. "
                            "Run action verify first.")
        used, ref = len(counted[kind]), _stable(ws.index(), kind, ref)
        if ref in counted[kind]:
            return {"kind": kind, "ref": ref, "spent": False, "already_counted": True, "used": used, "limit": limit}
        if limit is not None and used >= limit:
            raise ToolError(f"Budget for {SPEND_KINDS[kind]} is exhausted ({used} of {limit}); new optional work is refused. "
                            "Review and reading stay available. Nothing was spent.")
        written = ws.append({"kind": "spend", "spend": kind, "ref": ref}, call.author)
    return {"kind": kind, "ref": ref, "spent": True, "seq": written["seq"], "used": used + 1, "limit": limit}


def _revision(arguments):
    """A declared revision (the agent's word, with the project token and revision it read) is never a live read."""
    declared = {key: arguments[key] for key in DECLARED if key in arguments}
    if declared and len(declared) != len(DECLARED):
        raise ToolError("Pass project_token and expected_revision together, or neither.")
    return {"basis": "declared", "by": "agent", "live_read": False, **declared} if declared else {"basis": "none", "live_read": False}


def _changed(old, new):
    """Topics whose content differs between two versions (ids excluded): scalar fields and the topics of changed items."""
    topics = {key for key in SCALARS if old.get(key) != new.get(key)}
    for key, topic_of in COLLECTIONS.items():
        before = {direction.canonical(_body(item)): topic_of(item) for item in old.get(key, [])}
        after = {direction.canonical(_body(item)): topic_of(item) for item in new.get(key, [])}
        topics |= {topic for body, topic in before.items() if body not in after} | {topic for body, topic in after.items() if body not in before}
    # A delivery holds several facts: a document that depends on the length is concerned by a new length, not by a new width.
    old_by, new_by = ({item["name"]: item for item in doc.get("deliveries", [])} for doc in (old, new))
    for name in old_by.keys() | new_by.keys():
        a, b = old_by.get(name, {}), new_by.get(name, {})
        topics |= {DELIVERY_TOPIC[key] for key in a.keys() | b.keys() if key in DELIVERY_TOPIC and a.get(key) != b.get(key)}
    return sorted(topics)


def _body(item):
    return {key: value for key, value in item.items() if key != "id"}


def _dependents(ws, docs, old_id, new_id, changed):
    """Current documents that name the replaced brief (inputs.brief or brief, in any version of its chain) and depend on a changed topic.
    Each is named with its journal number; no topic list means every change counts."""
    stale, root = [], _root(docs, old_id) if old_id in docs else old_id
    for doc_id, info in docs.items():
        if doc_id in (old_id, new_id) or "type" not in info or "superseded_by" in info:
            continue
        document, modified = ws.read(doc_id, info)
        if not isinstance(document, dict) or modified:
            continue
        inputs = document.get("inputs") if isinstance(document.get("inputs"), dict) else {}
        named_brief = inputs.get("brief", document.get("brief"))
        if not isinstance(named_brief, str) or (_root(docs, named_brief) if named_brief in docs else named_brief) != root:
            continue
        journal = {"seq": info.get("seq"), **({"sealed_seq": info["sealed"]["seq"]} if "sealed" in info else {})}
        topics = inputs.get("topics", document.get("topics"))
        if isinstance(topics, list):
            hit = sorted(set(topics) & set(changed))
            if hit:
                stale.append({"id": doc_id, "type": info["type"], "topics": hit, "basis": "declared topic list", **journal})
        else:
            stale.append({"id": doc_id, "type": info["type"], "topics": list(changed), "basis": "no topic list: every changed topic counts", **journal})
    return stale


def _summary(document):
    statements = document.get("statements", [])
    counts = {level: sum(1 for item in statements if item["strength"] == level and not item.get("forbids")) for level in ("must", "should", "may")}
    return {**{key: document[key] for key in ("title", "genre", "series", "audience", "mode") if key in document},
            "deliveries": [{key: item[key] for key in ("name", "aspect") if key in item} for item in document.get("deliveries", [])],
            "statements": {**counts, "forbidden": sum(1 for item in statements if item.get("forbids"))}}


def _unread(text, doc):
    """Sentences of the request that gave the draft nothing: the agent reads them, instead of taking the statements for the whole request."""
    starts = [item["span"]["start"] for item in doc.get("statements", []) if "span" in item]
    starts += [m.start() for pattern, _ in ASPECTS for m in pattern.finditer(text)]
    # Per clause, not per sentence: a sentence with a format in it must not hide a constraint clause beside that format.
    found = [m.group(0).strip() for m in CLAUSE.finditer(text) if m.group(0).strip() and not any(m.start() <= at < m.end() for at in starts)
             and not any(re.search(pattern, direction.fold(m.group(0))) for _, pattern in GENRE_WORDS)]
    return [raw[:300] for raw in found[:20]]


def _draft_action(call, request):
    doc, flags = draft_brief(request["text"], {key: request[key] for key in KNOWN_DRAFT if key in request})
    unread = _unread(request["text"], doc)
    # The draft applies no other default: an unstated delivery or duration stays an unknown. A genre taken from one word is an assumption.
    assumed = [{"topic": "genre", "value": doc["genre"], "origin": "assumption", "why": "read from one genre word in the request; confirm or change it"}] \
        if "genre" in doc and "genre" not in request else []
    return {"draft": doc, "flags": flags, "unknowns": [item["topic"] for item in doc.get("unknowns", [])], "assumptions": assumed,
            **({"not_read": unread} if unread else {}), "stored": False,
            "next": "Review the flags and unknowns" + (", add statements for the sentences in not_read" if unread else "") + "; store the draft with action store once the flags are cleared."}


def _store_action(call, request):
    result = direction.put(call.ws, request["document"], call.author, call.cache)
    return {**result, "next": "Ledger and questions for this brief: action ledger, then action questions."}


def _ledger_action(call, request):
    brief_id, document = _brief_of(call, request.get("brief"))
    result = _ledger(call, brief_id, document, request.get("context", {}), request.get("keywords", []))
    entries = result.pop("entries")
    return {"brief": brief_id, "mode": document.get("mode"), "mode_effective": document.get("mode") or "guided",
            "media_transfer": media_transfer()[0], "conflicts": result["conflicts"], "unresolved": len(result["conflicts"]),
            "memory": result["memory"], "material": result["material"], "digest": result["digest"],
            **call.page("entries", entries, result["digest"])}


def _questions_action(call, request):
    brief_id, document = _brief_of(call, request.get("brief"))
    ledger = _ledger(call, brief_id, document, request.get("context", {}), [])
    answers = _answers(call, brief_id, document)
    groups = _questions(document, ledger, answers)
    return {"brief": brief_id, "questions": groups, "open": sum(len(group["questions"]) for group in groups), "answered": sorted(answers),
            "silence": "Defaults are proposals. Silence authorizes nothing, and an agent's answer never authorizes rights or export."}


def _gates_action(call, request):
    brief_id, document = _brief_of(call, request.get("brief"))
    document = {**document, "media_transfer": media_transfer()[0]}   # the viewing permission in force now
    if "decision" in request:
        return {"brief": brief_id, "decision": request["decision"], **gate(document, request["decision"])}
    return {"brief": brief_id, "mode": document.get("mode") or "guided", "gates": {name: gate(document, name) for name in DECISIONS}}


def _budget_action(call, request):
    return budget(call.ws)


def _spend_action(call, request):
    return spend(call, request["kind"], request["ref"])


def _seal_action(call, request):
    ws, revision = call.ws, _revision(request)
    with ws.lock():
        brief_id, document = _brief_of(call, request["id"])
        info = ws.index()[brief_id]
        if "journal_gap" in info:   # the supersession and seal state cannot be confirmed past an unreadable entry
            raise ToolError(f"Brief {brief_id} cannot be sealed: journal entries {info['journal_gap']} are unreadable or missing, so its "
                            "supersession and seal state is unconfirmed. Run action verify first; nothing was sealed.")
        if "superseded_by" in info:
            raise ToolError(f"Brief {brief_id} is superseded by {info['superseded_by']}; seal that one.")
        if "sealed" in info:
            raise ToolError(f"Brief {brief_id} is already sealed (journal entry {info['sealed']['seq']}); change it with action amend.")
        ledger = _ledger(call, brief_id, document, request.get("context", {}), [])
        if ledger["conflicts"]:
            raise ToolError("Seal refused: unresolved conflicts " + "; ".join(f"{item['topic']} ({item['why']})" for item in ledger["conflicts"])
                            + ". Amend the brief to resolve them; nothing was sealed.")
        written = ws.append({"kind": "seal", "refs": [brief_id], "ledger": {"digest": ledger["digest"], "entries": len(ledger["entries"])},
                             "revision": revision}, call.author)
        groups = _questions(document, ledger, _answers(call, brief_id, document))
    return {"id": brief_id, "seq": written["seq"], "sealed": True, "summary": _summary(document),
            "open_questions": [item["topic"] for group in groups for item in group["questions"]], "case_treatment": ledger["memory"],
            "sequence_purposes": "none: a brief has no sequences (an intention holds them)", "ledger": {"digest": ledger["digest"],
            "entries": len(ledger["entries"]), "conflicts": 0}, "revision": revision,
            "not_verified": ["live VEGAS state (no read is made by brief actions)", "statement sources (checked at store, not at seal)",
                             "memory read at seal time only"]}


def _amend_action(call, request):
    ws, revision = call.ws, _revision(request)
    doc_type, document = direction._validate_document(request["document"])
    if doc_type != "brief" or "supersedes" not in document:
        raise ToolError("amend needs a brief whose supersedes names the sealed brief it changes.")
    old_id = document["supersedes"]
    old, _ = call.document(old_id, "brief")
    kept = "budget" not in document and "budget" in old   # an amend that names no budget keeps the replaced one: a spent slot never comes back
    if kept:
        document["budget"] = old["budget"]
    changed = _changed(old, document)
    if not changed:
        raise ToolError(f"Nothing differs from {old_id}: no new version was written.")
    with ws.lock():
        result = direction._store(ws, "brief", document, call.author, amending=True)
        stale = _dependents(ws, result.pop("docs"), old_id, result["id"], changed)
        written = ws.append({"kind": "revision", "refs": [result["id"], old_id], "changed": changed, "stale": [item["id"] for item in stale],
                             "revision": revision}, call.author)
    return {"id": result["id"], "seq": result["seq"], "supersedes": old_id, "revision_seq": written["seq"], "changed": changed, "stale": stale,
            "old_brief": {"id": old_id, "readable": True, "superseded_by": result["id"]}, "revision": revision,
            "next": "The new version is not sealed: seal it (action seal) once its conflicts are resolved.",
            **({"budget_kept_from": old_id} if kept else {}),
            **({"warnings": result["warnings"]} if "warnings" in result else {})}


DRAFT = obj({"text": TEXT, "title": TEXT, "genre": strings(*rb.GENRES), "series": TEXT, "audience": TEXT,
             "mode": strings("guided", "collaborative", "autonomous"), "references": rb.FIELDS["references"], "constraints": rb.FIELDS["constraints"],
             "deliveries": {"type": "array", "maxItems": 16, "items": rb.DELIVERY}}, ("text",))
STORE = obj({"document": direction.schema("brief", 2)}, ("document",))
LEDGER = obj({"brief": ID, "context": CONTEXT, "keywords": {"type": "array", "maxItems": 16, "items": TEXT}})
QUESTIONS = obj({"brief": ID, "context": CONTEXT})
GATES = obj({"brief": ID, "decision": strings(*DECISIONS)})
NONE = obj({})
SPEND = obj({"kind": strings(*SPEND_KINDS), "ref": {"type": "string", "pattern": "^[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}$"}}, ("kind", "ref"))
SEAL = obj({"id": ID, "context": CONTEXT, **DECLARED}, ("id",))
AMEND = obj({"document": direction.schema("brief", 2), **DECLARED}, ("document",))
ACTIONS = {
    "draft": Action(_draft_action, DRAFT, "Turn text into a brief draft: durations, formats, genre, must and avoid statements with spans; unknowns for the rest. Stores nothing.",
                    access="read", example={"text": "Bande-annonce de 45 secondes en 16:9, pas de spoilers."}, workspace=False),
    "store": Action(_store_action, STORE, "Validate a brief version 2 against its rules and the workspace, then store it as an immutable document.",
                    access="store", example={"document": {"cutbridge_doc": {"type": "brief", "version": 2}, "request": "Bande-annonce de 45 secondes en 16:9.",
                                                          "genre": "trailer", "deliveries": [{"name": "16_9", "aspect": "16:9"}],
                                                          "statements": [{"text": "45 secondes", "topic": "duration", "strength": "must", "origin": "quoted", "value": 45}]}}),
    "ledger": Action(_ledger_action, LEDGER, "Merge the brief, answers, resolved memory and media permission into entries by tier; conflicts between mandatory statements stay open.",
                     access="read", example={"context": {"genre": "trailer"}, "keywords": ["musique"]}, pages="entries"),
    "questions": Action(_questions_action, QUESTIONS, "List the open questions that change selection, timing, rights or irreversible work, with consequences and non-authorizing defaults.",
                        access="read", example={}),
    "gates": Action(_gates_action, GATES, "Whether the agent may proceed on a decision under the brief's mode; export, overwrite, transfer and protected changes always need the person.",
                    access="read", example={"decision": "export"}),
    "budget": Action(_budget_action, NONE, "Used and remaining directions, sketches, iterations, alternatives and unsolicited work, counted by stable id.",
                     access="read", example={}),
    "spend": Action(_spend_action, SPEND, "Count one actual use of a budget kind once per ref; refused when the declared limit is reached.",
                    access="store", example={"kind": "sketch", "ref": "sketch_01"}),
    "seal": Action(_seal_action, SEAL, "Seal the newest brief after its ledger has no conflicts: a summary, open questions and the ledger digest are recorded.",
                   access="store", example={"id": "0123456789abcdef"}),
    "amend": Action(_amend_action, AMEND, "Write a new brief version that supersedes a sealed one; lists the changed topics and the documents that became stale.",
                    access="store", example={"document": {"cutbridge_doc": {"type": "brief", "version": 2}, "supersedes": "0123456789abcdef",
                                                          "request": "Bande-annonce de 60 secondes en 16:9.",
                                                          "statements": [{"text": "60 secondes", "topic": "duration", "strength": "must", "origin": "quoted", "value": 60}]}}),
}
