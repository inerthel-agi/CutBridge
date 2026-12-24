"""Closed MCP tool schemas and validation without external dependencies."""

import math
import os
import re
from pathlib import Path

SERVER_ROOT = Path(__file__).resolve().parent.parent  # the CutBridge folder
MAX_SECONDS = 2592000  # Protocol.Seconds/Number ceiling in vegas/Protocol.cs
MAX_EVENT_ID = 2**63 - 1
MEDIA_EXTENSIONS = frozenset(".mp4 .mov .mxf .avi .mkv .webm .m4v .mts .m2ts .mpg .mpeg .wmv .wav .mp3 .flac .aac .m4a .ogg .aiff .aif .wma .png .jpg .jpeg .gif .bmp .tif .tiff .webp".split())
# Downloads may also be subtitles, fonts and LUTs; nothing executable, scriptable or archive-like.
DOWNLOAD_EXTENSIONS = MEDIA_EXTENSIONS | frozenset(".srt .vtt .ttf .otf .cube".split())
RESERVED_NAMES = frozenset("CON PRN AUX NUL COM1 COM2 COM3 COM4 COM5 COM6 COM7 COM8 COM9 LPT1 LPT2 LPT3 LPT4 LPT5 LPT6 LPT7 LPT8 LPT9".split())


class ToolError(ValueError):
    """An input or local bridge error safe to report to the client."""


def obj(properties, required=(), **extra):
    return {"type": "object", "properties": properties, **({"required": list(required)} if required else {}),
            "additionalProperties": False, **extra}


TEXT = {"type": "string", "minLength": 1, "maxLength": 4096}
PATH = {**TEXT, "description": "Absolute local path."}
TIME = {"type": "number", "minimum": 0, "maximum": MAX_SECONDS}
DURATION = {"type": "number", "exclusiveMinimum": 0, "maximum": MAX_SECONDS}
INDEX = {"type": "integer", "minimum": 0, "maximum": 100000}
FRAME = {"type": "integer", "minimum": 0, "maximum": 2147483647}
TRACK = {"type": "integer", "minimum": 0, "maximum": 31}
BOOL = {"type": "boolean"}
EVENT_ID = {"type": "string", "pattern": "^[0-9]{1,19}$",
            "description": "From get_project; survives insertions and deletions."}
EVENT = {"event_id": EVENT_ID,
         "track_index": {**INDEX, "description": "Absolute, as in get_project."},
         "event_index": INDEX}
# A command prepared on another project or timeline state is refused unchanged. expected_revision is
# required when the target is an index (see INDEX_TARGETED).
DIRECTION_ID = {"type": "string", "pattern": "^[a-z0-9][a-z0-9_]{0,39}$"}
GUARD = {"project_token": {"type": "string", "pattern": "^[0-9a-f]{32}$"},
         "expected_revision": {"type": "string", "pattern": "^[0-9a-f]{16}$",
                               "description": "Required for index targeting."}}
# The full parameter schema is advertised once (vegas_add_effect); other tools point to it and validate_tool applies it.
SHARED_PARAMETERS = {"type": "array", "maxItems": 32, "items": {"type": "object", "description": "As in vegas_add_effect parameters."}}
CURVE = {"type": "string", "enum": ["linear", "fast", "slow", "smooth", "sharp"]}
EDIT = {"start": TIME, "duration": DURATION, "offset": TIME, "mute": BOOL,
        "fade_in": TIME, "fade_out": TIME, "fade_in_curve": CURVE, "fade_out_curve": CURVE,
        "resample_mode": {"type": "string", "enum": ["project", "smart", "force", "disable", "optical_flow"]},
        "gain_db": {"type": "number", "minimum": -60, "maximum": 0, "description": "Attenuation only (VEGAS refuses a positive gain); raise quiet clips with normalize."}, "normalize": BOOL}
PAGE = {"offset": {"type": "integer", "minimum": 0, "maximum": 10000000},
        "limit": {"type": "integer", "minimum": 1, "maximum": 500},
        "track_indices": {"type": "array", "items": INDEX, "minItems": 1, "maxItems": 256},
        "start": TIME, "end": DURATION,
        "detail": {"type": "boolean", "default": False,
                   "description": "Add audio track volume and envelope, video track compositing and per-event motion keyframes."},
        "event_ids": {"type": "array", "items": {"type": "string", "pattern": "^[0-9]{1,19}$"}, "minItems": 1, "maxItems": 100,
                      "description": "Only these events."},
        "summary": {"type": "boolean", "default": False, "description": "Every track with its counts and span, no event list."}}
DB = {"type": "number", "minimum": -60, "maximum": 12}
JOB_ID = {"type": "string", "pattern": "^[0-9a-f]{32}$"}
FADE = {**TIME, "description": "Applied to the video and audio events of this clip; for an audio-only fade use vegas_edit_event on the audio event_id."}
CLIP = obj({"path": PATH, "start": TIME, "duration": DURATION, "offset": TIME,
            "video_track": {**TRACK, "description": "0-based position among non-adjustment video tracks; not the absolute track_index of get_project. Created if missing."},
            "audio_track": {**TRACK, "description": "0-based position among audio tracks; not the absolute track_index of get_project. Created if missing."},
            "include_audio": {**BOOL, "default": True, "description": "Also add the first audio stream as a grouped audio event."},
            # The connector refuses blank names; refuse them here before a whole batch is queued.
            "name": {"type": "string", "minLength": 1, "maxLength": 512, "pattern": r"[\s\S]*\S[\s\S]*"}, "fade_in": FADE,
            "fade_out": FADE,
            "alpha": {"type": "string", "enum": ["none", "straight", "premultiplied"],
                      "description": "Media alpha mode, shared by every event of this file. VEGAS 23 reads ProRes 4444 alpha as opaque unless set."}},
           ("path", "start", "duration"))

NUMBER = {"type": "number", "minimum": -1000000, "maximum": 1000000}
FRACTION = {"type": "number", "minimum": 0, "exclusiveMaximum": 1}
SPAN = {"type": "number", "exclusiveMinimum": 0, "maximum": 1}
SIZE = {"type": "number", "minimum": 1, "maximum": 100000}
LUFS = {"type": "number", "minimum": -70, "maximum": 0}
COORD = {"type": "number", "minimum": -100000, "maximum": 100000}
INTERPOLATION = {"type": "string", "enum": ["linear", "hold", "slow", "fast", "smooth", "sharp"], "default": "linear"}
CROP = obj({"x": FRACTION, "y": FRACTION, "width": SPAN, "height": SPAN}, ("x", "y", "width", "height"))
LUMA = {"type": "number", "minimum": 0, "maximum": 255}
MARGIN = {"type": "number", "minimum": 0, "maximum": 0.5}
SHIFT = {"type": "number", "minimum": -MAX_SECONDS, "maximum": MAX_SECONDS}
WITHIN = obj({"start": TIME, "end": DURATION}, ("start", "end"))
# vegas_set_audio duck, advertised short and checked in full by validate_tool; cutbridge/ducking.py turns it into an envelope.
DUCK = obj({"speech": {"type": "array", "minItems": 1, "maxItems": 2000,   # transcribe cues fit as they are: their text is not used
                       "items": obj({"start": TIME, "end": DURATION, "text": {"type": "string"}}, ("start", "end"))},
            "shift": SHIFT, "within": WITHIN,
            "depth_db": {"type": "number", "minimum": -60, "maximum": -1, "default": -12},
            "attack": {"type": "number", "minimum": 0.01, "maximum": 5, "default": 0.15},
            "hold": {"type": "number", "minimum": 0, "maximum": 10, "default": 0.2},
            "release": {"type": "number", "minimum": 0.01, "maximum": 10, "default": 0.8}}, ("speech",))
PARAMETER = obj({"name": TEXT, "number": NUMBER, "boolean": BOOL, "choice": TEXT, "text": TEXT,
                 "color": {"type": "array", "items": {"type": "number", "minimum": 0, "maximum": 1}, "minItems": 3, "maxItems": 4},
                 "point": {"type": "array", "items": NUMBER, "minItems": 2, "maxItems": 2},
                 "keyframes": {"type": "array", "minItems": 1, "maxItems": 64, "items": obj(
                     {"time": TIME, "number": NUMBER,
                      "interpolation": {"type": "string", "enum": ["linear", "hold", "slow", "fast", "smooth", "sharp"], "default": "linear"}},
                     ("time", "number"))}},
                ("name",), minProperties=2, maxProperties=2)

# cutbridge_check_render expect, advertised once; cutbridge_quality_check points to it and validate_tool applies it.
EXPECT = obj({"duration": DURATION, "width": SIZE, "height": SIZE, "fps": {"type": "number", "minimum": 1, "maximum": 240},
              "max_black_seconds": TIME, "allowed_black": {"type": "array", "maxItems": 50, "items": obj({"start": TIME, "end": DURATION}, ("start", "end"))},
              "lufs_min": LUFS, "lufs_max": LUFS, "max_av_end_delta_seconds": TIME,
              "true_peak_max": {"type": "number", "minimum": -30, "maximum": 3},
              "cuts": {"type": "array", "items": TIME, "maxItems": 200, "description": "Times of hard cuts, each found within one frame"},
              "frames": {"type": "array", "maxItems": 64, "items": obj({"time": TIME, "min_luma": LUMA, "max_luma": LUMA,
                                                                      "max_white_percent": {"type": "number", "minimum": 0, "maximum": 100}}, ("time",))}})
# What the edit means to do, in file seconds: a declared span is never reported as a fault. Advertised short, checked in full by validate_tool.
SPANS = {"type": "array", "maxItems": 100, "items": obj({"start": TIME, "end": DURATION}, ("start", "end"))}
INTENT = obj({"silence": SPANS, "still": SPANS, "dark": SPANS, "bright": SPANS,
              "flashes": {"type": "array", "maxItems": 200, "items": TIME},
              "borders": BOOL, "off_beat": BOOL})
QUALITY_DOMAINS = ("integrity", "video", "audio", "sync", "editing", "effects", "direction", "intent", "human")
QUALITY_SEVERITIES = ("blocker", "warning", "info")
FX_VARIANTS = {"type": "array", "minItems": 2, "maxItems": 4, "items": {"type": "object", "description": "{level?, params?} in place of the last chain item's."}}
FX_VARIANT = obj({"level": {"type": "string", "pattern": "^[a-z0-9_]{1,40}$"}, "params": {"type": "object"}})   # checked in full by validate_tool
FX_CHAIN = {"type": "array", "minItems": 1, "maxItems": 8,
            "items": obj({"effect": {"type": "string", "pattern": "^[a-z0-9_]{1,40}$"}, "level": {"type": "string", "pattern": "^[a-z0-9_]{1,40}$"},
                          "anchor_frame": {"type": "integer", "minimum": -100000, "maximum": 100000, "default": 0,
                                           "description": "Frame of the range the effect is timed from."},
                          "params": {"type": "object", "description": "Number, boolean, #rrggbb, or a curve [[frame, value, linear|smooth|hold], ...]."}},
                         ("effect",))}
# Read-only tools never change the project or any file. get_project, list_renderers and list_effects go
# through the VEGAS job queue (they occupy the job slot) but do not touch the project. probe_media is
# excluded: VEGAS may add references to its media pool. Media tools (ffprobe/ffmpeg) are excluded on
# purpose: they write cache files next to the mailbox.
READ_ONLY_TOOLS = frozenset(("cutbridge_status", "cutbridge_job_status", "cutbridge_list_media",
                             "vegas_get_project", "vegas_list_renderers", "vegas_list_effects"))
