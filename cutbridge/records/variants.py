"""The creative-variant documents (lot H1-H8): a variant's lineage, its local sketches, blind reviews and adoptions.

Written by variants.py, whose rules (budget, digests, lineage, file identity) are checked there. A sketch is a local rhythm mockup:
render is always false, and no VEGAS job or render stands behind it. Plans stay in edit_plan documents; these only point at them.
"""

from ..schemas import TEXT, obj
from .common import BOOL, EXACT, FRAME, ID, IDENTITY, IDS, NOTES, OPAQUE, RATE, SHA256, strings

DIRECTION = strings("cinematic", "dynamic", "narrative", "experimental")
PIXELS = {"type": "integer", "minimum": 16, "maximum": 4096}
SPAN = obj({"item": ID, "source": TEXT, "in": EXACT, "speed": {"type": "number", "minimum": 0.1, "maximum": 10}, "frames": FRAME, "start": FRAME},
           ("item", "source", "in", "speed", "frames", "start"))
PART = obj({"variant": ID, "plan": ID, "sequences": IDS}, ("variant", "plan", "sequences"))
PAIR = {"type": "array", "minItems": 2, "maxItems": 2, "items": ID}
ROWS = {"type": "array", "maxItems": 64, "items": OPAQUE}
DOCUMENTS = {
    # One version of a plan made from another: fork (a direction's fades), generated (a story search), combined (parts of several),
    # trimmed (a changed copy of one branch, replacing it: `replaces`).
    "variant": ({"kind": strings("fork", "generated", "combined", "trimmed"), "direction": DIRECTION, "parent": ID, "plan": ID, "story": ID,
                 "parts": {"type": "array", "maxItems": 4, "items": PART}, "digest": SHA256, "distance": OPAQUE,
                 "status": strings("unreviewed", "needs_preview"), "phase": strings("aligned", "mismatch", "unverified"),
                 "replaces": ID, "shortened": ROWS, "dropped": ROWS, "reason": TEXT, "junctions": ROWS, "needs": NOTES,
                 "may_vary": NOTES, "must_keep": NOTES},
                ("kind", "parent", "plan", "digest", "status")),
    # A local rhythm mockup of one variant: a file made with FFmpeg, identified by its bytes. Never a render.
    "variant_sketch": ({"variant": ID, "plan": ID, "file": IDENTITY, "width": PIXELS, "height": PIXELS, "rate": RATE, "frames": FRAME,
                        "measured_seconds": {"type": "number", "minimum": 0, "maximum": 3600}, "render": {"type": "boolean", "enum": [False]},
                        "omitted": NOTES, "approximation": NOTES, "spans": {"type": "array", "maxItems": 64, "items": SPAN}},
                       ("variant", "plan", "file", "width", "height", "rate", "frames", "render", "approximation", "spans")),
    # Two sketches shown as Excerpt A and Excerpt B. `order` is the hidden balanced order; `revealed` is written by reveal, and
    # `answer` is the reviewer's choice of excerpt in their words (a letter as the page shows it, neither, or none).
    "variant_review": ({"sketches": {**PAIR, "items": ID}, "order": {**PAIR, "items": ID}, "blind": BOOL,
                        "context": strings("none", "brief", "names"), "folder": TEXT, "page": TEXT, "playback": OPAQUE,
                        "revealed": obj({"a": ID, "b": ID}, ("a", "b")),
                        "answer": obj({"choice": strings("a", "b", "neither"), "words": {**TEXT, "minLength": 1}, "variant": ID}, ("choice", "words"))},
                       ("sketches", "order", "blind", "context", "folder", "page")),
    # The exact vegas_render request for a variant's first seconds: described, never submitted (submitted is always false). refused is the user's word.
    "variant_excerpt": ({"variant": ID, "plan": ID, "start": {"type": "number", "minimum": 0, "maximum": 3600},
                         "duration": {"type": "number", "exclusiveMinimum": 0, "maximum": 3600}, "request": OPAQUE,
                         "submitted": {"type": "boolean", "enum": [False]}, "decision": strings("pending", "refused"), "words": TEXT},
                        ("variant", "plan", "start", "duration", "request", "submitted", "decision")),
    # The user's one decision about one variant, in the user's words; it changes no plan. A combined variant carries its `needs` along;
    # `ready` is false while any of them is unmet (and `unmet` lists them); `checks` names the recorded fact that meets each need.
    "variant_adoption": ({"variant": ID, "plan": ID, "decision": strings("adopted", "abandoned"), "words": {**TEXT, "minLength": 1},
                          "by": strings("user"), "sequences": IDS, "reason": TEXT, "needs": NOTES, "ready": {"type": "boolean"}, "unmet": NOTES,
                          "checks": ROWS, "state": strings("needs_preview"), "apply": TEXT},   # state and apply: stored when a combination is not ready; optional, so older documents stay valid
                         ("variant", "plan", "decision", "words", "by")),
}
