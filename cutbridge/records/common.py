"""The primitives every document schema is written with, and the few shapes several of them share."""

from ..schemas import MAX_SECONDS, TEXT, obj

ID_PATTERN = "^[a-z0-9][a-z0-9_]{0,39}$"   # a subset of the effects engine's names ([a-z0-9_]{1,40})


def strings(*values):
    return {"type": "string", "enum": list(values)}


ID = {"type": "string", "pattern": ID_PATTERN}
IDS = {"type": "array", "maxItems": 64, "items": ID}
NOTES = {"type": "array", "maxItems": 64, "items": TEXT}
OPAQUE = {"type": "object"}   # stored as given, never interpreted (experimental, intention.fx, means.fx)
BOOL = {"type": "boolean"}
COUNT = {"type": "integer", "minimum": 0, "maximum": 100}
SECONDS = {"type": "number", "minimum": 0, "maximum": MAX_SECONDS}
FRAME = {"type": "integer", "minimum": 0, "maximum": 2**31 - 1}
REVISION = {"type": "string", "pattern": "^[0-9a-f]{16}$"}
RATE = {"type": "string", "pattern": "^[1-9][0-9]{0,6}/[1-9][0-9]{0,6}$"}
CONFIDENCE = strings("low", "medium", "high")
# modified_ns is a decimal string: JavaScript clients round integers above 2**53 (as for VEGAS event IDs).
FILE = obj({"path": TEXT, "bytes": {"type": "integer", "minimum": 0, "maximum": 2**53},
            "modified_ns": {"type": "string", "pattern": "^[0-9]{1,20}$"}}, ("path", "bytes", "modified_ns"))
UNIT = {"type": "number", "minimum": 0, "maximum": 1}
EXTENT = {"type": "number", "exclusiveMinimum": 0, "maximum": 1}
ROI = obj({"x": UNIT, "y": UNIT, "width": EXTENT, "height": EXTENT}, ("x", "y", "width", "height"))
SPAN = obj({"start": SECONDS, "end": SECONDS}, ("start", "end"))                     # source or timeline seconds
FRAMES = obj({"start": FRAME, "end": FRAME}, ("start", "end"))                        # timeline frames, end excluded
RANGE = obj({"domain": strings("source", "timeline", "render"), "start": FRAME, "end": FRAME}, ("domain", "start", "end"))
EVIDENCE = obj({"kind": strings("measure", "frame", "sheet", "clip", "fx_measures", "transcript", "user", "document"),
                "ref": TEXT}, ("kind", "ref"))
NUMBER = {"type": "number", "minimum": -2**53, "maximum": 2**53}

# Since 1.5.0.
SHA256 = {"type": "string", "pattern": "^[0-9a-f]{64}$"}
TOKEN = {"type": "string", "pattern": "^[0-9a-f]{32}$"}                               # a project token or a job
EXACT = {"type": "string", "pattern": "^-?[0-9]{1,15}(/[1-9][0-9]{0,11})?$"}          # exact seconds: "59/25" (clocks.text)
EVENT = {"type": "string", "pattern": "^[0-9]{1,19}$"}
LIST = {"type": "array", "maxItems": 2000, "items": OPAQUE}
ORIGIN = strings("user", "agent", "measured", "inferred", "metadata")                 # who or what a statement comes from
IDENTITY = obj({**FILE["properties"], "sha256": SHA256}, ("path", "bytes", "modified_ns", "sha256"))