DESTRUCTIVE_TOOLS = frozenset(("vegas_delete_event", "vegas_undo_last", "vegas_render", "vegas_save_project",
                               "vegas_cancel_render", "cutbridge_master_audio", "cutbridge_interpolate", "vegas_new_project", "vegas_open_project",
                               "cutbridge_memory"))   # memory: delete removes one of the user's cases


def tool(name, description, schema):
    read_only = name in READ_ONLY_TOOLS
    annotations = {"openWorldHint": name == "cutbridge_download_asset"}   # MCP defaults: readOnlyHint false, the other two true
    if read_only:
        annotations["readOnlyHint"] = True
    else:
        annotations["destructiveHint"] = name in DESTRUCTIVE_TOOLS
    return {"name": name, "description": description, "inputSchema": schema, "annotations": annotations}


# The editorial tools (1.5.0): (module, description, actions). Their requests are advertised short and checked in full by editorial.check.
EDITORIAL = {
    "cutbridge_project_context": ("context", "Resume an edit from its workspace: recorded state, decisions, pending work, next eligible action. live compares it with VEGAS. Resumes and replays nothing.",
                                  ("summary", "editorial", "technical", "pending", "full", "live", "jobs", "handoff", "next", "answers")),
    "cutbridge_brief": ("brief", "Turn a request into requirements, assumptions and unknowns; constraint ledger, questions worth asking, mode gates and budgets.",
                        ("draft", "store", "ledger", "questions", "gates", "budget", "spend", "seal", "amend")),
    "cutbridge_index": ("index", "Local, resumable index of the footage: roots, clocks, shots, sound, speech, observations. Rebuildable; sources are only read.",
                        ("scan", "analyze", "status", "cancel", "sources", "coverage", "recheck", "review_plan", "observe", "evidence", "transcript", "costs", "purge", "rebuild")),
    "cutbridge_search": ("search", "Search the index by time, source, picture, sound, words and labels, with reasons and coverage.",
                         ("query", "parse", "inspect")),
    "cutbridge_highlights": ("highlights", "Rank candidate moments with setup and payoff, by genre, with reasons; keep, reject or trim them.",
                             ("rank", "shortlist", "inspect", "decide", "duplicates", "evaluate", "rating_sheet")),
    "cutbridge_story": ("story", "Outline, frame budget, intensity curve and order of the chosen moments; critique of the structure.",
                        ("outline", "allocate", "curve", "arrange", "critique", "store")),
    "cutbridge_music_map": ("music", "Tempo that changes, phase, sections, pins; place an action on a beat, ramps, music under voice, sync measured after export.",
                            ("analyze", "get", "beats", "pin", "label", "assign", "align", "ramp", "mix", "measure")),
    "cutbridge_edit_plan": ("edit_plan", "Edit plan independent of VEGAS: validate, compile to guarded batches, forecast, apply one authorized unit, read back.",
                            ("store", "validate", "compile", "preview", "apply", "reconcile", "status")),
    "cutbridge_reframe": ("reframe", "Moving crops for 9:16, 1:1, 4:5, 16:9, 2.39:1 that keep required regions, or say why they cannot.",
                          ("inspect", "propose", "alternatives", "compile", "formats", "verify")),
    "cutbridge_variants": ("variants", "Independent treatments of one edit: fork, sketch, blind A/B review, adopt or combine.",
                           ("directions", "fork", "generate", "trim", "sketch", "review", "reveal", "compare", "adopt", "combine", "excerpt", "refuse", "list")),
    "cutbridge_reference": ("references", "Measure a reference video, choose the traits to follow, draft a kit, explain departures.",
                            ("add", "measure", "compare", "select", "kit", "departures", "list")),
    "cutbridge_revision_compare": ("revision_compare", "What changed between two versions of an edit: expected, unexpected, missing, unresolved.",
                                   ("capture", "compare", "inspect", "files", "list")),
    "cutbridge_protect": ("protection", "Protect sequences: locked, timing, visual, audio, content or review_required. Says whether the connector enforces it.",
                          ("declare", "bind", "status", "impact", "exception", "amend", "release")),
    "cutbridge_repair": ("repair", "From audit findings to proposed fixes: classify, propose, preview, apply an authorized one, verify, stop loops.",
                         ("classify", "propose", "critique", "preview", "apply", "verify", "status")),
    "cutbridge_assets": ("asset_needs", "Creative needs matched with local files in named folders: provenance, declared rights, history. No download.",
                         ("need", "scan", "declare", "match", "inspect", "decide", "list")),
}


def editorial_tool(name):
    _module, description, actions = EDITORIAL[name]
    return tool(name, f"{description} help lists fields.",
                obj({"action": {"type": "string", "enum": [*actions, "help"]}, "workspace": PATH, "request": {"type": "object"},
                     "cursor": {"type": "string", "maxLength": 64}, "limit": {"type": "integer", "minimum": 1, "maximum": 200}}, ("action",)))


