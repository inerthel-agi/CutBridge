"""Brief version 2 (lot B): every field of version 1, plus the statements, deliveries, unknowns, delegations and answers a draft fills.

Only the server assigns item ids (SUB_ITEMS). Rules between the fields are in brief.py (rules), checked before any store.
"""

from ..schemas import TEXT, obj
from .common import BOOL, COUNT, FILE, ID, NOTES, RATE, SECONDS, strings

GENRES = ("gaming", "trailer", "vlog", "short", "interview", "cinematic")
ASPECT = {"type": "string", "pattern": "^[1-9][0-9]{0,2}(\\.[0-9]{1,3})?:[1-9][0-9]{0,2}(\\.[0-9]{1,3})?$"}
DIMENSION = {"type": "integer", "minimum": 1, "maximum": 16384}
# A statement's value is a finite number (seconds, or a rate as text) or text of 256 characters at most; brief.py checks it.
VALUE = {"description": "A finite number, or text of 256 characters at most (checked by brief.py)."}
CHARS = {"type": "integer", "minimum": 0, "maximum": 4096}
SPAN = obj({"start": CHARS, "end": CHARS}, ("start", "end"))   # character offsets into request, half-open
STATEMENT = obj({"text": TEXT, "topic": ID, "strength": strings("must", "should", "may"),
                 "origin": strings("quoted", "assumption", "preference", "agent"), "quote": TEXT, "value": VALUE, "forbids": BOOL,
                 "source": FILE, "span": SPAN, "delivery": ID}, ("text", "topic", "strength", "origin"))
DELIVERY = obj({"name": ID, "aspect": ASPECT, "width": DIMENSION, "height": DIMENSION, "rate": RATE, "duration_seconds": SECONDS,
                "tolerance_seconds": {"type": "number", "minimum": 0, "maximum": 3600}}, ("name", "aspect"))
UNKNOWN = obj({"topic": ID, "question": TEXT, "why": TEXT}, ("topic", "question", "why"))
DELEGATION = obj({"what": ID, "limit": TEXT, "by": strings("user", "agent"), "text": TEXT}, ("what", "by", "text"))   # only by user counts
ANSWER = obj({"question": ID, "text": TEXT, "by": strings("user", "agent")}, ("question", "text", "by"))
BUDGET = obj({"directions": COUNT, "sketches": COUNT, "iterations": COUNT, "alternatives": COUNT, "unsolicited": COUNT})


def _list(limit, item):
    return {"type": "array", "maxItems": limit, "items": item}


FIELDS = {"mode": strings("autonomous", "collaborative", "guided"), "request": TEXT, "title": TEXT, "genre": strings(*GENRES), "series": TEXT,
          "audience": TEXT, "references": _list(32, obj({"text": TEXT, "source": FILE}, ("text",))), "constraints": NOTES, "budget": BUDGET,
          "media_transfer": strings("none", "session_model", "external_allowed"),   # copied by the server, never sent
          "deliveries": _list(16, DELIVERY), "statements": _list(128, STATEMENT), "unknowns": _list(64, UNKNOWN),
          "delegations": _list(32, DELEGATION), "answers": _list(64, ANSWER)}
LATER = {("brief", 2): (FIELDS, ())}   # mode is optional now: a draft never invents it (absent means guided in gates)
SUB_ITEMS = {"brief": {"statements": "t", "deliveries": "d", "unknowns": "u", "delegations": "g", "answers": "n"}}
DOCUMENTS = {}
