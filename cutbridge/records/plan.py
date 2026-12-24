"""The edit plan (lot E8-E14): an edit described without VEGAS, and the receipts of the parts of it that were applied.

Source times are exact seconds of the source file as text (clocks.text), destination times are frames of the plan's own timeline.
"""

from ..schemas import TEXT, obj
from .common import (BOOL, CONFIDENCE, EVENT, EVIDENCE, EXACT, FRAME, ID, IDS, NOTES, NUMBER, OPAQUE, RATE, REVISION, SHA256, TOKEN, UNIT, FILE, strings)

PIXELS = {"type": "integer", "minimum": 1, "maximum": 32768}
SPEED = {"type": "number", "minimum": 0.1, "maximum": 4}
DB = {"type": "number", "minimum": -60, "maximum": 12}
OFFSET = {"type": "integer", "minimum": -2**31, "maximum": 2**31 - 1}
CURVES = strings("linear", "fast", "slow", "smooth", "sharp")
INTERPOLATIONS = strings("linear", "hold", "slow", "fast", "smooth", "sharp")
SOURCE = obj({"key": ID, **FILE["properties"], "sha256": SHA256, "media": TEXT,          # media: its id in the workspace's index
              "duration": EXACT, "rate": RATE, "variable": BOOL, "width": PIXELS, "height": PIXELS, "video_start": EXACT, "audio_start": EXACT,
              "has_video": BOOL, "has_audio": BOOL, "still": BOOL}, ("key", "path", "bytes", "modified_ns"))
# order: position among the tracks of its own type, 0 on top, as vegas_add_clips counts video_track and audio_track.
TRACK = obj({"key": ID, "type": strings("video", "audio"), "order": {"type": "integer", "minimum": 0, "maximum": 31}, "name": TEXT,
             "role": strings("picture", "overlay", "titles", "adjustment", "dialogue", "music", "effects", "ambience"), "volume_db": DB},
            ("key", "type", "order", "role"))
FADE = obj({"frames": FRAME, "curve": CURVES, "transition": TEXT, "preset": TEXT}, ("frames",))
CROP_KEY = obj({"frame": FRAME, "x": NUMBER, "y": NUMBER, "width": NUMBER, "height": NUMBER, "interpolation": INTERPOLATIONS},
               ("frame", "x", "y", "width", "height"))                                    # frame from the item's start, source pixels, origin top-left
SPEED_KEY = obj({"frame": FRAME, "speed": {"type": "number", "minimum": -1, "maximum": 10}, "curve": CURVES}, ("frame", "speed"))
ANCHOR = obj({"source": EXACT, "target": EXACT, "what": TEXT, "origin": TEXT, "tolerance_frames": {"type": "integer", "minimum": 0, "maximum": 100}},
             ("source",))                                                                 # target: timeline seconds the source moment should play at
EFFECT = obj({"plugin": TEXT, "preset": TEXT, "parameters": {"type": "array", "maxItems": 32, "items": OPAQUE}, "why": TEXT}, ("plugin",))
ITEM = obj({"id": ID, "kind": strings("clip", "title", "solid"), "track": ID, "source": ID, "in": EXACT, "start": FRAME, "frames": {**FRAME, "minimum": 1},
            "speed": SPEED, "ramp": {"type": "array", "minItems": 1, "maxItems": 64, "items": SPEED_KEY}, "group": ID, "sequence": ID, "candidate": TEXT,
            "fade_in": FADE, "fade_out": FADE, "crop": {"type": "array", "minItems": 1, "maxItems": 16, "items": CROP_KEY}, "crop_replaces": BOOL,
            "gain_db": {"type": "number", "minimum": -60, "maximum": 0}, "mute": BOOL, "effects": {"type": "array", "maxItems": 16, "items": EFFECT},
            "text": TEXT, "font": TEXT, "size": NUMBER, "color": {"type": "array", "minItems": 3, "maxItems": 4, "items": UNIT},   # color: of a solid; black when omitted
            "anchor": ANCHOR, "purpose": TEXT, "why": TEXT, "mandatory": BOOL, "confidence": CONFIDENCE,
            "evidence": {"type": "array", "maxItems": 8, "items": EVIDENCE}, "event_id": EVENT,   # event_id: an event already on the timeline
            "asset": ID},                                                                       # the asset decision (asset_needs) that chose this clip's file
           ("id", "kind", "track", "start", "frames"))
SEQUENCE = obj({"id": ID, "start": FRAME, "end": FRAME, "role": TEXT, "purpose": TEXT}, ("id", "start", "end"))
DUCK = obj({"track": ID, "speech": {"type": "array", "minItems": 1, "maxItems": 2000, "items": obj({"start": FRAME, "end": FRAME}, ("start", "end"))},
            "depth_db": NUMBER, "attack": NUMBER, "hold": NUMBER, "release": NUMBER, "replaces": BOOL, "why": TEXT}, ("track", "speech"))
ENVELOPE = obj({"track": ID, "points": {"type": "array", "minItems": 1, "maxItems": 500, "items": obj({"frame": FRAME, "volume_db": DB}, ("frame", "volume_db"))},
                "replaces": BOOL, "why": TEXT}, ("track", "points"))