TOOLS = [
    tool("cutbridge_report_session", "Declare this session's model or client label for the VEGAS window. Call again after each model switch. Only report an identity you actually know; clear with an empty string after an unknown model switch. Declarations are not verification.",
         obj({"model": {"type": "string", "maxLength": 160},
              "client_label": {"type": "string", "maxLength": 160}}, minProperties=1)),
    tool("cutbridge_status", "Check VEGAS connector (live fields only online).", obj({})),
    tool("cutbridge_job_status", "Poll a submitted job. Never automatically retry a failed edit.",
         # The cap keeps the single-threaded MCP session responsive (docs/protocol.md "Inline wait").
         obj({"job_id": {"type": "string", "pattern": "^[0-9a-f]{32}$"},
              "wait_seconds": {"type": "number", "minimum": 0, "maximum": 50, "description": "Wait this long for a terminal state before answering."}},
             ("job_id",))),
    tool("cutbridge_list_media", "List media files (.veg with projects=true) in a directory, no symlinks; match filters names. Next page: pass next_offset and token.",
         obj({"directory": PATH, "recursive": {**BOOL, "default": False}, "projects": {**BOOL, "default": False},
              "limit": {"type": "integer", "minimum": 1, "maximum": 500, "default": 100}, "offset": {"type": "integer", "minimum": 0, "maximum": 2000},
              "sort": {"type": "string", "enum": ["path", "newest"]}, "match": {"type": "string", "maxLength": 200}, "token": {"type": "string"}}, ("directory",))),
    tool("cutbridge_download_asset", "Download a direct public HTTPS asset and record supplied source and rights metadata. This does not verify a license. Returns a job to poll.",
         obj({"url": TEXT, "destination": PATH, "source": TEXT,
              "author": {"type": "string", "maxLength": 4096}, "license": TEXT,
              "credits": {"type": "string", "maxLength": 16384},
              "user_selected": {**BOOL, "default": False},
              "max_bytes": {"type": "integer", "minimum": 1,
                            "maximum": 536870912, "default": 104857600}},
             ("url", "destination", "source", "author", "license", "credits"))),
    tool("cutbridge_media_info", "Verified ffprobe metadata: container, duration, streams (codec, size, real fps, variable_rate, audio layout, tags, disposition). Cached.",
         obj({"path": PATH}, ("path",))),
    tool("cutbridge_extract_frame", "Write one JPEG/PNG still at a timecode (seconds) to the media cache and return its path, size and the observed frame time. A sample for you to look at, not an analysis of the content.",
         obj({"path": PATH, "time": TIME, "width": {"type": "integer", "minimum": 64, "maximum": 1920, "default": 960},
              "format": {"type": "string", "enum": ["jpg", "png"], "default": "jpg"}}, ("path", "time"))),
    tool("cutbridge_contact_sheet", "Contact sheet (max 36 tiles) with burned timecodes and observed times: count frames spread over [start, end), or consecutive frames at fps (1-30, not with count) with next_start and per-tile audio levels_db (dBFS). Grey filler; repeated_tiles warns on repeats. Optional output (.jpg) saves outside cache. Samples, not a viewing.",
         obj({"path": PATH, "start": TIME, "end": DURATION, "count": {"type": "integer", "minimum": 1, "maximum": 36, "default": 16},
              "fps": {"type": "number", "minimum": 1, "maximum": 30},
              "columns": {"type": "integer", "minimum": 1, "maximum": 8, "default": 4},
              "tile_width": {"type": "integer", "minimum": 64, "maximum": 640, "default": 320}, "labels": {**BOOL, "default": True},
              "output": PATH},
             ("path",))),
    tool("cutbridge_check_render", "Check every render: duration, A/V ends (warn >40 ms, fail >100 ms unless overridden), frames, decode errors, black intervals, loudness. Clean only if ok and no black outside expect.allowed_black. Poll the job if background=true.",
         obj({"path": PATH, "background": BOOL, "black_min_duration": {"type": "number", "minimum": 0, "maximum": 10},
              "expect": EXPECT}, ("path",))),
    tool("cutbridge_quality_check", "One audit of a rendered file: delivery, picture, sound, sync and editing, plus the timeline when preflight_job_id and render_job_id are given. "
         "Returns a verdict (pass, review, fail, incomplete), coverage (each check done or not, and why) and findings with time, frame, value, limit and next step. "
         "workspace keeps it: read it back with audit (no decoding), page with offset. Works with VEGAS closed. Background job if background=true. "
         "A pass is technical, never an approval. docs/quality-check.md.",
         obj({"path": PATH, "workspace": PATH,
              "expect": {"type": "object", "description": "As cutbridge_check_render expect."},
              "intent": {"type": "object", "description": "What is meant, in file seconds: silence, still, dark, bright [{start,end}], flashes [time], borders, off_beat."},
              "music": obj({"path": PATH, "start": TIME}, ("path",)),
              "stems": {"type": "array", "minItems": 1, "maxItems": 8, "items": obj({"path": PATH, "role": {"type": "string", "enum": ["speech", "music", "effects"]}}, ("path", "role"))},
              "preflight_job_id": JOB_ID, "render_job_id": JOB_ID, "background": BOOL,
              "audit": DIRECTION_ID, "audit_key": {"type": "string", "pattern": "^[0-9a-f]{24}$", "description": "From the first page: refused if the audit changed."},
              "offset": {"type": "integer", "minimum": 0, "maximum": 100000}, "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
              "domain": {"type": "string", "enum": list(QUALITY_DOMAINS)}})),
    tool("cutbridge_audio_levels","RMS loudness (dBFS) per window over a range: the eight loudest windows and min/max; every window with series=true. Window automatic (range/1000, 1-60 s) unless given; audio_stream is the audio rank. Does not identify speech or events.",
         obj({"path": PATH, "start": TIME, "end": DURATION, "window": {"type": "number", "minimum": 0.1, "maximum": 60},
              "audio_stream": {"type": "integer", "minimum": 0, "default": 0}, "series": BOOL},
             ("path",))),
    tool("cutbridge_frame_stats", "Measure frames at up to 64 times in one pass: luma mean/spread, black and white pixel percents, saturation, sharpness. crop is a fraction of the frame. "
         "grid [columns, rows] adds detail, contrast and motion per cell and the 9:16 window holding most of them. Numbers, not a viewing.",
         obj({"path": PATH, "times": {"type": "array", "items": TIME, "minItems": 1, "maxItems": 64},
              "crop": CROP, "grid": {"type": "array", "minItems": 2, "maxItems": 2, "items": {"type": "integer", "minimum": 1, "maximum": 16}}},
             ("path", "times"))),
    tool("cutbridge_loudness", "EBU R128 integrated loudness, loudness range and true peak of the first audio stream, for the file or per [start, end) range (max 50).",
         obj({"path": PATH, "ranges": {"type": "array", "items": obj({"start": TIME, "end": DURATION}, ("start", "end")),
                                       "minItems": 1, "maxItems": 50}}, ("path",))),
    tool("cutbridge_master_audio", "Write a copy whose first audio stream meets target_lufs and true_peak_max (measured after AAC encoding, up to 4 passes); video is copied. The source is never written. Check ok and problems.",
         obj({"path": PATH, "output": PATH, "target_lufs": {"type": "number", "minimum": -30, "maximum": -5, "default": -14},
              "true_peak_max": {"type": "number", "minimum": -6, "maximum": 0, "default": -1}, "overwrite": {**BOOL, "default": False}},
             ("path", "output"))),
    tool("cutbridge_frame_sheet", "Sheet of chosen frames {path, time, crop?, label?} (max 36, files may differ) in 16:9 cells, labelled. Returns path and tile times. "
         "guides draws thirds and the share of each side you reserve ({} = thirds). Optional output (.jpg) saves a copy outside the cache. Frames are samples, not an understanding.",
         obj({"items": {"type": "array", "minItems": 1, "maxItems": 36,
                        "items": obj({"path": PATH, "time": TIME, "crop": CROP, "label": {"type": "string", "minLength": 1, "maxLength": 80}}, ("path", "time"))},
              "columns": {"type": "integer", "minimum": 1, "maximum": 8, "default": 4},
              "tile_width": {"type": "integer", "minimum": 64, "maximum": 640, "default": 320}, "labels": {**BOOL, "default": True},
              "guides": obj({"top": MARGIN, "right": MARGIN, "bottom": MARGIN, "left": MARGIN}), "output": PATH}, ("items",))),
    tool("cutbridge_interpolate", "Write a copy at factor x the frame rate (RIFE on the GPU; audio copied, source never written). factor 2, 3, 4 or 6; omit for live "
         "panel choice (Off/offline refuses). Background job: poll cutbridge_job_status. Needs RIFE (user-installed). Generated frames can smear fast motion, text "
         "and HUD; most players cap at 60 fps; codec h264 opens on more devices (auto prefers HEVC).",
         obj({"path": PATH, "output": PATH, "factor": {"type": "integer", "minimum": 2, "maximum": 6, "description": "2, 3, 4 or 6"},
              "overwrite": {**BOOL, "default": False}, "codec": {"type": "string", "enum": ["auto", "h264", "hevc"], "default": "auto"}},
         ("path", "output"))),
    tool("cutbridge_fx_preview", "Preview in-house GLSL shaders (GPU via FFmpeg) in the media cache: frame strip (max 36) or H.264 clip (output clip, max 600). "
         "beside shows another range next to it. checks report edge black and out-of-window changes; compile errors include line numbers. "
         "No arguments: list effects (and lut, a .cube file), parameters and levels. variants: one labelled strip row per setting. "
         "Read-only on source. A sample, not an approval.",
         obj({"source": PATH, "start": TIME, "chain": FX_CHAIN, "variants": FX_VARIANTS,
              "frames": {"type": "integer", "minimum": 1, "maximum": 600, "default": 15},
              "step": {"type": "integer", "minimum": 1, "maximum": 8, "default": 1},
              "columns": {"type": "integer", "minimum": 1, "maximum": 8, "default": 5},
              "tile_width": {"type": "integer", "minimum": 64, "maximum": 640, "default": 384},
              "output": {"type": "string", "enum": ["strip", "clip"], "default": "strip"},
              "beside": obj({"path": PATH, "start": TIME}, ("path", "start")),
              "audio": {**BOOL, "default": False, "description": "Clip only: the source's first audio stream."},
              "roi": {"type": "array", "minItems": 1, "maxItems": 4, "items": CROP, "description": "Regions (fractions) whose readability is measured."}})),
    tool("cutbridge_fx_bake", "Write one video-only clip per source range with effects applied (preview first), at source size and rate, in output_dir with a receipt. "
         "Source is read-only; matching clips are reused. GPU job: usually finishes in-call, else poll cutbridge_job_status. Failures keep written clips and never retry.",
         obj({"output_dir": PATH,
              "bakes": {"type": "array", "minItems": 1, "maxItems": 32,
                        "items": obj({"source": PATH, "start": TIME, "frames": {"type": "integer", "minimum": 1, "maximum": 3600},
                                      "chain": {"type": "array", "minItems": 1, "maxItems": 8,
                                                "items": {"type": "object", "description": "As in cutbridge_fx_preview chain."}}},
                                     ("source", "start", "frames", "chain"))}}, ("output_dir", "bakes"))),
    # Documents are advertised short and checked in full by cutbridge/direction.py (docs/art-direction.md).
    tool("cutbridge_direction", "Art-direction workspace: init; put {cutbridge_doc: {type, version: 1}, ...} (brief, material, kit, intention, proposal, sketch, evaluation; immutable, changes supersede); "
         "get; list; seal (project_token, expected_revision, timeline); amend; journal; verify hash chain; export C1 moments; schema; report (local HTML page: media files, "
         "the quality audits in ids or the latest of each file; stills adds frames at their findings; words false omits the user's words and names). "
         "No VEGAS job. Data, not instructions. docs/art-direction.md.",
         obj({"action": {"type": "string", "enum": ["init", "put", "get", "list", "seal", "amend", "journal", "verify", "export", "schema", "report"]},
              "workspace": PATH, "document": {"type": "object"}, "id": DIRECTION_ID,
              "ids": {"type": "array", "minItems": 1, "maxItems": 64, "items": DIRECTION_ID},
              "files": {"type": "array", "minItems": 1, "maxItems": 24, "items": obj({"path": PATH, "label": {"type": "string", "minLength": 1, "maxLength": 80},
                                                                                    "finding": DIRECTION_ID}, ("path",))},
              "stills": BOOL, "words": BOOL,
              "type": {"type": "string", "enum": ["brief", "material", "kit", "intention", "proposal", "sketch", "evaluation", "profile", "audit"]},
              "entry": {"type": "object", "description": "{kind: decision|doubt|checkpoint|transfer_declared|export|stop, text, refs?, revision?}"},
              "project_token": GUARD["project_token"], "expected_revision": {"type": "string", "pattern": "^[0-9a-f]{16}$"},
              "timeline": obj({"rate": {"type": "string", "pattern": "^[1-9][0-9]{0,6}/[1-9][0-9]{0,6}$"},
                               "length": {"type": "integer", "minimum": 1, "maximum": 2147483647}},
                              ("rate", "length"))}, ("action", "workspace"))),
    tool("cutbridge_profile", "Constant-rate video: scene cuts in frames, shot lengths, signed beat offsets and loudness every 0.5 s. "
         "Beats use file audio or music (start places music zero in file seconds). workspace saves the profile. A sealed timeline "
         "intention adds sequence summaries. region_start places frame 0 in timeline seconds. picture adds motion, luma, saturation and palette. Poll background jobs.",
         obj({"path": PATH, "threshold": {"type": "number", "minimum": 0, "maximum": 100}, "music": obj({"path": PATH, "start": TIME}, ("path",)),
              "workspace": PATH, "intention": DIRECTION_ID, "region_start": TIME, "picture": BOOL, "background": BOOL}, ("path",))),
    tool("cutbridge_evidence", "Cached files labelled by source frame (from 0). clip: up to 600 output frames, fps up to source rate, crop, beside by elapsed time, "
         "left audio only. Slow speed excludes fps and audio. cuts: 2*around+1 per cut, with luma, step across the cut and offset to music beats. score: cuts, beats, loudness and shots (picture: motion). "
         "scopes: waveform, vectorscope and RGB parade of frames at. diff: frame at against beside, with a difference map, SSIM and PSNR.",
         obj({"kind": {"type": "string", "enum": ["clip", "cuts", "score", "scopes", "diff"]}, "path": PATH,
              "at": {"type": "array", "minItems": 1, "maxItems": 4, "items": FRAME},
              "start_frame": FRAME, "frames": {"type": "integer", "minimum": 1, "maximum": 600},
              "beside": obj({"path": PATH, "start_frame": FRAME}, ("path", "start_frame")),
              "speed": {"type": "number", "enum": [0.25, 0.5, 1], "default": 1},
              "fps": {"type": "integer", "minimum": 1, "maximum": 30},
              "width": {"type": "integer", "minimum": 160, "maximum": 960}, "audio": BOOL, "crop": CROP,
              "cuts": {"type": "array", "minItems": 1, "maxItems": 12, "items": FRAME},
              "around": {"type": "integer", "minimum": 1, "maximum": 4}, "threshold": {"type": "number", "minimum": 0, "maximum": 100},
              "music": obj({"path": PATH, "start": TIME}, ("path",)), "picture": BOOL}, ("kind", "path"))),
    tool("cutbridge_memory", "User feedback per user (CUTBRIDGE_MEMORY, else memory/ beside mailbox), never model inference: "
         "add {cutbridge_doc: {type: case, version: 1 or 2}, user_words (verbatim), scope?, applies_to? (default this_video), shown?, context?, before_after?; "
         "effect_item adds item_id, decision, changes?}; list (applies_to, scope, keywords: all must match); get; narrow applies_to; delete; export effect_item as C5; "
         "resolve, outcome, disable, enable, patterns, library (version 2 fields: docs/art-direction.md). "
         "An intention names the always cases it follows or sets aside; verify lists the others.",
         obj({"action": {"type": "string", "enum": ["add", "list", "get", "narrow", "delete", "export", "resolve", "outcome", "disable", "enable", "patterns", "library"]},
              "case": {"type": "object"}, "context": {"type": "object"}, "instruction": {"type": "object"}, "outcome": {"type": "object"},
              "workspace": {"type": "string", "minLength": 1, "maxLength": 4096},
              "limit": {"type": "integer", "minimum": 1, "maximum": 100}, "offset": {"type": "integer", "minimum": 0, "maximum": 100000},
              "id": DIRECTION_ID, "ids": {"type": "array", "minItems": 1, "maxItems": 64, "items": DIRECTION_ID},
              "applies_to": {"type": "string", "enum": ["this_video", "similar_context", "always"]},
              "keywords": {"type": "array", "minItems": 1, "maxItems": 8, "items": {"type": "string", "minLength": 1, "maxLength": 80}},
              "scope": {"type": "string", "enum": ["sequence", "edit", "effect_item"]}}, ("action",))),
    tool("cutbridge_detect", "kind scenes: scene changes (scdet score, threshold default 10) and short_shots of 1-2 frames; kind silence: silences below threshold dBFS (default -50) lasting min_duration s (default 0.5); "
         "kind transients: low, mid and high hits at any tempo (threshold: percent of the strongest), level changes and the spans between them. Optional [start, end).",
         obj({"path": PATH, "kind": {"type": "string", "enum": ["scenes", "silence", "transients"]}, "start": TIME, "end": DURATION,
              "threshold": {"type": "number", "minimum": -100, "maximum": 100}, "min_duration": {"type": "number", "minimum": 0.01, "maximum": 60}},
             ("path", "kind"))),
    tool("cutbridge_transcribe", "Speech to cues {start, end, text} (file seconds) with FFmpeg's whisper filter and a ggml model file the user supplies. max_len: characters per cue (0 = whole segments). Proofread before burning in.",
         obj({"path": PATH, "model": PATH, "language": {"type": "string", "pattern": "^(auto|[a-z]{2,3})$", "default": "auto"},
              "start": TIME, "end": DURATION, "max_len": {"type": "integer", "minimum": 0, "maximum": 200, "default": 42},
              "use_gpu": {**BOOL, "default": True}}, ("path", "model"))),
    tool("cutbridge_beat_grid", "Constant tempo over 10+ s of audio. File-time beats, BPM, scores and nearest-beat snap. "
         "energy adds four-beat bars (full/low RMS dBFS) and shifts of at least 6 dB in either band.",
         obj({"path": PATH, "start": TIME, "end": DURATION, "bpm_min": {"type": "number", "minimum": 40, "maximum": 300, "default": 70},
              "bpm_max": {"type": "number", "minimum": 40, "maximum": 300, "default": 200},
              "snap": {"type": "array", "items": TIME, "maxItems": 200}, "energy": {**BOOL, "default": False}}, ("path",))),
    tool("cutbridge_compare", "Find which frame of path near time (within search s) matches the nearest frame of reference to reference_time (SSIM per frame): best_time, reference_observed_time, offset, margin; weak when another frame nearly ties.",
         obj({"path": PATH, "time": TIME, "reference": PATH, "reference_time": TIME,
              "search": {"type": "number", "minimum": 0.02, "maximum": 5, "default": 0.5}}, ("path", "time", "reference", "reference_time"))),
    tool("vegas_get_project","Inspect project, tracks and events with stable event_id, project_token and revision. Paginate with offset/limit (max 500); filter by track_indices and a [start, end) time window. Follow next_offset until null.",
         obj({**PAGE, **GUARD})),
    tool("vegas_list_renderers", "List installed renderers and exact template names.", obj({})),
    tool("vegas_probe_media", "Read durations and streams for up to 100 local media files before planning a montage.",
         obj({"paths": {"type": "array", "items": PATH, "minItems": 1, "maxItems": 100}}, ("paths",))),
    tool("vegas_set_project", "Change supplied video properties (width, height and/or fps) in the current project.",
         obj({"width": {"type": "integer", "minimum": 16, "maximum": 16384},
              "height": {"type": "integer", "minimum": 16, "maximum": 16384},
              "fps": {"type": "number", "minimum": 1, "maximum": 240},
              "render_quality": {"type": "string", "enum": ["draft", "preview", "good", "best"]}, **GUARD}, minProperties=1)),
    tool("vegas_add_clips", "Add clips without clearing the timeline. Preflighted before editing; warns on off-grid video starts. Optional insert_video_track inserts one video track at that absolute index (needs expected_revision, no per-clip video_track).",
         obj({"clips": {"type": "array", "items": CLIP, "minItems": 1, "maxItems": 256}, "insert_video_track": INDEX, **GUARD}, ("clips",))),
    tool("vegas_edit_event", "Edit supplied properties on one event. Target it by event_id (preferred) or by track_index+event_index; when both are given they must match.",
         obj({**EVENT, **EDIT, **GUARD})),
    tool("vegas_batch", "Run edits in order as ONE undo entry, in one job. steps: {action: a vegas_ edit tool's name without vegas_, then its arguments} without guards. "
         "event_id \"$0.1\" is event 1 of step 0's result (events of add_clips in reply order; $i.0 is split_event's right part or a new title). No event_index. "
         "If a step fails, VEGAS undoes them all: confirm with get_project. dry_run=true (needs project_token) forecasts the result and changes nothing: verdict ready, partial or blocked, "
         "what changes, new gaps and conflicts. It is no approval; apply with the same steps and its preview_id.",
         obj({"steps": {"type": "array", "minItems": 1, "maxItems": 64, "items": {"type": "object"}}, "dry_run": {**BOOL, "default": False},
              "preview_id": {**JOB_ID, "description": "From a dry run: refused if the steps, files or project changed since."},
              "expected_protection": {"type": "string", "pattern": "^[0-9a-f]{16}$", "description": "Require this enforced protection generation."},
              "protection_exception": {"type": "string", "pattern": "^ex_[0-9a-f]{12}$", "description": "One-use exception from the protect tool (exception action), for these exact steps at this revision."},
              **GUARD}, ("steps", "expected_revision"))),
    tool("vegas_ripple", "Move everything that starts at or after start by delta seconds, or close the empty gap around start (close_gap). All tracks with markers and regions, "
         "or only track_indices. Refused when an event crosses the point or a grouped event would stay behind. Track envelopes move too.",
         obj({"start": TIME, "delta": SHIFT, "close_gap": BOOL, "track_indices": PAGE["track_indices"], **GUARD}, ("start", "expected_revision"))),
    tool("vegas_split_event", "Split one event at an absolute timeline time strictly inside it. Target by event_id or indices.",
         obj({**EVENT, "position": TIME, **GUARD}, ("position",))),
    tool("vegas_delete_event", "Delete only the selected event, using VEGAS undo. Target by event_id or indices.",
         obj({**EVENT, **GUARD})),
    tool("vegas_set_audio", "Set an audio track's gain (volume_db, -60..+12) and/or volume envelope points {time, volume_db} (strictly increasing, inside project). Needs replace_envelope=true over existing automation. Read back. track_index is absolute.",
         obj({"track_index": {**INDEX, "description": "Absolute index of an audio track."}, "volume_db": DB,
              "duck": {"type": "object", "description": "Instead of envelope, lowers the track under speech [{start, end}] (transcribe cues fit; file seconds + shift "
                                                        "= timeline): depth_db -12, attack 0.15, hold 0.2, release 0.8, within {start, end}."},
              "envelope": {"type": "array", "items": obj({"time": TIME, "volume_db": DB}, ("time", "volume_db")), "minItems": 1, "maxItems": 500},
              "replace_envelope": {**BOOL, "default": False}, **GUARD}, ("track_index",))),
    tool("vegas_set_event_speed", "Set one event's playback rate (0.1..4; 0.5 is half speed). The event keeps its timeline start and duration, so a slower rate shows less of the source; VEGAS keeps the sound's pitch. include_group also sets its grouped events (its sound) in one undo entry.",
         obj({**EVENT, "rate": {"type": "number", "minimum": 0.1, "maximum": 4},
              "include_group": {**BOOL, "default": False}, **GUARD},
             ("rate",))),
    tool("vegas_set_event_motion", "Set a video event's pan/crop as source-pixel rectangles {time, x, y, width, height, interpolation?} (origin top-left, event seconds, first at 0, max 16). Smaller crops/zooms, larger shrinks; match project aspect. Needs replace=true if already set. Read back.",
         obj({**EVENT, "keyframes": {"type": "array", "minItems": 1, "maxItems": 16, "items": obj(
              {"time": TIME, "x": {"type": "number", "minimum": -100000, "maximum": 100000}, "y": {"type": "number", "minimum": -100000, "maximum": 100000},
               "width": SIZE, "height": SIZE,
               "interpolation": {"type": "string", "enum": ["linear", "hold", "slow", "fast", "smooth", "sharp"], "default": "linear"}},
              ("time", "x", "y", "width", "height"))},
              "replace": {**BOOL, "default": False}, **GUARD}, ("keyframes",))),
    tool("vegas_list_effects", "List installed VEGAS video effects (kind=video), audio effects (kind=audio, presets only) or transitions (kind=transition) by exact name. With name: its exact preset names. With event_id or track_index: that chain with parameters and keyframes, and an event's generator (title). Read-only.",
         obj({"kind": {"type": "string", "enum": ["video", "audio", "transition"], "default": "video"}, "name": TEXT,
              "event_id": EVENT_ID, "track_index": {**INDEX, "description": "A track's own chain (absolute index)."},
              "project_token": GUARD["project_token"]})),
    tool("vegas_add_effect", "Add one effect to an event or track (track_index alone, absolute; audio: presets only). Optional preset, then OFX parameters (one of number, boolean, choice, color [r,g,b(,a)] 0..1, point [x,y], keyframes [{time, number, interpolation?}] for Double). Removes on failure; read back.",
         obj({**EVENT, "plugin": TEXT, "preset": TEXT,
              "parameters": {"type": "array", "maxItems": 32, "items": PARAMETER},
              "allow_heavy": {**BOOL, "default": False, "description": "Allow Denoise, AI Dehaze, Motion Blur above 1080p (they stall renders)."},
              **GUARD}, ("plugin",))),
    tool("vegas_set_effect", "Change an effect in a chain (index, plugin from get_project detail=true) or, with generator=true, an event's title or solid colour. Preset and/or parameters as in add_effect, plus text; a title's text keeps its font and size unless given. Media shown by other events needs include_shared.",
         obj({**EVENT, "index": {"type": "integer", "minimum": 0, "maximum": 1000}, "plugin": TEXT, "preset": TEXT,
              "parameters": SHARED_PARAMETERS, "generator": BOOL, "include_shared": {**BOOL, "default": False},
              "text": {"type": "string", "minLength": 1, "maxLength": 4096}, "font": {"type": "string", "minLength": 1, "maxLength": 128},
              "size": {"type": "number", "minimum": 4, "maximum": 500}, **GUARD}, ("plugin",))),
    tool("vegas_remove_effect", "Remove one effect from an event (event_id or indices) or a track (track_index alone): index in its chain as read from get_project detail=true, and the plug-in name read there, so a changed chain is refused.",
         obj({**EVENT, "index": {"type": "integer", "minimum": 0, "maximum": 1000}, "plugin": TEXT, **GUARD}, ("index", "plugin"))),
    tool("vegas_set_transition", "Put an installed transition on a video event's fade-in (side=in) or fade-out (side=out) and set that fade's duration. Between two events it needs them to overlap by that duration; otherwise it blends with the tracks below (or black). Target by event_id or indices.",
         obj({**EVENT, "side": {"type": "string", "enum": ["in", "out"]}, "plugin": TEXT, "preset": TEXT,
              "duration": {"type": "number", "minimum": 0.001, "maximum": 3600}, **GUARD}, ("side", "plugin", "duration"))),
    tool("vegas_set_markers", "Add timeline markers {time,label?} and regions {start,duration,label?} (max 500 each), set the ruler bpm and beats_per_measure; replace=true clears markers and regions first.",
         obj({"markers": {"type": "array", "maxItems": 500, "items": obj({"time": TIME, "label": {"type": "string", "maxLength": 256}}, ("time",))},
              "regions": {"type": "array", "maxItems": 500, "items": obj({"start": TIME, "duration": DURATION, "label": {"type": "string", "maxLength": 256}},
                                                                          ("start", "duration"))},
              "replace": {**BOOL, "default": False}, "bpm": {"type": "number", "minimum": 20, "maximum": 400},
              "beats_per_measure": {"type": "integer", "minimum": 1, "maximum": 32}, **GUARD})),
    tool("vegas_add_generated", "Add a VEGAS-generated title (kind text: Titles & Text, RTF, font, size: 24 = ~9% height) or solid colour on video_track (or new track at absolute insert_at with expected_revision). Optional preset and OFX parameters.",
         obj({"kind": {"type": "string", "enum": ["text", "solid"]}, "start": TIME, "duration": DURATION,
              "video_track": {"type": "integer", "minimum": 0, "maximum": 31, "default": 0}, "insert_at": INDEX, "name": {"type": "string", "minLength": 1, "maxLength": 512},
              "text": {"type": "string", "minLength": 1, "maxLength": 4096}, "font": {"type": "string", "minLength": 1, "maxLength": 128},
              "size": {"type": "number", "minimum": 4, "maximum": 500}, "preset": TEXT,
              "parameters": SHARED_PARAMETERS, **GUARD}, ("kind", "start", "duration"))),
    tool("vegas_add_subtitles", "Burn subtitles in one job: cues or srt_path, one Titles & Text event each, on a new top track unless video_track (existing, free) or insert_at (new track index, needs expected_revision). shift, within, style, words_per_cue, max_line_chars (0 off). Overlaps shortened; max 500 cues.",
         obj({"cues": {"type": "array", "minItems": 1, "maxItems": 2000,
                       "items": obj({"start": TIME, "end": DURATION, "text": {"type": "string", "minLength": 1, "maxLength": 1024}}, ("start", "end", "text"))},
              "srt_path": PATH, "shift": SHIFT, "within": WITHIN,
              "style": {"type": "string", "enum": ["clean", "bold", "minimal"], "default": "clean"},
              "position": {"type": "string", "enum": ["bottom", "center", "top"], "default": "bottom"},
              "font": {"type": "string", "minLength": 1, "maxLength": 128}, "size": {"type": "number", "minimum": 4, "maximum": 500},
              "words_per_cue": {"type": "integer", "minimum": 1, "maximum": 12},
              "max_line_chars": {"type": "integer", "minimum": 0, "maximum": 200, "default": 42},
              "video_track": TRACK, "insert_at": INDEX, "parameters": {**SHARED_PARAMETERS, "maxItems": 30}, **GUARD})),
    tool("vegas_snapshot","Save timeline frames (max 16, project size PNG) without rendering; returns their paths. Nothing in the project changes.",
         obj({"times": {"type": "array", "items": TIME, "minItems": 1, "maxItems": 16}, "project_token": GUARD["project_token"]}, ("times",))),
    tool("vegas_preflight", "Read-only checks before render: black/Multiply gaps, offline media, source overruns, unreadable velocity ramps, transitions, blended frames, foreign pan/crop boxes, heavy effects, close-media; with renderer+template, template size vs Track Motion. ok=false on any problem.",
         obj({"project_token": GUARD["project_token"], "renderer": TEXT, "template": TEXT})),
    tool("vegas_preview_effect", "Try a video effect on one event without keeping it: reference snapshots at times (max 3, inside the event), then the plug-in with each preset (max 6; none = defaults) and parameters, then removed (no undo entry). The completed job_status adds comparison: SSIM and luma/saturation/sharpness change per preset.",
         obj({**EVENT, "plugin": TEXT, "presets": {"type": "array", "items": TEXT, "maxItems": 6}, "parameters": SHARED_PARAMETERS,
              "times": {"type": "array", "items": TIME, "minItems": 1, "maxItems": 3}, **GUARD}, ("plugin", "times"))),
    tool("vegas_new_project", "Replace the open project with a new empty one, without a dialog. Refused with unsaved changes unless discard_changes=true (only if the user asked). Then set_project.",
         obj({"discard_changes": {**BOOL, "default": False}, "project_token": GUARD["project_token"]})),
    tool("vegas_undo_last", "Undo the most recent completed CutBridge timeline mutation by its job_id, only if the timeline is unchanged and VEGAS reported no change since. Then compare get_project with expected_revision.",
         obj({"job_id": {"type": "string", "pattern": "^[0-9a-f]{32}$"},
              "project_token": GUARD["project_token"]}, ("job_id",))),
    tool("vegas_open_project", "Open a saved .veg instead of the open project, without a dialog. Its media is checked first (a missing file would stop VEGAS on a dialog). Refused with unsaved changes unless discard_changes=true (only if the user asked).",
         obj({"path": PATH, "discard_changes": {**BOOL, "default": False}, "project_token": GUARD["project_token"]}, ("path",))),
    tool("vegas_replace_media", "Put another file under events as a new take {event_id, path, offset?} (max 256; offset in source seconds, default the current one). VEGAS rescales pan/crop to the new size. All items are checked first.",
         obj({"items": {"type": "array", "minItems": 1, "maxItems": 256,
                        "items": obj({"event_id": EVENT_ID, "path": PATH, "offset": TIME}, ("event_id", "path"))}, **GUARD}, ("items",))),
    tool("vegas_set_event_velocity", "Speed ramp on a video event: points {time from event start, speed -1..10 (1 normal, 0.25 slow, -1 reverse), curve?}, first at 0. The source used is the integral of the speed and must fit the file. Picture only.",
         obj({**EVENT, "points": {"type": "array", "minItems": 1, "maxItems": 64,
                                  "items": obj({"time": TIME, "speed": {"type": "number", "minimum": -1, "maximum": 10}, "curve": CURVE}, ("time", "speed"))},
              "replace": BOOL, **GUARD}, ("points",))),
    tool("vegas_set_track_motion", "Picture in picture and blending of a video track (absolute track_index): keyframes {time on the timeline, x, y, width, height in project pixels from the centre, y up, interpolation?}, first at 0; composite_mode, composite_level 0..1.",
         obj({"track_index": {"type": "integer", "minimum": 0, "maximum": 100000},
              "keyframes": {"type": "array", "maxItems": 64, "items": obj({"time": TIME, "x": COORD, "y": COORD, "width": SIZE, "height": SIZE,
                                                                       "interpolation": INTERPOLATION}, ("time", "x", "y", "width", "height"))},
              "replace": BOOL, "composite_mode": {"type": "string", "enum": ["normal", "add", "subtract", "multiply", "screen", "overlay", "hard_light",
                                                                           "dodge", "burn", "darken", "lighten", "difference", "cut"]},
              "composite_level": {"type": "number", "minimum": 0, "maximum": 1}, **GUARD}, ("track_index",))),
    tool("vegas_add_adjustment_track", "Add a video adjustment track (top by default, or absolute index with expected_revision): effects on it apply to tracks below. Track indices shift.",
         obj({"name": {"type": "string", "minLength": 1, "maxLength": 256}, "index": INDEX, **GUARD})),
    tool("vegas_set_captions", "Closed captions as command markers {time, text, kind: cea608|windows_media|text} (max 2000), carried by formats that support them, not drawn in the picture (use vegas_add_generated for that). replace clears them first.",
         obj({"captions": {"type": "array", "maxItems": 2000, "items": obj({"time": TIME, "text": {"type": "string", "minLength": 1, "maxLength": 1024},
                                                                         "kind": {"type": "string", "enum": ["cea608", "windows_media", "text"]}}, ("time", "text"))},
              "replace": BOOL, **GUARD})),
    tool("vegas_generate_proxies", "Ask VEGAS to build preview proxies (<file>.sfvp0, next to each file, in the background) for video files already in the project (max 64). Renders still use the originals.",
         obj({"paths": {"type": "array", "minItems": 1, "maxItems": 64, "items": PATH}, "project_token": GUARD["project_token"]}, ("paths",))),
    tool("vegas_merge_project", "Rebuild a .veg's events after the end of the open project, on matching tracks. The source is only read.",
         obj({"path": PATH, **GUARD}, ("path",))),
    tool("vegas_save_project", "Save to an absolute .veg path. Parent must exist. Existing files require explicit overwrite=true.",
         obj({"path": PATH, "overwrite": {**BOOL, "default": False}, **GUARD}, ("path",))),
    tool("vegas_render", "Render the project or the [start, start+duration) region with exact installed renderer/template names. Existing files require overwrite=true. The reply lists the template's size, frame rate and mismatch warnings. A cancelled or failed render leaves an existing file untouched.",
         obj({"path": PATH, "renderer": TEXT, "template": TEXT, "start": TIME,
              "duration": DURATION, "overwrite": {**BOOL, "default": False}, **GUARD},
             ("path", "renderer", "template"))),
    tool("vegas_cancel_render", "Ask VEGAS to stop a running render job. It does not use the job queue; poll the render job, which then fails as cancelled.",
         obj({"job_id": {"type": "string", "pattern": "^[0-9a-f]{32}$"}}, ("job_id",))),
    *(editorial_tool(name) for name in EDITORIAL),
]
TOOL_MAP = {entry["name"]: entry for entry in TOOLS}
AUTHORED_TOOLS = ("cutbridge_direction", "cutbridge_profile", "cutbridge_memory", "cutbridge_quality_check", *EDITORIAL)   # they record the session's declared author (direction.py)
MEDIA_TOOLS = ("cutbridge_media_info", "cutbridge_extract_frame", "cutbridge_contact_sheet", "cutbridge_audio_levels", "cutbridge_check_render",
               "cutbridge_frame_stats", "cutbridge_loudness", "cutbridge_master_audio", "cutbridge_frame_sheet", "cutbridge_detect",
               "cutbridge_beat_grid", "cutbridge_compare", "cutbridge_transcribe")


