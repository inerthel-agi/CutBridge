"""The user's cases (lot A): version 1 is the 1.4 feedback case, version 2 adds subject, kind, a machine-readable setting, corrections and outcomes.

Version 2 fields are all optional. Server-written keys (status, history, superseded_by, outcome_words) are not in the schema:
preferences.py writes them. Rules between the fields are in preferences.check_case.
"""

from ..schemas import TEXT, obj
from .common import FILE, ID, IDS, OPAQUE, strings

SHORT = {"type": "string", "minLength": 1, "maxLength": 80}
VALUE = {"description": "A finite number, or text of 256 characters at most (checked by preferences.py)."}

CASE = {"scope": strings("sequence", "edit", "effect_item"),
        "shown": obj({"ids": IDS, "files": {"type": "array", "maxItems": 16, "items": FILE}}),
        "user_words": TEXT, "context": TEXT, "applies_to": strings("this_video", "similar_context", "always"),
        "before_after": OPAQUE, "item_id": {"type": "string", "pattern": "^[a-z0-9_]{1,40}$"},
        "decision": strings("accept", "revise", "reject"), "changes": OPAQUE}
ADDED = {"subject": obj({"project": ID, "series": SHORT, "genre": SHORT, "sequence": ID, "effect": ID}),
         "kind": strings("preference", "correction", "rejection", "validation", "exception"),
         "parameter": ID, "value": VALUE,
         "correction": obj({"workspace": ID, "proposal": ID, "parameter": ID, "before": VALUE, "after": VALUE,
                            "evidence": {"type": "array", "maxItems": 16, "items": ID}}),
         "outcome": strings("pending", "accepted", "rejected")}

V1 = (CASE, ("user_words",))   # the 1.4 case: direction.FIELDS holds it (a type that predates 1.5.0 is not a new document)
DOCUMENTS = {}
LATER = {("case", 2): ({**CASE, **ADDED}, ("user_words",))}
