"""Repair proposals, their verdicts and the loop state of a repair run (lot K).

Written by repair.py, whose rules (classes, localisation, protection, budgets, stops) are checked there. A proposal points at the
edit_plan that would apply it; nothing here is an approval, and a verdict never claims output without a new render.
"""

from ..schemas import TEXT, obj
from .common import ID, NOTES, OPAQUE, REVISION, SHA256, TOKEN, strings

KINDS = strings("gap", "fade", "mix", "alignment", "title", "effect", "critique")
CLASSES = strings("deterministic", "contextual", "creative", "manual")
STATUS = strings("ready", "review", "blocked", "refused", "ambiguous", "unresolved")
COUNT = {"type": "integer", "minimum": 0, "maximum": 1000}
DOCUMENTS = {
    # One proposed correction of one finding. `plan` is the edit_plan (purpose repair) that applies it; `scope` is project frames [start, end).
    "repair_proposal": ({"audit": ID, "audit_key": TEXT, "kind": KINDS, "class": CLASSES, "code": TEXT, "finding": {**COUNT, "minimum": 1},
                         "status": STATUS, "plan": ID, "project": obj({"token": TOKEN, "revision": REVISION}, ("token", "revision")),
                         "objective": OPAQUE, "scope": OPAQUE, "events": {"type": "array", "maxItems": 256, "items": OPAQUE},
                         "baseline": OPAQUE, "predicted": OPAQUE, "alternatives": {"type": "array", "maxItems": 8, "items": OPAQUE},
                         "caption": TEXT, "blocked_by": NOTES, "why": NOTES, "digest": SHA256, "run": TEXT, "check": OPAQUE, "choice": TEXT,
                         "option": TEXT, "cost": OPAQUE,
                         "change": OPAQUE, "candidates": {"type": "array", "maxItems": 16, "items": OPAQUE}},
                        ("audit", "kind", "class", "code", "status", "digest")),
    # What a repair changed, measured on two snapshots: the objective, the nearby effects and the collateral changes. `output` is true only
    # when `render` (the audit of a fresh render of the after state) shows the objective absent.
    "repair_verdict": ({"proposal": ID, "before": ID, "after": ID, "recommendation": strings("keep", "revert", "unresolved"),
                        "objective": OPAQUE, "nearby": OPAQUE, "collateral": {"type": "array", "maxItems": 200, "items": OPAQUE},
                        "audit": ID, "output": {"type": "boolean"}, "render": OPAQUE, "why": NOTES, "applied": {"type": "boolean"}},
                       ("proposal", "before", "after", "recommendation", "objective", "collateral", "output")),
    # The loop state of one audit's repairs: every apply is counted, every state and proposal digest kept, the stop reason when it stops.
    "repair_run": ({"key": TEXT, "budget": {"type": "integer", "minimum": 1, "maximum": 20}, "used": COUNT,
                    "digests": {"type": "array", "maxItems": 64, "items": REVISION}, "proposals": {"type": "array", "maxItems": 64, "items": SHA256},
                    "flat": COUNT, "stop": OPAQUE, "last": OPAQUE,
                    "chain": {"type": "array", "maxItems": 20, "items": obj({"proposal": ID, "before": REVISION, "after": REVISION}, ("proposal", "before", "after"))}},
                   ("key", "budget", "used", "digests", "proposals", "flat")),
}
LATER = {}
SUB_ITEMS = {}