def _shown(value):
    text = repr(value)
    return text if len(text) <= 80 else text[:77] + "..."


def _range_text(schema):
    low, high = schema.get("minimum"), schema.get("maximum")
    if "exclusiveMinimum" in schema:
        low_text = f"greater than {schema['exclusiveMinimum']}"
    else:
        low_text = f"at least {low}" if low is not None else None
    high_text = f"at most {high}" if high is not None else None
    return " and ".join(part for part in (low_text, high_text) if part)


def validate(value, schema, label="arguments"):
    """Validate the subset used by our published JSON schemas.

    Returns the value with integral floats converted to int where the schema says integer
    (a client may send 2.0), so callers use the returned value.
    """
    kind = schema.get("type")
    if kind == "object":
        if not isinstance(value, dict):
            raise ToolError(f"{label} must be an object")
        if "properties" not in schema:
            return value  # an advertised-short item (SHARED_PARAMETERS): validate_tool checks it against its full schema
        extra = value.keys() - schema["properties"].keys()
        if extra:
            raise ToolError(f"{label} has unexpected fields: {', '.join(sorted(extra))}")
        for key in schema.get("required", []):
            if key not in value:
                raise ToolError(f"{label}.{key} is required")
        if len(value) < schema.get("minProperties", 0):
            raise ToolError(f"{label} needs at least {schema['minProperties']} fields")
        if len(value) > schema.get("maxProperties", math.inf):
            raise ToolError(f"{label} accepts at most {schema['maxProperties']} fields")
        return {key: validate(item, schema["properties"][key], f"{label}.{key}") for key, item in value.items()}
    if kind == "array":
        if not isinstance(value, list):
            raise ToolError(f"{label} must be an array")
        if not schema.get("minItems", 0) <= len(value) <= schema.get("maxItems", 100000):
            raise ToolError(f"{label} has {len(value)} items; allowed {schema.get('minItems', 0)}..{schema.get('maxItems', 100000)}")
        return [validate(item, schema["items"], f"{label}[{index}]") for index, item in enumerate(value)]
    if kind == "string":
        if not isinstance(value, str) or "\x00" in value:
            raise ToolError(f"{label} must be a string without NUL bytes")
        if not schema.get("minLength", 0) <= len(value) <= schema.get("maxLength", 100000):
            raise ToolError(f"{label} has {len(value)} characters; allowed {schema.get('minLength', 0)}..{schema.get('maxLength', 100000)}")
        if "enum" in schema and value not in schema["enum"]:
            raise ToolError(f"{label} must be one of: {', '.join(schema['enum'])} (got {_shown(value)})")
        if "pattern" in schema and re.fullmatch(schema["pattern"], value) is None:
            raise ToolError(f"{label} has an invalid format (pattern {schema['pattern']}; got {_shown(value)})")
        return value
    if kind == "boolean":
        if not isinstance(value, bool):
            raise ToolError(f"{label} must be a boolean (got {_shown(value)})")
        return value
    if kind in ("number", "integer"):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ToolError(f"{label} must be a {kind} (got {_shown(value)})")
        try:
            finite = math.isfinite(value)
        except OverflowError:
            finite = False
        if not finite:
            raise ToolError(f"{label} must be a finite {kind}")
        if "enum" in schema and value not in schema["enum"]:
            raise ToolError(f"{label} must be one of: {', '.join(map(str, schema['enum']))} (got {_shown(value)})")
        if kind == "integer" and isinstance(value, float):
            # 2.0 is accepted and becomes 2; 2.5 and 1e300 are refused.
            if not value.is_integer() or abs(value) > 2**53:
                raise ToolError(f"{label} must be a whole number (got {value})")
            value = int(value)
        if value < schema.get("minimum", -math.inf) or value > schema.get("maximum", math.inf):
            raise ToolError(f"{label} must be {_range_text(schema)} (got {value})")
        if "exclusiveMinimum" in schema and value <= schema["exclusiveMinimum"]:
            raise ToolError(f"{label} must be {_range_text(schema)} (got {value})")
        return value
    return value


