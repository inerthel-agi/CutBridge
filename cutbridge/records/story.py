"""The story document (lot E1-E7): sequences with frame budgets, the intensity curve, the chosen order and what was left out.

Structure and constraints keep the seconds the request gave; everything placed is frames at the timeline rate. Candidates are highlights.py
ids and sources are the selection's source ids. Written by story.py only; its rules (windows, overlaps, search) are checked there.
"""

from ..schemas import TEXT, obj
from .common import BOOL, EXACT, FRAME, ID, IDS, OPAQUE, RATE, SECONDS, UNIT, strings

ROLES = strings("hook", "introduction", "context", "development", "transition", "breathing", "build_up", "climax", "ending")
CANDIDATE = {"type": "string", "pattern": "^cand_[0-9a-f]{12}$"}
SOURCE = {"type": "string", "pattern": "^src_[0-9a-f]{12}$"}
PURPOSE = obj({"id": ID, "role": ROLES, "purpose": TEXT, "min": SECONDS, "preferred": SECONDS, "max": SECONDS, "after": IDS, "anchors": IDS,
               "alternatives": {"type": "array", "maxItems": 8, "items": CANDIDATE}, "optional": BOOL, "overlap": SECONDS, "mood": TEXT},
              ("id", "role", "preferred"))
CONSTRAINT = obj({"kind": strings("before", "together", "non_linear", "exclude"), "a": CANDIDATE, "b": CANDIDATE, "why": TEXT}, ("kind", "a"))
POINT = obj({"at": UNIT, "level": UNIT, "tolerance": UNIT, "pause": BOOL, "note": TEXT}, ("at", "level", "tolerance"))
SEQUENCE = obj({"id": ID, "role": ROLES, "purpose": TEXT, "start": FRAME, "end": FRAME, "min": FRAME, "preferred": FRAME, "max": FRAME,
                "filled": FRAME, "optional": BOOL, "overlap": FRAME, "mood": TEXT}, ("id", "role", "start", "end", "min", "preferred", "max", "filled"))
ORDER = obj({"candidate": CANDIDATE, "source": SOURCE, "in": EXACT, "sequence": ID, "start": FRAME, "frames": {**FRAME, "minimum": 1}, "why": TEXT},
            ("candidate", "source", "in", "sequence", "start", "frames", "why"))
DISCARDED = obj({"candidate": CANDIDATE, "why": TEXT, "roles": {"type": "array", "maxItems": 9, "items": obj({"role": ROLES, "fit": UNIT}, ("role", "fit"))}},
                ("candidate", "why"))

DOCUMENTS = {"story": ({
    "brief": ID, "selection": ID, "delivery": ID,
    "timeline": obj({"rate": RATE, "length": {**FRAME, "minimum": 1}}, ("rate", "length")),
    "structure": {"type": "array", "minItems": 1, "maxItems": 32, "items": PURPOSE},
    "constraints": {"type": "array", "maxItems": 64, "items": CONSTRAINT},
    "sequences": {"type": "array", "minItems": 1, "maxItems": 32, "items": SEQUENCE},
    "curve": {"type": "array", "maxItems": 64, "items": POINT},
    "order": {"type": "array", "maxItems": 128, "items": ORDER},
    "discarded": {"type": "array", "maxItems": 160, "items": DISCARDED},
    "unresolved": {"type": "array", "maxItems": 200, "items": TEXT},
    "status": strings("solved", "partial"),
    "search": OPAQUE,
    "non_linear": BOOL,                 # a montage: a version made from this story keeps that freedom
}, ("timeline", "structure", "sequences", "curve", "order", "discarded", "unresolved", "status"))}
