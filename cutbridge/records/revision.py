"""Timeline snapshots and their comparisons (lot I): one read of a project at one revision, kept in pages, and the verdict of a comparison.

A snapshot names its pages by document id; each page carries the snapshot key, so pages cannot be moved between snapshots unnoticed.
A comparison document keeps the verdict and the counts of a comparison that was asked to be recorded; its changes are recomputed from the snapshots.
"""

from ..schemas import TEXT, obj
from .common import EXACT, FILE, ID, OPAQUE, RATE, REVISION, SHA256, TOKEN, strings

KEY = {"type": "string", "pattern": "^[0-9a-f]{16}$"}
LABEL = {"type": "string", "maxLength": 512}
PIXELS = {"type": "integer", "minimum": 0, "maximum": 32768}
PROJECT = obj({"path": {"type": "string", "maxLength": 1024}, "token": TOKEN, "revision": REVISION, "rate": RATE, "width": PIXELS, "height": PIXELS,
               "duration": EXACT}, ("token", "revision"))
RENDER = obj({**FILE["properties"], "sha256": SHA256, "kind": strings("render")}, ("path", "bytes", "modified_ns", "sha256", "kind"))
# How far a dimension is proven: "proven", or "unverified" with the reason the connector gave (opaque state is always unverified).
CAPABILITIES = {"type": "object", "additionalProperties": {"type": "string", "maxLength": 200}}
COUNT = {"type": "integer", "minimum": 0, "maximum": 2**31 - 1}
DOCUMENTS = {
    "snapshot": ({"key": KEY, "label": LABEL, "project": PROJECT,
                  "tracks": {"type": "array", "maxItems": 256, "items": OPAQUE},
                  "counts": obj({"events": COUNT, "tracks": COUNT, "pages": COUNT, "effects": COUNT, "markers": COUNT}, ("events", "tracks", "pages")),
                  "digest": SHA256, "pages": {"type": "array", "maxItems": 1000, "items": ID},
                  "capabilities": CAPABILITIES, "unverified": {"type": "array", "maxItems": 64, "items": TEXT},
                  "render": RENDER, "plan": ID, "execution": ID},
                 ("key", "project", "tracks", "counts", "digest", "pages", "capabilities", "unverified")),
    # Rows are events (and markers on the first page) in timeline order; a page never holds another snapshot's rows.
    "snapshot_page": ({"key": KEY, "page": {"type": "integer", "minimum": 1, "maximum": 1000},
                       "rows": {"type": "array", "maxItems": 500, "items": OPAQUE}},
                      ("key", "page", "rows")),
    # The verdict of one comparison, recorded on request. Changes are not stored: they come back from the two snapshots.
    "comparison": ({"before": ID, "after": ID, "digests": obj({"before": SHA256, "after": SHA256}, ("before", "after")),
                    "verdict": strings("no_change", "no_change_unproven", "expected_only", "unresolved", "missing", "unexpected"),
                    "counts": OPAQUE, "coverage": OPAQUE, "unverified": {"type": "array", "maxItems": 200, "items": TEXT},
                    "unresolved": {"type": "array", "maxItems": 200, "items": OPAQUE}, "intended": OPAQUE,
                    # The compared picture samples and sound windows of each measured span (kept with the verdict; never recomputed).
                    "measures": {"type": "array", "maxItems": 200, "items": OPAQUE}},
                   ("before", "after", "digests", "verdict", "counts", "coverage")),
}
LATER = {}
SUB_ITEMS = {}