HINT = " Use a drive-letter path such as D:\\Media\\clip.mp4, not /d/Media."


def unc_hosts():
    """Hosts an operator explicitly allows for UNC paths (CUTBRIDGE_UNC_HOSTS, comma separated)."""
    return {name.strip().lower() for name in os.environ.get("CUTBRIDGE_UNC_HOSTS", "").split(",") if name.strip()}


def check_path_text(value, label="path"):
    """Refuse device, extended-length and network paths from the string alone.

    This must run before any stat/open call: Windows connects to the remote host (and offers
    the user's NTLM hash) as soon as it resolves a UNC path.
    """
    text = value.replace("/", "\\")
    if text.startswith(("\\\\?\\", "\\\\.\\")):
        raise ToolError(f"{label}: device and extended-length paths (\\\\?\\ and \\\\.\\) are not accepted.{HINT}")
    if text.startswith("\\\\"):
        parts = [part for part in text[2:].split("\\") if part]
        host = parts[0] if parts else ""
        lowered = text.lower()
        if not host or len(parts) < 2 or "@" in host or "davwwwroot" in lowered or "@ssl" in lowered:
            raise ToolError(f"{label}: network paths need \\\\host\\share, without WebDAV or port syntax ({_shown(value)}).")
        if host.lower() not in unc_hosts():
            raise ToolError(f"{label}: network (UNC) paths are refused unless the host is listed in CUTBRIDGE_UNC_HOSTS (host: {host}).")


