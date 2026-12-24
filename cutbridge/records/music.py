"""Musical maps (lot F): pulse segments, gaps, sections and accents of one music file, in that file's own seconds."""

from ..schemas import TEXT, obj
from .common import CONFIDENCE, EVIDENCE, ID, IDENTITY, NUMBER, OPAQUE, SECONDS, UNIT, strings

BPM = {"type": "number", "minimum": 20, "maximum": 400}
BEATS = {"type": "integer", "minimum": 1, "maximum": 32}
MADE_BY = strings("measured", "inferred", "user", "agent")
# A segment has one constant pulse: beat k falls at first_beat + k * 60 / bpm while it lies in [start, end). first_beat is the first
# beat at or after start. downbeat is the index of the first beat that starts a bar, only when something supports it; without one,
# bars_unknown says why and beats_per_bar is only a default, never a measure.
SEGMENT = obj({"id": ID, "start": SECONDS, "end": SECONDS, "bpm": BPM, "first_beat": SECONDS, "beats_per_bar": BEATS,
               "downbeat": {"type": "integer", "minimum": 0, "maximum": 31}, "bars_unknown": TEXT, "score": NUMBER, "confidence": CONFIDENCE, "origin": MADE_BY,
               "alternatives": {"type": "array", "maxItems": 8, "items": obj({"bpm": BPM, "first_beat": SECONDS, "score": NUMBER,
                                                                             "relation": strings("half", "double", "triple", "two_thirds", "other")},
                                                                            ("bpm", "first_beat", "score", "relation"))}},
              ("id", "start", "end", "bpm", "first_beat", "confidence", "origin"))
GAP = obj({"start": SECONDS, "end": SECONDS, "reason": strings("silence", "no_stable_pulse", "too_short", "not_analysed")}, ("start", "end", "reason"))
PIN = obj({"id": ID, "kind": strings("beat", "downbeat", "phrase", "tempo", "section"), "time": SECONDS, "end": SECONDS, "bpm": BPM,
           "label": TEXT, "by": strings("user", "agent"), "text": TEXT}, ("id", "kind", "time", "by"))
SECTION_LABELS = ("intro", "verse", "pre_chorus", "chorus", "build_up", "drop", "break", "outro", "section")
SECTION = obj({"id": ID, "start": SECONDS, "end": SECONDS, "label": strings(*SECTION_LABELS), "group": TEXT, "confidence": CONFIDENCE,
               "origin": MADE_BY, "candidates": {"type": "array", "maxItems": 8, "items": obj({"label": strings(*SECTION_LABELS), "why": TEXT}, ("label", "why"))},
               "level_db": NUMBER, "balance_db": NUMBER, "evidence": {"type": "array", "maxItems": 8, "items": EVIDENCE}}, ("id", "start", "end", "label", "confidence", "origin"))
ACCENT = obj({"time": SECONDS, "strength": UNIT, "band": strings("low", "mid", "high", "full")}, ("time", "strength", "band"))
DOCUMENTS = {
    "music_map": ({"target": IDENTITY, "audio_stream": {"type": "integer", "minimum": 0, "maximum": 63}, "start": SECONDS, "end": SECONDS,
                   "segments": {"type": "array", "maxItems": 400, "items": SEGMENT}, "gaps": {"type": "array", "maxItems": 400, "items": GAP},
                   "pins": {"type": "array", "maxItems": 200, "items": PIN}, "sections": {"type": "array", "maxItems": 200, "items": SECTION},
                   "accents": {"type": "array", "maxItems": 1500, "items": ACCENT}, "recipe": OPAQUE},
                  ("target", "audio_stream", "start", "end", "segments", "gaps", "recipe")),
}
