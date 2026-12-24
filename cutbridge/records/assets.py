"""Creative needs, the local asset inventory, declarations of rights and decisions (lot P). asset_needs.py writes them.

A need is tied to an edit plan or a story and its window is in that timeline's frames. A scan is an inventory document plus asset_page
documents of at most 40 items each, so every document stays under 256 KiB. A declaration names what was supplied about one content hash;
a decision records a choice for one need and the content it was made for. None of them certifies legal clearance.
"""

from ..schemas import MAX_SECONDS, TEXT, obj
from .common import BOOL, FRAME, FRAMES, ID, IDS, NOTES, OPAQUE, RATE, SHA256, strings

KINDS = ("sfx", "vfx", "gfx", "ambience", "music", "lut", "font", "texture", "graphic")
KEY = {"type": "string", "pattern": "^[0-9a-f]{24}$"}                          # one scan
MODIFIED = {"type": "string", "pattern": "^-?[0-9]{1,20}$"}                    # st_mtime_ns as text: negative before 1970 (common.FILE refuses it)
IDENTITY = obj({"path": TEXT, "bytes": {"type": "integer", "minimum": 0, "maximum": 2**53}, "modified_ns": MODIFIED, "sha256": SHA256},
               ("path", "bytes", "modified_ns", "sha256"))
CONTEXT = {"type": "string", "pattern": "^[a-z][a-z0-9_]{1,39}$"}              # a usage the user names: monetized_video, private_preview
TAG = {"type": "string", "pattern": "^[a-z0-9][a-z0-9 _-]{0,39}$"}
WORD = {"type": "string", "maxLength": 80}
MEASURE_TEXT = {"type": "string", "maxLength": 200}
PIXELS = {"type": "integer", "minimum": 1, "maximum": 100000}
COUNT = {"type": "integer", "minimum": 0, "maximum": 2**31 - 1}
SECONDS = {"type": "number", "minimum": 0, "maximum": MAX_SECONDS}
DB = {"type": "number", "minimum": -200, "maximum": 40}
CONSTRAINTS = obj({"duration": obj({"min": SECONDS, "max": SECONDS}), "dimensions": obj({"width": PIXELS, "height": PIXELS}, ("width", "height")),
                   "tags": {"type": "array", "maxItems": 16, "items": TAG}, "mood": WORD})
ITEM = obj({"path": TEXT, "status": strings("ok", "unverified_content", "malformed", "unreadable"),
            "type": strings("audio", "video", "image", "font", "lut", "unknown"), "extension": {"type": "string", "maxLength": 16},
            "bytes": {"type": "integer", "minimum": 0, "maximum": 2**53}, "modified_ns": MODIFIED,
            "sha256": SHA256, "content": {"type": "string", "maxLength": 16}, "extension_mismatch": BOOL, "reason": MEASURE_TEXT,
            "duration": SECONDS, "width": PIXELS, "height": PIXELS, "peak_db": DB, "lut_size": {"type": "integer", "minimum": 2, "maximum": 65},
            "font": obj({"family": MEASURE_TEXT, "style": MEASURE_TEXT, "full": MEASURE_TEXT}), "copies": COUNT, "renamed_from": TEXT,
            "claimed": obj({"tags": {"type": "array", "maxItems": 16, "items": WORD}, "commercial_safe": BOOL, "source": MEASURE_TEXT,
                            "stale": BOOL}),
            "unmeasured": {"type": "array", "maxItems": 8, "items": MEASURE_TEXT}}, ("path", "status", "type"))
DECISIONS = strings("choose", "reject", "accept_unverified")
DOCUMENTS = {
    "asset_need": ({"bound": obj({"document": ID, "type": strings("edit_plan", "story")}, ("document", "type")),
                    "timeline": obj({"rate": RATE, "length": {**FRAME, "minimum": 1}}, ("rate", "length")),
                    "kind": strings(*KINDS), "purpose": TEXT, "window": FRAMES, "context": CONTEXT, "fallback": TEXT,
                    "constraints": CONSTRAINTS},
                   ("bound", "timeline", "kind", "purpose", "window", "context", "fallback")),
    "asset_inventory": ({"scan": KEY, "roots": {"type": "array", "minItems": 1, "maxItems": 16,
                                                "items": obj({"path": TEXT, "state": strings("listed", "link_refused", "unreadable")}, ("path", "state"))},
                         "counts": OPAQUE, "skipped": OPAQUE, "unknown_extensions": OPAQUE, "complete": BOOL, "truncated": NOTES, "pages": IDS,
                         "catalogue": obj({"path": TEXT, "entries": COUNT, "matched": COUNT, "stale": COUNT}, ("path", "entries", "matched", "stale"))},
                        ("scan", "roots", "counts", "complete", "pages")),
    "asset_page": ({"scan": KEY, "page": {"type": "integer", "minimum": 1, "maximum": 1000},
                    "items": {"type": "array", "minItems": 1, "maxItems": 40, "items": ITEM}}, ("scan", "page", "items")),
    "asset_declaration": ({"asset": IDENTITY, "by": strings("user", "agent"),
                           "allowed_contexts": {"type": "array", "maxItems": 16, "items": CONTEXT}, "license": TEXT, "author": TEXT, "source": TEXT,
                           "attribution": TEXT, "evidence": {"type": "array", "maxItems": 16, "items": TEXT}, "words": TEXT,
                           "reported_by": strings("agent")},   # a user's words are only what the calling agent reports
                          ("asset", "by", "allowed_contexts")),
    "asset_decision": ({"need": ID, "asset": IDENTITY, "decision": DECISIONS, "by": strings("user", "agent"), "words": TEXT, "checked_utc": TEXT,
                        "reported_by": strings("agent")},
                       ("need", "asset", "decision", "by", "checked_utc")),
}