def absolute_path(value, *, file=False, directory=False, label="path", trusted=False):
    """trusted skips the network-path policy; only for operator settings such as the home folder."""
    if not trusted:
        check_path_text(value, label)
    path = Path(value)
    if not path.is_absolute():
        raise ToolError(f"{label} must be an absolute Windows path (got {_shown(value)}).{HINT}")
    if file and not path.is_file():
        raise ToolError(f"{label}: media file does not exist or is not a file: {path}")
    if directory and not path.is_dir():
        raise ToolError(f"{label}: directory does not exist: {path}")
    return path


def inside_dir(path, parent):
    """True when path resolves to parent or any descendant of parent."""
    target = os.path.normcase(os.path.realpath(path))
    base = os.path.normcase(os.path.realpath(parent)).rstrip("\\/")
    return target == base or target.startswith(base + os.sep)


def within_output_root(path):
    """Optional confinement: CUTBRIDGE_OUTPUT_ROOT unset means no restriction (the default)."""
    root = os.environ.get("CUTBRIDGE_OUTPUT_ROOT")
    if not root:
        return True
    root_real = os.path.normcase(os.path.realpath(root))
    target = os.path.normcase(os.path.join(os.path.realpath(path.parent), path.name))
    return target.startswith(root_real.rstrip("\\/") + os.sep)


def refuse_server_root(path, label):
    """No output in the CutBridge folder: it holds code, the mailbox and tools, and a clone or an update must not carry videos.
    A CUTBRIDGE_OUTPUT_ROOT set to a folder below it is the user's explicit exception, for that folder only."""
    if not inside_dir(path, SERVER_ROOT):
        return
    root = os.environ.get("CUTBRIDGE_OUTPUT_ROOT")
    if root and inside_dir(root, SERVER_ROOT) and not inside_dir(SERVER_ROOT, root) and inside_dir(path, root):
        return
    raise ToolError(f"{label}: output cannot be inside the CutBridge folder ({SERVER_ROOT}). Write next to the edited project, "
                    "for example in its exports folder. Nothing was written.")


# Folders of a montage the server creates when the montage's own folder exists; a direction workspace has its own init.
PROJECT_FOLDERS = frozenset(("sources", "fx", "sketches", "exports"))
# Where each tool names what it writes: a file, or for a bake the folder of its clips.
OUTPUT_FIELDS = {"vegas_save_project": "path", "vegas_render": "path", "cutbridge_download_asset": "destination", "cutbridge_interpolate": "output",
                 "cutbridge_master_audio": "output", "cutbridge_contact_sheet": "output", "cutbridge_frame_sheet": "output",
                 "cutbridge_fx_bake": "output_dir"}


def usable_folder(folder):
    """True for an existing folder, or a project folder that create_project_folder can add to an existing one."""
    return folder.is_dir() or (not folder.exists() and not folder.is_symlink()
                               and folder.name.lower() in PROJECT_FOLDERS and folder.parent.is_dir())


def create_project_folder(name, arguments):
    """Create the project folder a validated call writes into. Validation itself never writes."""
    field = OUTPUT_FIELDS.get(name)
    if field in arguments:
        target = Path(arguments[field])
        (target if name == "cutbridge_fx_bake" else target.parent).mkdir(exist_ok=True)


def output_path(value, overwrite=False, *, veg=False, label="path"):
    path = absolute_path(value, label=label)
    if ":" in path.name:   # name.mp4:part writes a hidden NTFS stream, not the file it names
        raise ToolError(f"{label}: a file name cannot hold a colon: {path.name}")
    if veg and path.suffix.lower() != ".veg":
        raise ToolError(f"{label}: project path must have the .veg extension")
    if not usable_folder(path.parent):
        raise ToolError(f"{label}: output parent does not exist: {path.parent}")
    refuse_server_root(path, label)
    if not within_output_root(path):
        raise ToolError(f"{label}: output must be inside CUTBRIDGE_OUTPUT_ROOT ({os.environ.get('CUTBRIDGE_OUTPUT_ROOT')}).")
    if path.is_dir():
        raise ToolError(f"{label}: output path is a directory; give a file name: {path}")
    if path.exists() and not overwrite:
        raise ToolError(f"{label}: file exists: {path}. Pass overwrite=true only if the user asked to replace it; otherwise choose a new name.")
    # Refused before the work: VEGAS would render in full, then fail to move the result onto it (live check 4, 2026-12-06).
    if path.is_file() and not os.access(path, os.W_OK):
        raise ToolError(f"{label}: file is read-only: {path}. Nothing was written; ask the user to clear its read-only attribute, or choose a new name.")
    if path.is_symlink():
        raise ToolError(f"{label}: output cannot be a symbolic link")
    return path


def download_suffix_error(path):
    """None when a download destination has an allowed name, else the reason it is refused."""
    name = Path(str(path)).name
    if ":" in name:
        return "Download destination names cannot contain ':' (NTFS alternate data streams)."
    if name.lower() == ".cutbridge.json":
        return "Download destination cannot be named .cutbridge.json."
    if Path(name).stem.upper() in RESERVED_NAMES:
        return "Download destination cannot use a reserved Windows device name."
    suffix = Path(name).suffix.lower()
    if not suffix:
        return "Download destination needs a media, subtitle, font or LUT extension (for example .mp4, .srt, .cube)."
    if suffix not in DOWNLOAD_EXTENSIONS:
        return f"Download destination extension {suffix} is not allowed. Allowed: {' '.join(sorted(DOWNLOAD_EXTENSIONS))}."
    return None


# Index-only targeting needs expected_revision, and so does targeting a track alone (set_audio,
# add_effect, remove_effect). event_id targeting is stable and needs no guard.
EVENT_TOOLS = ("vegas_edit_event", "vegas_split_event", "vegas_delete_event", "vegas_set_event_speed",
               "vegas_set_event_motion", "vegas_add_effect", "vegas_remove_effect", "vegas_set_effect", "vegas_set_transition",
               "vegas_preview_effect", "vegas_set_event_velocity")
INDEX_TARGETED = EVENT_TOOLS + ("vegas_set_audio", "vegas_set_track_motion")


def validate_crop(crop, label):
    if crop and (crop["x"] + crop["width"] > 1 + 1e-9 or crop["y"] + crop["height"] > 1 + 1e-9):
        raise ToolError(f"{label} must stay inside the frame: x + width and y + height at most 1")


# Edits a vegas_batch step may run: each is undoable by VEGAS in the batch's one undo entry. set_project and merge_project stay apart.
BATCH_ACTIONS = ("add_clips", "edit_event", "split_event", "delete_event", "ripple", "set_audio", "set_event_speed", "set_event_motion",
                 "set_event_velocity", "set_track_motion", "add_effect", "set_effect", "remove_effect", "set_transition", "set_markers",
                 "set_captions", "add_generated", "add_subtitles", "add_adjustment_track", "replace_media")
BATCH_CREATES = ("add_clips", "split_event", "add_generated", "add_subtitles")   # their results hold events a later step can name
BATCH_REFERENCE = re.compile(r"\$(\d{1,2})\.(\d{1,4})")


def validate_step(steps, index, revision):
    """One vegas_batch step, checked by the rules of its own tool; returns {action, ...normalized arguments}."""
    label, step = f"arguments.steps[{index}]", dict(steps[index])
    action = step.pop("action", None)
    if action not in BATCH_ACTIONS:
        raise ToolError(f"{label}.action must be one of: {', '.join(BATCH_ACTIONS)} (got {_shown(action)})")
    if {"project_token", "expected_revision"} & step.keys():
        raise ToolError(f"{label}: project_token and expected_revision belong to the batch, not to a step")
    if "event_index" in step:
        raise ToolError(f"{label}: earlier steps move event indices; use event_id, or $step.n for an event an earlier step made")
    # A reference is replaced by a plain ID for the tool's own check, then put back: the connector resolves it when the step runs.
    if isinstance(step.get("items"), list):   # replace_media names its events there
        step["items"] = [dict(item) if isinstance(item, dict) else item for item in step["items"]]
    kept = []
    for number, holder in enumerate([step, *step.get("items", [])] if isinstance(step.get("items", []), list) else [step]):
        value = holder.get("event_id") if isinstance(holder, dict) else None
        if isinstance(value, str) and value.startswith("$"):
            found = BATCH_REFERENCE.fullmatch(value)
            if not found or int(found[1]) >= index or steps[int(found[1])].get("action") not in BATCH_CREATES:
                raise ToolError(f"{label}: {_shown(value)} must be $step.n, where step is an earlier step that makes events ({', '.join(BATCH_CREATES)})")
            kept.append((number, value))
            holder["event_id"] = str(MAX_EVENT_ID - int(found[1]) * 10000 - int(found[2]))   # one reference, one ID: duplicates are still seen
    try:
        checked = validate_tool(f"vegas_{action}", {**step, "expected_revision": revision})
    except ToolError as error:
        raise ToolError(f"{label} ({action}): {error}") from error
    del checked["expected_revision"]
    for number, value in kept:
        (checked if number == 0 else checked["items"][number - 1])["event_id"] = value
    return {"action": action, **checked}


