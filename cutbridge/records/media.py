"""Selections of moments (lot D) and annotations (lot C): what an observer or a transcript says about one source, stored as a document so
that the rebuildable media index can be deleted without losing it. The media index itself is a SQLite file, not a document."""

from ..schemas import TEXT, obj
from .common import BOOL, CONFIDENCE, ID, IDENTITY, OPAQUE, ORIGIN, SECONDS, SHA256, strings

# A viewed span names an evidence document id of its source (cutbridge_index evidence); the index checks that it covers the span.
VIEWED = obj({"evidence": TEXT, "start": SECONDS, "end": SECONDS}, ("evidence", "start", "end"))
ITEM = obj({"kind": strings("label", "speech"), "start": SECONDS, "end": SECONDS, "value": OPAQUE, "origin": ORIGIN,
            "confidence": CONFIDENCE, "viewed": VIEWED}, ("kind", "start", "end", "value", "origin"))
ANNOTATION = {"source_id": {"type": "string", "pattern": "^src_[0-9a-f]{12}$"}, "source": IDENTITY, "kind": strings("label", "speech"),
              "observations": {"type": "array", "minItems": 1, "maxItems": 200, "items": ITEM}}

# A selection (highlights.py): unknown evidence is null with a reason, never a zero. Each decision names its source for staleness.
NULLABLE = {"description": "A number, or null when the evidence is missing (never a measured zero)."}
SOURCE_ID = {"type": "string", "pattern": "^src_[0-9a-f]{12}$"}
CANDIDATE_ID = {"type": "string", "pattern": "^cand_[0-9a-f]{12}$"}
GROUP_ID = {"type": "string", "pattern": "^grp_[0-9a-f]{12}$"}
UNIT = {"type": "number", "minimum": 0, "maximum": 1}
TEXT_400 = {"type": "string", "minLength": 1, "maxLength": 400}
DIMENSION_NAMES = ("intensity", "readability", "quality", "relevance", "novelty", "emotion", "music_fit", "narrative")
DIMENSION = obj({"value": NULLABLE, "confidence": NULLABLE, "why": {"type": "string", "maxLength": 120}}, ("value", "confidence", "why"))
# places: the source and anchor of each member, so a group or relation is carried to the same moment under another recipe (its ids change).
PLACE = obj({"source": SOURCE_ID, "anchor": SECONDS}, ("source", "anchor"))
CANDIDATE = obj({"id": CANDIDATE_ID, "source": SOURCE_ID, "start": SECONDS, "end": SECONDS, "anchor": SECONDS, "setup": NULLABLE, "payoff": NULLABLE,
                 "aftermath": NULLABLE, "held": BOOL,   # aftermath: the anchor to the next silence; held: kept for a source outside the ranking
                 "dimensions": obj({name: DIMENSION for name in DIMENSION_NAMES}, DIMENSION_NAMES), "score": NULLABLE, "coverage": UNIT,
                 "energy_db": NULLABLE, "intensity_raw": NULLABLE, "reasons": {"type": "array", "maxItems": 6, "items": {"type": "string", "maxLength": 200}},
                 "observations": {"type": "array", "maxItems": 12, "items": {"type": "string", "maxLength": 80}},
                 "flags": {"type": "array", "maxItems": 12, "items": {"type": "string", "maxLength": 40}},
                 "rank": {"type": "integer", "minimum": 1, "maximum": 100000}},
                ("id", "source", "start", "end", "anchor", "dimensions", "score", "coverage", "reasons", "observations", "flags"))
DECISION = obj({"candidate": CANDIDATE_ID, "decision": strings("pin", "reject", "trim", "note"), "reason": TEXT_400, "by": strings("user", "agent"),
                "source": SOURCE_ID, "start": SECONDS, "end": SECONDS, "anchor": SECONDS, "carried_from": CANDIDATE_ID},
               ("candidate", "decision", "reason", "by", "source"))
GROUP = obj({"id": GROUP_ID, "members": {"type": "array", "minItems": 2, "maxItems": 8, "items": CANDIDATE_ID},
             "state": strings("duplicate", "uncertain", "replay", "alternate", "slowed"), "exact": BOOL, "visual": NULLABLE, "audio": NULLABLE,
             "places": {"type": "array", "maxItems": 8, "items": PLACE}},
            ("id", "members", "state", "exact", "visual", "audio"))
RELATION = obj({"a": CANDIDATE_ID, "b": CANDIDATE_ID, "kind": strings("replay", "alternate", "slowed"),
                "places": {"type": "array", "minItems": 2, "maxItems": 2, "items": PLACE}}, ("a", "b", "kind"))
SELECTION = obj({"brief": ID, "generation": {"type": "string", "minLength": 1, "maxLength": 64},
                 "recipe": strings("gaming@1", "cinematic@1", "vertical@1", "vlog@1"),
                 "weights": obj({name: UNIT for name in DIMENSION_NAMES}, DIMENSION_NAMES),
                 "sources": {"type": "array", "maxItems": 256, "items": SOURCE_ID},
                 "candidates": {"type": "array", "maxItems": 240, "items": CANDIDATE}, "decisions": {"type": "array", "maxItems": 128, "items": DECISION},
                 "groups": {"type": "array", "maxItems": 240, "items": GROUP}, "relations": {"type": "array", "maxItems": 32, "items": RELATION},
                 "pool": OPAQUE, "normalisation": TEXT_400,
                 "constraints": obj({"max_length_seconds": {"type": "number", "exclusiveMinimum": 0, "maximum": 3600}}, ("max_length_seconds",))},
                ("generation", "recipe", "weights", "sources", "candidates", "decisions", "groups", "relations", "pool", "normalisation"))

# An evidence document: a sheet, clip or frame file the user or an agent made, with the file span it shows. Observations name it by id.
EVIDENCE_DOC = {"source_id": {"type": "string", "pattern": "^src_[0-9a-f]{12}$"}, "kind": strings("sheet", "clip", "frame"), "path": TEXT,
                "sha256": SHA256, "source_sha256": SHA256,
                "start": SECONDS, "end": SECONDS, "bytes": {"type": "integer", "minimum": 0, "maximum": 2**53}, "modified_ns": {"type": "string", "pattern": "^[0-9]{1,20}$"}}

# The key of a blinded rating sheet (highlights.rating_sheet): which candidate and system each blind id stands for. It is stored apart from
# the sheet a person rates, so the key is never shown on the sheet.
RATING_ITEM = obj({"blind": {"type": "string", "pattern": "^rate_[0-9a-f]{10}$"}, "candidate": CANDIDATE_ID,
                   "systems": {"type": "array", "minItems": 1, "maxItems": 3, "items": strings("recipe", "chronological", "energy")},
                   "rank": {"type": "integer", "minimum": 1, "maximum": 100000}}, ("blind", "candidate", "systems"))

DOCUMENTS = {"annotation": (ANNOTATION, ("source_id", "source", "kind", "observations")),
             "evidence": (EVIDENCE_DOC, ("source_id", "kind", "path", "start", "end", "bytes", "modified_ns")),
             "selection":(SELECTION["properties"], ("generation", "recipe", "weights", "sources", "candidates", "decisions", "groups", "relations", "pool", "normalisation")),
             "rating": ({"selection": ID, "salt": {"type": "string", "pattern": "^[0-9a-f]{16}$"},
                         "key": {"type": "array", "maxItems": 60, "items": RATING_ITEM}}, ("selection", "salt", "key"))}
