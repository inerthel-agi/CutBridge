"""Reference analyses and the traits chosen from them (lot L).

A reference is a file's identity (path, size, time, sha256) and the permissions a person gave. An analysis is what was measured from
one file's bytes over one set of ranges; it keeps its own identity, so it outlives the file and serves every reference of the same bytes.
A selection is which traits a person or an agent carries over. A departures report is a stored comparison (only when asked).
A kit (direction's `kit`) is drafted from selections and stored only when asked.
"""

from ..schemas import TEXT, obj
from .common import BOOL, EXACT, ID, IDENTITY, IDS, NOTES, OPAQUE, strings

TRAITS = ("pacing", "colour", "loudness", "light", "saturation", "motion", "pauses", "beat_offset")
RANGE = obj({"start": EXACT, "end": EXACT}, ("start", "end"))                       # seconds of the file, half-open, exact text
VALUE = {"description": "A finite number, or text of 256 characters at most (checked by references.py)."}
CATEGORIES = ("style", "constraint", "content")   # optional: an unclassified trait stays valid and select asks which it is
TRAIT = obj({"trait": strings(*TRAITS), "use": strings("follow", "modify", "ignore"), "value": VALUE, "why": TEXT, "by": strings("user", "agent"),
             "category": strings(*CATEGORIES)}, ("trait", "use", "why", "by"))
DOCUMENTS = {
    "reference": ({"title": TEXT, "target": IDENTITY, "allowed_use": strings("measure", "traits", "unknown"), "attribution": TEXT,
                   "ranges": {"type": "array", "maxItems": 32, "items": RANGE}}, ("title", "target", "allowed_use")),
    # samples: per-shot and per-pause values (at most 1000 each, evenly chosen); measures: distributions with n and null reasons.
    # stems: the user's aligned stems, as their identities and loudness (absent when none were given).
    "reference_analysis": ({"reference": ID, "target": IDENTITY, "measured": RANGE, "clipped_to": {"type": "array", "maxItems": 32, "items": RANGE},
                            "measures": OPAQUE, "samples": OPAQUE, "limits": NOTES, "recipe": OPAQUE, "stems": OPAQUE},
                           ("reference", "target", "measured", "measures", "recipe")),
    "reference_selection": ({"reference": ID, "analysis": ID, "traits": {"type": "array", "minItems": 1, "maxItems": 16, "items": TRAIT}},
                            ("reference", "analysis", "traits")),
    "reference_kit": ({"kit": ID, "selections": IDS, "notes": {"type": "array", "maxItems": 64, "items": obj(
        {"trait": strings(*TRAITS), "reference": ID, "selection": ID, "text": TEXT}, ("trait", "reference", "text"))}},
                      ("kit", "selections", "notes")),
    # rows: one per measure, with the distribution of each side (n, quantiles) and the reading; stored as given.
    "reference_departures": ({"reference": ID, "analysis": ID, "candidate": TEXT, "rows": {"type": "array", "maxItems": 16, "items": OPAQUE},
                              "unintended": NOTES, "intentional": NOTES, "not_chosen": NOTES, "exceptions": OPAQUE, "note": TEXT},
                             ("reference", "analysis", "candidate", "rows", "note")),
}