def validate_tool(name, arguments):
    """Validate and normalize arguments; returns the normalized copy to use."""
    entry = TOOL_MAP.get(name)
    if entry is None:
        raise ToolError(f"Unknown tool: {name}")
    arguments = validate(arguments, entry["inputSchema"])
    if name in EDITORIAL:
        from .editorial import check   # loads the tool's module, only when it is called
        return check(name, arguments)
    if "event_id" in arguments and int(arguments["event_id"]) > MAX_EVENT_ID:
        raise ToolError("arguments.event_id exceeds the largest VEGAS event ID; use an event_id from get_project")
    if name == "vegas_add_clips":
        if "insert_video_track" in arguments:
            if "expected_revision" not in arguments:
                raise ToolError("insert_video_track needs expected_revision from your latest vegas_get_project.")
            if any("video_track" in clip for clip in arguments["clips"]):
                raise ToolError("Pass insert_video_track or per-clip video_track, not both")
        for index, clip in enumerate(arguments["clips"]):
            absolute_path(clip["path"], file=True, label=f"arguments.clips[{index}].path")
            validate_fades(clip, f"arguments.clips[{index}]")
    elif name == "vegas_probe_media":
        for index, path in enumerate(arguments["paths"]):
            absolute_path(path, file=True, label=f"arguments.paths[{index}]")
    elif name == "vegas_generate_proxies":
        for index, path in enumerate(arguments["paths"]):
            refuse_server_root(absolute_path(path, label=f"arguments.paths[{index}]"), f"arguments.paths[{index}] (VEGAS writes the proxy next to the file)")
    elif name == "vegas_replace_media":
        for index, item in enumerate(arguments["items"]):
            absolute_path(item["path"], file=True, label=f"arguments.items[{index}].path")
        if len({item["event_id"] for item in arguments["items"]}) < len(arguments["items"]):
            raise ToolError("arguments.items lists an event twice")
    elif name == "vegas_open_project":
        if not absolute_path(arguments["path"], file=True, label="arguments.path").suffix.lower() == ".veg":
            raise ToolError("arguments.path must be a .veg project")
    elif name == "cutbridge_interpolate":
        source = absolute_path(arguments["path"], file=True, label="arguments.path")
        target = output_path(arguments["output"], arguments.get("overwrite", False), label="arguments.output")
        if target.suffix.lower() not in (".mp4", ".m4v", ".mov", ".mkv"):
            raise ToolError("arguments.output must be .mp4, .m4v, .mov or .mkv")
        if os.path.normcase(os.path.realpath(target)) == os.path.normcase(os.path.realpath(source)):
            raise ToolError("arguments.output must differ from arguments.path: the source is never written")
        if arguments.get("factor") not in (None, 2, 3, 4, 6):
            raise ToolError("arguments.factor must be 2, 3, 4 or 6")
    elif name == "cutbridge_fx_preview":
        if arguments and not {"source", "start", "chain"} <= arguments.keys():
            raise ToolError("Pass source, start and chain to preview, or no argument to list the effects")
        if arguments:
            absolute_path(arguments["source"], file=True, label="arguments.source")
            if "beside" in arguments:
                absolute_path(arguments["beside"]["path"], file=True, label="arguments.beside.path")
            if "variants" in arguments:
                for index, item in enumerate(arguments["variants"]):
                    validate(item, FX_VARIANT, f"arguments.variants[{index}]")   # advertised short, checked in full
                if arguments.get("output") == "clip":
                    raise ToolError("arguments.variants compares strips; a clip shows one setting")
            for index, crop in enumerate(arguments.get("roi", [])):
                validate_crop(crop, f"arguments.roi[{index}]")
                if min(crop["width"], crop["height"]) < 0.01:
                    raise ToolError(f"arguments.roi[{index}] must be at least 0.01 wide and high")
            if arguments.get("output") == "clip":
                layout = sorted(key for key in ("columns", "tile_width") if key in arguments) + (["step"] if arguments.get("step", 1) != 1 else [])
                if layout:
                    raise ToolError(f"arguments.{layout[0]} applies to a strip; a clip shows every frame at the source's rate")
            elif arguments.get("frames", 15) > 36:
                raise ToolError(f"arguments.frames must be at most 36 for a strip (got {arguments['frames']}); output clip takes up to 600")
            elif arguments.get("audio"):
                raise ToolError("arguments.audio needs output clip: a strip has no sound")
    elif name == "cutbridge_quality_check":
        validate_quality(arguments)
    elif name == "cutbridge_fx_bake":
        target = absolute_path(arguments["output_dir"], label="arguments.output_dir")
        if not usable_folder(target):
            raise ToolError(f"arguments.output_dir: directory does not exist: {target}")
        refuse_server_root(target, "arguments.output_dir")
        if not within_output_root(target / "clip.mp4"):
            raise ToolError(f"arguments.output_dir must be inside CUTBRIDGE_OUTPUT_ROOT ({os.environ.get('CUTBRIDGE_OUTPUT_ROOT')}).")
        for index, item in enumerate(arguments["bakes"]):
            absolute_path(item["source"], file=True, label=f"arguments.bakes[{index}].source")
            item["chain"] = validate(item["chain"], FX_CHAIN, f"arguments.bakes[{index}].chain")   # advertised short, checked in full
    elif name == "cutbridge_profile":
        absolute_path(arguments["path"], file=True, label="arguments.path")
        if "music" in arguments:
            absolute_path(arguments["music"]["path"], file=True, label="arguments.music.path")
        if "intention" in arguments and "workspace" not in arguments:
            raise ToolError("arguments.intention needs the workspace that holds it")
        if "region_start" in arguments and "intention" not in arguments:
            raise ToolError("arguments.region_start places the intention's sequences; pass intention too")
    elif name == "cutbridge_evidence":
        absolute_path(arguments["path"], file=True, label="arguments.path")
        allowed = {"clip": {"start_frame", "frames", "fps", "width", "audio", "crop", "beside", "speed"}, "cuts": {"cuts", "around", "music"},
                   "score": {"threshold", "music", "picture"}, "scopes": {"at", "crop"}, "diff": {"at", "beside", "width", "crop"}}[arguments["kind"]]
        needed = {"clip": {"start_frame", "frames"}, "cuts": {"cuts"}, "score": set(), "scopes": {"at"}, "diff": {"at", "beside"}}[arguments["kind"]]
        extra, missing = arguments.keys() - allowed - {"kind", "path"}, needed - arguments.keys()
        if extra or missing:
            raise ToolError(f"kind {arguments['kind']} takes {', '.join(sorted(needed))}{' and optional ' if allowed - needed else ''}"
                            f"{', '.join(sorted(allowed - needed))} (got {', '.join(sorted(extra)) or 'no ' + ', '.join(sorted(missing))})")
        if arguments["kind"] == "diff" and len(arguments["at"]) != 1:
            raise ToolError("kind diff compares one frame: at takes a single frame number")
        validate_crop(arguments.get("crop"), "arguments.crop")
        if "beside" in arguments:
            absolute_path(arguments["beside"]["path"], file=True, label="arguments.beside.path")
        if arguments.get("speed", 1) != 1 and (arguments.get("audio") or "fps" in arguments):
            raise ToolError("For slow speed, omit fps and set audio to false to inspect every source frame silently.")
        if "music" in arguments:
            absolute_path(arguments["music"]["path"], file=True, label="arguments.music.path")
    elif name == "cutbridge_frame_sheet":
        for index, item in enumerate(arguments["items"]):
            absolute_path(item["path"], file=True, label=f"arguments.items[{index}].path")
            validate_crop(item.get("crop"), f"arguments.items[{index}].crop")
        if "output" in arguments and output_path(arguments["output"], label="arguments.output").suffix.lower() not in (".jpg", ".jpeg"):
            raise ToolError("arguments.output must be .jpg or .jpeg")
    elif name in MEDIA_TOOLS:
        source = absolute_path(arguments["path"], file=True, label="arguments.path")
        validate_crop(arguments.get("crop"), "arguments.crop")
        if name == "cutbridge_contact_sheet":
            if "fps" in arguments and "count" in arguments:
                raise ToolError("Pass fps or count, not both: omit count to sample at fps, or omit fps to spread count frames evenly.")
            if "output" in arguments and output_path(arguments["output"], label="arguments.output").suffix.lower() not in (".jpg", ".jpeg"):
                raise ToolError("arguments.output must be .jpg or .jpeg")
        if name == "cutbridge_check_render":
            validate_spans(arguments.get("expect", {}).get("allowed_black", []), "arguments.expect.allowed_black")
        if name == "cutbridge_compare":
            absolute_path(arguments["reference"], file=True, label="arguments.reference")
        if name == "cutbridge_transcribe":
            absolute_path(arguments["model"], file=True, label="arguments.model")
        if name == "cutbridge_beat_grid" and arguments.get("bpm_max", 200) <= arguments.get("bpm_min", 70):
            raise ToolError("arguments.bpm_max must be greater than arguments.bpm_min")
        if name == "cutbridge_detect" and arguments["kind"] != "silence" and ("min_duration" in arguments or arguments.get("threshold", 0) < 0):
            raise ToolError(f"kind {arguments['kind']} takes a threshold from 0 to 100 and no min_duration")
        if name == "cutbridge_detect" and arguments["kind"] == "silence" and arguments.get("threshold", -50) >= 0:
            raise ToolError("kind silence takes a threshold in dBFS below 0 (default -50)")
        if name == "cutbridge_master_audio":
            target = output_path(arguments["output"], arguments.get("overwrite", False), label="arguments.output")
            if target.suffix.lower() not in (".mp4", ".m4v", ".mov", ".mkv", ".m4a"):
                raise ToolError("arguments.output must be .mp4, .m4v, .mov, .mkv or .m4a (AAC audio)")
            if os.path.normcase(os.path.realpath(target)) == os.path.normcase(os.path.realpath(source)):
                raise ToolError("arguments.output must differ from arguments.path: the source is never written")
        if "end" in arguments and arguments["end"] <= arguments.get("start", 0):
            raise ToolError(f"arguments.end must be greater than arguments.start (got end={arguments['end']}, start={arguments.get('start', 0)})")
    if name == "vegas_list_effects" and {"event_id", "track_index"} & arguments.keys():
        if {"event_id", "track_index"} <= arguments.keys():
            raise ToolError("Inspect one chain: event_id or track_index, not both")
        if {"kind", "name"} & arguments.keys():
            raise ToolError("kind and name list installed plug-ins; with event_id or track_index, leave them out")
    if name == "vegas_set_effect":
        generator = arguments.get("generator", False)
        if ("index" in arguments) == generator:
            raise ToolError("Pass index (an effect in the chain) or generator: true (the event's generated media), not both")
        if not generator and {"include_shared", "text", "font", "size"} & arguments.keys():
            raise ToolError("include_shared, text, font and size apply to generator: true")
        if generator and "event_id" not in arguments and "event_index" not in arguments:
            raise ToolError("generator: true targets an event (event_id or track_index+event_index), not a track")
        if {"font", "size"} & arguments.keys() and "text" not in arguments:
            raise ToolError("font and size need text")
        if "preset" not in arguments and not arguments.get("parameters") and "text" not in arguments:
            raise ToolError("Supply preset, parameters and/or text" if generator else "Supply preset and/or parameters")
    if name == "vegas_add_subtitles":
        if ("cues" in arguments) == ("srt_path" in arguments):
            raise ToolError("Supply cues or srt_path, not both")
        if "video_track" in arguments and "insert_at" in arguments:
            raise ToolError("Pass video_track (existing) or insert_at (new track position), not both")
        if "insert_at" in arguments and "expected_revision" not in arguments:
            raise ToolError("insert_at needs expected_revision from your latest vegas_get_project.")
        if "srt_path" in arguments:
            absolute_path(arguments["srt_path"], file=True, label="arguments.srt_path")
        if "within" in arguments and arguments["within"]["end"] <= arguments["within"]["start"]:
            raise ToolError("arguments.within.end must be greater than arguments.within.start")
    if name == "vegas_preflight" and ("renderer" in arguments) != ("template" in arguments):
        raise ToolError("Supply both renderer and template together, or neither")
    if name == "vegas_add_adjustment_track" and "index" in arguments and "expected_revision" not in arguments:
        raise ToolError("index needs expected_revision from your latest vegas_get_project.")
    if name in ("vegas_set_effect", "vegas_add_generated", "vegas_preview_effect", "vegas_add_subtitles") and "parameters" in arguments:
        arguments["parameters"] = [validate(item, PARAMETER, f"arguments.parameters[{index}]") for index, item in enumerate(arguments.get("parameters", []))]
    for parameter in arguments.get("parameters", []) if name in ("vegas_add_effect", "vegas_set_effect", "vegas_add_generated", "vegas_preview_effect", "vegas_add_subtitles") else []:
        times = [key["time"] for key in parameter.get("keyframes", [])]
        if any(later <= earlier for earlier, later in zip(times, times[1:])):
            raise ToolError("parameter keyframe times must strictly increase")
    if name in ("vegas_set_event_velocity", "vegas_set_track_motion"):
        times = [key["time"] for key in arguments.get("points" if name == "vegas_set_event_velocity" else "keyframes", [])]
        if times and (times[0] != 0 or any(later <= earlier for earlier, later in zip(times, times[1:]))):
            raise ToolError("times must start at 0 and strictly increase")
        if name == "vegas_set_track_motion" and not {"keyframes", "composite_mode", "composite_level"} & arguments.keys():
            raise ToolError("Supply keyframes, composite_mode and/or composite_level")
    if name == "vegas_set_captions" and not arguments.get("captions") and not arguments.get("replace"):
        raise ToolError("Supply captions, or replace=true to clear them")
    if name == "vegas_set_event_motion":
        times = [key["time"] for key in arguments["keyframes"]]
        if times[0] != 0 or any(later <= earlier for earlier, later in zip(times, times[1:])):
            raise ToolError("keyframe times must start at 0 and strictly increase")
    if name in ("vegas_add_effect", "vegas_remove_effect", "vegas_set_effect") and "event_id" not in arguments and "event_index" not in arguments:
        if "track_index" not in arguments:
            raise ToolError("Target an event (event_id or track_index+event_index) or a track (track_index alone)")
    elif name in EVENT_TOOLS:
        has_indices = "track_index" in arguments and "event_index" in arguments
        if "event_id" not in arguments and not has_indices:
            raise ToolError("Target the event with event_id, or with both track_index and event_index")
        if ("track_index" in arguments) != ("event_index" in arguments):
            raise ToolError("track_index and event_index must be supplied together")
    if name == "vegas_get_project":
        if any(int(value) > MAX_EVENT_ID for value in arguments.get("event_ids", [])):
            raise ToolError("arguments.event_ids holds an ID above the largest VEGAS event ID; use event_id values from get_project")
        if arguments.get("summary") and {"detail", "event_ids", "offset", "limit"} & {key for key in arguments if arguments[key]}:
            raise ToolError("summary lists every track without its events: leave out detail, event_ids, offset and limit, or drop summary to read events")
    if name == "vegas_get_project" and "end" in arguments and arguments["end"] <= arguments.get("start", 0):
        raise ToolError(f"arguments.end must be greater than arguments.start (got end={arguments['end']}, start={arguments.get('start', 0)})")
    if name == "vegas_set_project" and not {"width", "height", "fps", "render_quality"} & arguments.keys():
        raise ToolError("Supply width, height, fps and/or render_quality")
    if name == "vegas_add_generated":
        if "video_track" in arguments and "insert_at" in arguments:
            raise ToolError("Pass video_track or insert_at, not both")
        if "insert_at" in arguments and "expected_revision" not in arguments:
            raise ToolError("insert_at needs expected_revision from your latest vegas_get_project.")
        if arguments["kind"] == "text" and "text" not in arguments:
            raise ToolError("kind text needs text")
        if arguments["kind"] == "solid" and {"text", "font", "size"} & arguments.keys():
            raise ToolError("text, font and size apply to kind text only")
    if name == "vegas_set_markers" and not {"markers", "regions", "bpm", "beats_per_measure"} & arguments.keys() and not arguments.get("replace"):
        raise ToolError("Supply markers, regions, bpm or beats_per_measure, or replace=true")
    if name == "vegas_batch":
        if arguments.get("dry_run"):
            if "project_token" not in arguments:
                raise ToolError("dry_run needs project_token and expected_revision from your latest vegas_get_project: a forecast names the project it was made for.")
            if "preview_id" in arguments:
                raise ToolError("preview_id belongs to the apply call: a dry run returns a new one")
        elif "preview_id" in arguments and "project_token" not in arguments:
            raise ToolError("preview_id needs the project_token the dry run was made with")
        arguments["steps"] = [validate_step(arguments["steps"], index, arguments["expected_revision"]) for index in range(len(arguments["steps"]))]
    if name == "vegas_ripple" and (bool(arguments.get("delta")) == arguments.get("close_gap", False)):
        raise ToolError("Supply delta (seconds, not 0) or close_gap: true, not both")
    if name == "vegas_set_audio":
        if not {"volume_db", "envelope", "duck"} & arguments.keys():
            raise ToolError("Supply volume_db, envelope or duck")
        if "duck" in arguments:
            if "envelope" in arguments:
                raise ToolError("Supply envelope or duck, not both: duck writes the envelope")
            arguments["duck"] = validate(arguments["duck"], DUCK, "arguments.duck")
        times = [point["time"] for point in arguments.get("envelope", [])]
        if any(later <= earlier for earlier, later in zip(times, times[1:])):
            raise ToolError("envelope times must be strictly increasing")
    if name == "vegas_edit_event":
        if not EDIT.keys() & arguments.keys():
            raise ToolError("Supply at least one property to edit")
        validate_fades(arguments)
    elif name in ("vegas_save_project", "vegas_render"):
        output_path(arguments["path"], arguments.get("overwrite", False), veg=name == "vegas_save_project", label="arguments.path")
    elif name == "vegas_merge_project":
        if absolute_path(arguments["path"], file=True, label="arguments.path").suffix.lower() != ".veg":
            raise ToolError("arguments.path: the source must be a .veg project")
    elif name == "cutbridge_list_media":
        absolute_path(arguments["directory"], directory=True, label="arguments.directory")
    elif name == "cutbridge_download_asset":
        error = download_suffix_error(arguments["destination"])
        if error:
            raise ToolError(error)
        path = output_path(arguments["destination"], label="arguments.destination")
        output_path(str(path) + ".cutbridge.json", label="arguments.destination (rights file)")
    if name in INDEX_TARGETED and "event_id" not in arguments and "expected_revision" not in arguments:
        raise ToolError("Targeting by track_index/event_index (or a track alone) needs expected_revision from your latest "
                        "vegas_get_project; or target the event by event_id.")
    return arguments


