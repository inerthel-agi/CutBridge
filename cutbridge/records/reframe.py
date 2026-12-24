"""The reframe proposal (lot G): one output format of one source, shot by shot, with the regions, focus evidence and keys it was made from.

Shots hold their keys in stored pixels (what VEGAS Pan/Crop reads) and their sampled path in display units as a fraction of the slide
(u: 0 at the first window position, 1 at the last). Regions in the source are fractions of the display; in the output, of the output.
"""

from ..schemas import TEXT, obj
from .common import BOOL, CONFIDENCE, EXACT, FILE, ID, NUMBER, SECONDS, UNIT, OPAQUE, SPAN, ROI, strings

FORMAT_NAMES = ("16:9", "9:16", "1:1", "4:5", "2.39:1")
KINDS = ("subject", "action", "hud", "crosshair", "webcam", "captions", "title", "face")
STATUSES = ("solved", "relaxed", "split", "infeasible", "review", "matte")   # split: more keys than VEGAS takes per event
POINT = obj({"at": SECONDS, "x": UNIT, "y": UNIT, "width": UNIT, "height": UNIT, "visible": BOOL}, ("at", "x", "y"))
REGION = obj({"id": ID, "kind": strings(*KINDS), "domain": strings("source", "output"), "hard": BOOL, "origin": strings("user", "agent", "metadata"),
              "certainty": CONFIDENCE, "span": SPAN, "rect": ROI, "points": {"type": "array", "maxItems": 256, "items": POINT}, "note": TEXT},
             ("id", "kind", "domain", "hard", "origin", "certainty"))
LIMITS = obj({"max_speed": {"type": "number", "exclusiveMinimum": 0, "maximum": 4}, "max_acceleration": {"type": "number", "exclusiveMinimum": 0, "maximum": 50},
              "dead_zone": {"type": "number", "minimum": 0, "maximum": 0.5}, "hold_seconds": {"type": "number", "minimum": 0, "maximum": 10}},
             ("max_speed", "max_acceleration", "dead_zone", "hold_seconds"))
KEY = obj({"t": EXACT, "x": NUMBER, "y": NUMBER, "width": NUMBER, "height": NUMBER}, ("t", "x", "y", "width", "height"))
SAMPLE = obj({"t": EXACT, "u": UNIT}, ("t", "u"))
PART = obj({"weights": {"type": "array", "maxItems": 256, "items": UNIT}, "distractors": {"type": "array", "maxItems": 256, "items": UNIT}},
           ("weights", "distractors"))                                                                # one part of a shot's time: its focus grid, row-major
SHOT = obj({"id": ID, "start": EXACT, "end": EXACT, "status": strings(*STATUSES), "matte": BOOL,
            "samples": {"type": "array", "maxItems": 96, "items": SAMPLE}, "keys": {"type": "array", "maxItems": 16, "items": KEY},
            "focus": obj({"chunks": {"type": "array", "maxItems": 4, "items": PART}}, ("chunks",)),
            "conflict": {"type": "array", "maxItems": 16, "items": ID}, "alternatives": {"type": "array", "maxItems": 16, "items": OPAQUE},
            "measure": OPAQUE, "notes": {"type": "array", "maxItems": 16, "items": TEXT}},
           ("id", "start", "end", "status", "matte", "samples", "keys", "focus", "measure"))
CHOICE = obj({"shot": ID, "choice": {"type": "string", "minLength": 1, "maxLength": 64}, "reason": TEXT}, ("shot", "choice"))
DOCUMENTS = {
    "reframe": ({"source": FILE, "geometry": obj({"width": {"type": "integer", "minimum": 1, "maximum": 32768}, "height": {"type": "integer", "minimum": 1, "maximum": 32768},
                                                  "rotation": {"type": "integer", "enum": [0, 90, 180, 270]}, "pixel_aspect": EXACT, "rate": {"type": "string", "pattern": "^[1-9][0-9]{0,6}/[1-9][0-9]{0,6}$"},
                                                  "display_width": EXACT, "display_height": EXACT, "variable_rate": BOOL},
                                                 ("width", "height", "rotation", "pixel_aspect", "rate", "display_width", "display_height")),
                 "format": obj({"name": strings(*FORMAT_NAMES), "identity": ID, "width": {"type": "integer", "minimum": 16, "maximum": 8192},
                                "height": {"type": "integer", "minimum": 16, "maximum": 8192}}, ("name", "identity", "width", "height")),
                 "limits": LIMITS, "step": {"type": "number", "minimum": 0.1, "maximum": 10}, "grid": obj({"columns": {"type": "integer", "minimum": 1, "maximum": 16},
                                                                                                          "rows": {"type": "integer", "minimum": 1, "maximum": 16}}, ("columns", "rows")),
                 "regions": {"type": "array", "maxItems": 64, "items": REGION}, "shots": {"type": "array", "maxItems": 120, "items": SHOT},
                 "metrics": OPAQUE, "baselines": OPAQUE, "review": {"type": "array", "maxItems": 64, "items": TEXT},
                 "choices": {"type": "array", "maxItems": 64, "items": CHOICE}},
                ("source", "geometry", "format", "limits", "step", "grid", "regions", "shots", "metrics", "baselines", "review", "choices")),
}
