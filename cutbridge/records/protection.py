"""Protection documents (lot J): a declared policy, the decisions that change its authority, and one-use exceptions.

The bindings themselves live with the connector (protection.json) or, when it cannot enforce them, in protection-advisory.json; not in the workspace. Rules between fields are in protection.py.
"""

from ..schemas import TEXT, obj
from .common import EVENT, EXACT, FRAME, NOTES, OPAQUE, RATE, REVISION, SHA256, TOKEN, ID, strings

RULE_ID = {"type": "string", "pattern": "^[A-Za-z0-9_.-]{1,64}$"}   # the connector's rule IDs (plan rules may use . and -)
RULE_IDS = {"type": "array", "maxItems": 32, "items": RULE_ID}
MODES = ("locked", "timing_locked", "visual_locked", "audio_locked", "content_locked", "review_required")   # = protection.MODE_AXES (tested)
RULE = obj({"id": RULE_ID, "mode": strings(*MODES), "origin": strings("user", "agent"), "start": FRAME, "end": FRAME,
            "plan": ID, "sequence": {"type": "string", "minLength": 1, "maxLength": 64}, "tracks": {"type": "array", "maxItems": 32, "items": ID},
            "events": {"type": "array", "maxItems": 256, "items": EVENT}, "content": obj({"source": TEXT, "in": EXACT}, ("source", "in")),
            "label": {"type": "string", "maxLength": 120}, "words": {"type": "string", "maxLength": 2000}, "claim": TEXT,
            "permitted": NOTES, "forbidden": NOTES}, ("id", "mode", "origin", "start", "end", "permitted", "forbidden"))
DOCUMENTS = {
    # The declared policy: frames at the rate of the sequence it protects. Rules are stored resolved (start, end) with their text.
    "protection": ({"rate": RATE, "rules": {"type": "array", "minItems": 1, "maxItems": 32, "items": RULE}}, ("rate", "rules")),
    # Written each time a binding changes: bind, amend, exception, release. words is the user's own text when by is user. project: its path as a
    # key, absent when it was never saved. claim: that the words are the caller's claim, not verified. members: what each content rule holds, to find it again when event IDs have changed.
    "protection_decision": ({"kind": strings("bind", "amend", "exception", "release"), "policy": ID, "rules": RULE_IDS, "generation": {
        "type": "string", "pattern": "^[0-9a-f]{16}$"}, "enforcement": strings("advisory", "enforced"), "digests": OPAQUE, "members": OPAQUE, "project": TEXT,
        "words": TEXT, "by": strings("user", "agent"), "claim": TEXT}, ("kind", "enforcement", "by")),
    # One use of a batch: the exact steps (canonical hash) at one revision, for the rules it names. The user's words are kept verbatim.
    "protection_exception": ({"exception": {"type": "string", "pattern": "^ex_[0-9a-f]{12}$"}, "rules": RULE_IDS, "steps_sha256": SHA256,
                              "revision": REVISION, "steps": {"type": "integer", "minimum": 1, "maximum": 64}, "words": TEXT,
                              "by": strings("user"), "claim": TEXT, "project_token": TOKEN}, ("exception", "rules", "steps_sha256", "revision", "words", "by")),
}