def validate_spans(spans, label):
    for index, span in enumerate(spans):
        if span["end"] <= span["start"]:
            raise ToolError(f"{label}[{index}].end must be greater than start (got start={span['start']}, end={span['end']})")


def validate_quality(arguments):
    """cutbridge_quality_check: run an audit of path, or read a stored one (workspace and audit)."""
    paging = {"offset", "limit", "domain", "audit_key"}
    if "audit" in arguments:
        extra = arguments.keys() - {"workspace", "audit"} - paging
        if extra or "workspace" not in arguments:
            raise ToolError("Reading a stored audit takes workspace and audit, with optional offset, limit, domain and audit_key"
                            + (f" (got {', '.join(sorted(extra))})" if extra else ""))
        absolute_path(arguments["workspace"], directory=True, label="arguments.workspace")
        return
    if "path" not in arguments:
        raise ToolError("Pass path to audit a render, or workspace and audit to read a stored audit")
    absolute_path(arguments["path"], file=True, label="arguments.path")
    if "workspace" in arguments:
        absolute_path(arguments["workspace"], directory=True, label="arguments.workspace")
    for key, schema in (("expect", EXPECT), ("intent", INTENT)):   # advertised short, checked in full
        if key in arguments:
            arguments[key] = validate(arguments[key], schema, f"arguments.{key}")
    validate_spans(arguments.get("expect", {}).get("allowed_black", []), "arguments.expect.allowed_black")
    for key in ("silence", "still", "dark", "bright"):
        validate_spans(arguments.get("intent", {}).get(key, []), f"arguments.intent.{key}")
    if "music" in arguments:
        absolute_path(arguments["music"]["path"], file=True, label="arguments.music.path")
    for index, stem in enumerate(arguments.get("stems", [])):
        absolute_path(stem["path"], file=True, label=f"arguments.stems[{index}].path")
    if "preflight_job_id" in arguments and "render_job_id" not in arguments:
        raise ToolError("preflight_job_id needs render_job_id: a preflight says nothing about this file until the render that made it is named")


def full_schema(name):
    """A tool's input schema with the parts tools/list advertises short written out, as validate_tool applies them (python -m cutbridge --describe)."""
    schema = TOOL_MAP[name]["inputSchema"]
    parameters = {"type": "array", "maxItems": 32, "items": PARAMETER}
    long = {"cutbridge_quality_check": {"expect": EXPECT, "intent": INTENT}, "vegas_set_audio": {"duck": DUCK},
            "cutbridge_fx_preview": {"variants": {**FX_VARIANTS, "items": FX_VARIANT}},
            **{tool_name: {"parameters": parameters} for tool_name in ("vegas_set_effect", "vegas_add_generated", "vegas_preview_effect")},
            "vegas_add_subtitles": {"parameters": {**parameters, "maxItems": 30}}}.get(name, {})
    properties = {**schema["properties"], **long}
    if name == "cutbridge_fx_bake":
        bakes = properties["bakes"]
        item = bakes["items"]
        properties["bakes"] = {**bakes, "items": {**item, "properties": {**item["properties"], "chain": FX_CHAIN}}}
    return {**schema, "properties": properties}


def validate_fades(fields, label="arguments"):
    if "duration" in fields:
        for key in ("fade_in", "fade_out"):
            if fields.get(key, 0) > fields["duration"]:
                raise ToolError(f"{label}.{key} ({fields[key]}) must not exceed duration ({fields['duration']})")