MARKER = obj({"frame": FRAME, "label": TEXT, "end": FRAME}, ("frame",))                    # with end: a region
EXPECTED = obj({"start": FRAME, "end": FRAME, "why": TEXT}, ("start", "end", "why"))
CUE = obj({"start": FRAME, "end": FRAME, "text": TEXT}, ("start", "end", "text"))
# Changes of events already on the timeline, for a plan that edits rather than builds. step is one vegas_batch step (OPAQUE here):
# edit_plan.validate_plan checks its action and every field against the batch schema (validate_step) at store, so an unknown action or
# field is refused before anything is stored. The rest of the plan is typed: exact clocks, frames and ids, no free-form instructions.
CHANGE = obj({"id": ID, "step": OPAQUE, "why": TEXT, "item": ID}, ("id", "step", "why"))
DOCUMENTS = {
    "edit_plan": ({"title": TEXT, "purpose": strings("build", "change", "repair", "format"),
                   "timeline": obj({"rate": RATE, "length": {**FRAME, "minimum": 1}, "width": PIXELS, "height": PIXELS, "origin": FRAME},
                                   ("rate", "length", "width", "height")),
                   "sources": {"type": "array", "maxItems": 500, "items": SOURCE}, "tracks": {"type": "array", "maxItems": 64, "items": TRACK},
                   "items": {"type": "array", "maxItems": 1500, "items": ITEM}, "sequences": {"type": "array", "maxItems": 200, "items": SEQUENCE},
                   "ducks": {"type": "array", "maxItems": 16, "items": DUCK}, "envelopes": {"type": "array", "maxItems": 32, "items": ENVELOPE},
                   "markers": {"type": "array", "maxItems": 500, "items": MARKER}, "subtitles": obj({"cues": {"type": "array", "minItems": 1, "maxItems": 500, "items": CUE},
                                                                                                    "style": OPAQUE}, ("cues",)),
                   "changes": {"type": "array", "maxItems": 640, "items": CHANGE},
                   "gaps": {"type": "array", "maxItems": 200, "items": EXPECTED},           # picture gaps that are meant
                   "exceptions": NOTES, "constraints": NOTES, "protections": IDS,
                   # Versions of what the plan was made from: a newer one makes the plan stale (edit_plan.stale).
                   "inputs": obj({"brief": ID, "story": ID, "selection": ID, "music_map": ID, "music_start": EXACT, "kit": ID, "reframe": ID, "parent": ID,
                                  "variant": ID, "repair": ID, "index_generation": TEXT}),
                   "history": {"type": "array", "maxItems": 200, "items": obj({"what": TEXT, "why": TEXT, "from": ID}, ("what",))}},
                  ("title", "purpose", "timeline", "sources", "tracks", "items", "inputs")),
    # One transaction of a plan that was sent to VEGAS: exactly one job, one undo entry. Written before it is sent and again when it ends.
    "execution": ({"plan": ID, "version": ID, "unit": {"type": "integer", "minimum": 0, "maximum": 1000}, "units": {"type": "integer", "minimum": 1, "maximum": 1001},
                   "steps_sha256": SHA256, "step_items": {"type": "array", "maxItems": 64, "items": IDS},
                   "step_actions": {"type": "array", "maxItems": 64, "items": {"type": "string", "maxLength": 40}},   # aligned with step_items
                   "project_token": TOKEN, "revision_before": REVISION,
                   "project_path": {"type": "string", "minLength": 1, "maxLength": 1024}, "preview_id": TOKEN, "job_id": TOKEN, "authorized": obj({"by": strings("user", "policy"), "text": TEXT, "policy": ID, "partial_ok": BOOL}, ("by", "text")),
                   "reported_by": strings("agent"),   # the calling agent reports the person's words; they are not verified
                   "state": strings("submitted", "completed", "failed", "refused", "interrupted", "unknown"), "revision_after": REVISION,
                   "verdict": strings("ready", "partial", "blocked"), "protection_exception": {"type": "string", "pattern": "^ex_[0-9a-f]{12}$"},
                   "bindings": OPAQUE, "readback": OPAQUE, "undo": strings("available", "used", "refused"), "error": TEXT, "share": UNIT},
                  ("plan", "unit", "units", "steps_sha256", "project_token", "revision_before", "state")),
    # A dry run of one unit: what VEGAS forecast for the steps, against the project token and revision it read. Never an approval.
    "preview": ({"plan": ID, "unit": {"type": "integer", "minimum": 0, "maximum": 1000}, "units": {"type": "integer", "minimum": 1, "maximum": 1001},
                 "steps_sha256": SHA256, "preview_id": TOKEN, "project_token": TOKEN, "project_path": {"type": "string", "minLength": 1, "maxLength": 1024},
                 "revision": REVISION, "verdict": strings("ready", "partial", "blocked"), "steps": {"type": "integer", "minimum": 0, "maximum": 64},
                 "after_change": REVISION,   # the project had changed since the unit before: the caller looked at this revision first
                 "policy": OPAQUE, "forecast": OPAQUE},
                ("plan", "unit", "units", "steps_sha256", "preview_id", "project_token", "revision", "verdict", "steps", "forecast")),
}
