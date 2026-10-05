"""Closed MCP tool schemas and validation without external dependencies."""

import math
import os
import re
from pathlib import Path

MAX_SECONDS = 2592000  # Protocol.Seconds/Number ceiling in vegas/Protocol.cs
MAX_EVENT_ID = 2**63 - 1
MEDIA_EXTENSIONS = frozenset(".mp4 .mov .mxf .avi .mkv .webm .m4v .mts .m2ts .mpg .mpeg .wmv .wav .mp3 .flac .aac .m4a .ogg .aiff .aif .wma .png .jpg .jpeg .gif .bmp .tif .tiff .webp".split())
# Downloads may also be subtitles, fonts and LUTs; nothing executable, scriptable or archive-like.
DOWNLOAD_EXTENSIONS = MEDIA_EXTENSIONS | frozenset(".srt .vtt .ttf .otf .cube".split())
RESERVED_NAMES = frozenset("CON PRN AUX NUL COM1 COM2 COM3 COM4 COM5 COM6 COM7 COM8 COM9 LPT1 LPT2 LPT3 LPT4 LPT5 LPT6 LPT7 LPT8 LPT9".split())


class ToolError(ValueError):
    """An input or local bridge error safe to report to the client."""


def obj(properties, required=(), **extra):
    return {"type": "object", "properties": properties, "required": list(required),
            "additionalProperties": False, **extra}


TEXT = {"type": "string", "minLength": 1, "maxLength": 4096}
PATH = {**TEXT, "description": "Absolute local filesystem path."}
TIME = {"type": "number", "minimum": 0, "maximum": MAX_SECONDS}
DURATION = {"type": "number", "exclusiveMinimum": 0, "maximum": MAX_SECONDS}
INDEX = {"type": "integer", "minimum": 0, "maximum": 100000}
TRACK = {"type": "integer", "minimum": 0, "maximum": 31}
BOOL = {"type": "boolean"}
EVENT_ID = {"type": "string", "pattern": "^[0-9]{1,19}$",
            "description": "Stable VEGAS event ID from get_project; survives insertions and deletions."}
EVENT = {"event_id": EVENT_ID,
         "track_index": {**INDEX, "description": "Absolute project track index (as in get_project), with event_index."},
         "event_index": {**INDEX, "description": "Event index on that track."}}
# A command prepared on another project or timeline state is refused unchanged. expected_revision is
# required when the target is an index (see INDEX_TARGETED).
GUARD = {"project_token": {"type": "string", "pattern": "^[0-9a-f]{32}$"},
         "expected_revision": {"type": "string", "pattern": "^[0-9a-f]{16}$",
                               "description": "From get_project; required for index targeting."}}
EDIT = {"start": TIME, "duration": DURATION, "offset": TIME, "mute": BOOL,
        "fade_in": TIME, "fade_out": TIME}
PAGE = {"offset": {"type": "integer", "minimum": 0, "maximum": 10000000},
        "limit": {"type": "integer", "minimum": 1, "maximum": 500},
        "track_indices": {"type": "array", "items": INDEX, "minItems": 1, "maxItems": 256},
        "start": TIME, "end": DURATION,
        "detail": {"type": "boolean", "default": False,
                   "description": "Add audio track volume and envelope, video track compositing and per-event motion keyframes."}}
DB = {"type": "number", "minimum": -60, "maximum": 12}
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
SIZE = {"type": "number", "minimum": 1, "maximum": 100000}
PARAMETER = obj({"name": TEXT, "number": NUMBER, "boolean": BOOL, "choice": TEXT,
                 "color": {"type": "array", "items": {"type": "number", "minimum": 0, "maximum": 1}, "minItems": 3, "maxItems": 4},
                 "point": {"type": "array", "items": NUMBER, "minItems": 2, "maxItems": 2},
                 "keyframes": {"type": "array", "minItems": 1, "maxItems": 64, "items": obj(
                     {"time": TIME, "number": NUMBER,
                      "interpolation": {"type": "string", "enum": ["linear", "hold", "slow", "fast", "smooth", "sharp"], "default": "linear"}},
                     ("time", "number"))}},
                ("name",), minProperties=2, maxProperties=2)

# Read-only tools never change the project or any file. get_project, list_renderers and list_effects go
# through the VEGAS job queue (they occupy the job slot) but do not touch the project. probe_media is
# excluded: VEGAS may add references to its media pool. Media tools (ffprobe/ffmpeg) are excluded on
# purpose: they write cache files next to the mailbox.
READ_ONLY_TOOLS = frozenset(("cutbridge_status", "cutbridge_job_status", "cutbridge_list_media",
                             "vegas_get_project", "vegas_list_renderers", "vegas_list_effects"))
DESTRUCTIVE_TOOLS = frozenset(("vegas_delete_event", "vegas_undo_last", "vegas_render", "vegas_save_project",
                               "vegas_cancel_render"))


def tool(name, description, schema):
    read_only = name in READ_ONLY_TOOLS
    annotations = {"readOnlyHint": read_only, "openWorldHint": name == "cutbridge_download_asset"}
    if not read_only:
        annotations["destructiveHint"] = name in DESTRUCTIVE_TOOLS
    return {"name": name, "description": description, "inputSchema": schema, "annotations": annotations}


TOOLS = [
    tool("cutbridge_report_session", "Declare this session's model or client label for the VEGAS window. Only report an identity you actually know; clear with an empty string after an unknown model switch. Declarations are not verification.",
         obj({"model": {"type": "string", "maxLength": 160},
              "client_label": {"type": "string", "maxLength": 160}}, minProperties=1)),
    tool("cutbridge_status", "Check the local VEGAS connector and bridge directory.", obj({})),
    tool("cutbridge_job_status", "Poll a submitted job. Never automatically retry a failed edit.",
         obj({"job_id": {"type": "string", "pattern": "^[0-9a-f]{32}$"}}, ("job_id",))),
    tool("cutbridge_list_media", "List media files in a local directory, without following symlinks. Results are bounded.",
         obj({"directory": PATH, "recursive": {**BOOL, "default": False}}, ("directory",))),
    tool("cutbridge_download_asset", "Download a direct public HTTPS asset and record supplied source and rights metadata. This does not verify a license. Returns a job to poll.",
         obj({"url": TEXT, "destination": PATH, "source": TEXT,
              "author": {"type": "string", "maxLength": 4096}, "license": TEXT,
              "credits": {"type": "string", "maxLength": 16384},
              "user_selected": {**BOOL, "default": False},
              "max_bytes": {"type": "integer", "minimum": 1,
                            "maximum": 536870912, "default": 104857600}},
             ("url", "destination", "source", "author", "license", "credits"))),
    tool("cutbridge_media_info", "Verified metadata from ffprobe: container, duration, streams (codec, size, real frame rate, audio layout). Cached. Reports variable_rate when the average and nominal frame rates differ.",
         obj({"path": PATH}, ("path",))),
    tool("cutbridge_extract_frame", "Write one JPEG/PNG still at a timecode (seconds) to the media cache and return its path, size and the observed frame time. A sample for you to look at, not an analysis of the content.",
         obj({"path": PATH, "time": TIME, "width": {"type": "integer", "minimum": 64, "maximum": 1920, "default": 960},
              "format": {"type": "string", "enum": ["jpg", "png"], "default": "jpg"}}, ("path", "time"))),
    tool("cutbridge_contact_sheet", "Write one contact sheet of evenly spaced frames (max 36) with burned timecodes. Returns the path and the observed frame times in reading order. One seek per tile; grey filler for missing tiles; warns with repeated_tiles when frames repeat; columns are capped at count. Frames are samples, not an understanding.",
         obj({"path": PATH, "start": TIME, "end": DURATION, "count": {"type": "integer", "minimum": 1, "maximum": 36, "default": 16},
              "columns": {"type": "integer", "minimum": 1, "maximum": 8, "default": 4},
              "tile_width": {"type": "integer", "minimum": 64, "maximum": 640, "default": 320}, "labels": {**BOOL, "default": True}},
             ("path",))),
    tool("cutbridge_check_render", "Check a render in one decoding pass: container_duration, decoded_seconds/frames, decode_errors, black intervals (black_intervals_total/truncated, mostly_black_intervals), problems, warnings, has_video, audio_stream_count and loudness. Clean only if ok is true and there are no black intervals. Run on every render. Measurements, not a viewing.",
         obj({"path": PATH, "black_min_duration": {"type": "number", "minimum": 0, "maximum": 10},
              "expect": obj({"duration": DURATION, "width": SIZE, "height": SIZE, "fps": {"type": "number", "minimum": 1, "maximum": 240},
                             "max_black_seconds": TIME})}, ("path",))),
    tool("cutbridge_audio_levels","Measure RMS loudness (dBFS) per window over a range, with the eight loudest windows. The window is automatic (range/1000, 1-60 s) unless given, and returned; audio_stream is the audio-stream rank. Does not identify speech or events.",
         obj({"path": PATH, "start": TIME, "end": DURATION, "window": {"type": "number", "minimum": 0.1, "maximum": 60},
              "audio_stream": {"type": "integer", "minimum": 0, "default": 0}},
             ("path",))),
    tool("vegas_get_project","Inspect project, tracks and events with stable event_id, project_token and revision. Paginate with offset/limit (max 500); filter by track_indices and a [start, end) time window. Follow next_offset until null.",
         obj({**PAGE, **GUARD})),
    tool("vegas_list_renderers", "List installed renderers and exact template names.", obj({})),
    tool("vegas_probe_media", "Read durations and streams for up to 100 local media files before planning a montage.",
         obj({"paths": {"type": "array", "items": PATH, "minItems": 1, "maxItems": 100}}, ("paths",))),
    tool("vegas_set_project", "Change supplied video properties (width, height and/or fps) in the current project.",
         obj({"width": {"type": "integer", "minimum": 16, "maximum": 16384},
              "height": {"type": "integer", "minimum": 16, "maximum": 16384},
              "fps": {"type": "number", "minimum": 1, "maximum": 240}, **GUARD}, minProperties=1)),
    tool("vegas_add_clips", "Add clips without clearing the timeline. All clips are preflighted before editing. Times are seconds.",
         obj({"clips": {"type": "array", "items": CLIP, "minItems": 1, "maxItems": 256}, **GUARD}, ("clips",))),
    tool("vegas_edit_event", "Edit supplied properties on one event. Target it by event_id (preferred) or by track_index+event_index; when both are given they must match.",
         obj({**EVENT, **EDIT, **GUARD})),
    tool("vegas_split_event", "Split one event at an absolute timeline time strictly inside it. Target by event_id or indices.",
         obj({**EVENT, "position": TIME, **GUARD}, ("position",))),
    tool("vegas_delete_event", "Delete only the selected event, using VEGAS undo. Target by event_id or indices.",
         obj({**EVENT, **GUARD})),
    tool("vegas_set_audio", "Set an audio track's gain (volume_db, -60..+12) and/or replace its volume automation with envelope points {time, volume_db} (strictly increasing, inside the project). Refuses to overwrite existing automation unless replace_envelope=true. The reply is read back from VEGAS (use get_project detail=true to inspect). Track index is the absolute project index.",
         obj({"track_index": {**INDEX, "description": "Absolute project track index of an audio track."}, "volume_db": DB,
              "envelope": {"type": "array", "items": obj({"time": TIME, "volume_db": DB}, ("time", "volume_db")), "minItems": 1, "maxItems": 500},
              "replace_envelope": {**BOOL, "default": False}, **GUARD}, ("track_index",))),
    tool("vegas_set_event_speed", "Set one event's playback rate (0.1..4; 0.5 is half speed). The event keeps its timeline start and duration, so a slower rate shows less of the source. Edit the linked audio event separately: its pitch follows the rate. Reply reports the rate and source seconds actually used. Target by event_id or indices.",
         obj({**EVENT, "rate": {"type": "number", "minimum": 0.1, "maximum": 4}, **GUARD}, ("rate",))),
    tool("vegas_set_event_motion", "Set a video event's pan/crop as source-pixel rectangles {time, x, y, width, height, interpolation?} (origin top-left; time in seconds from the event start; the first keyframe is at 0; up to 16). A rectangle smaller than the source crops and zooms; a larger one shrinks the source inside the frame. Use a rectangle with the project's aspect ratio to avoid distortion. Refuses to replace existing pan/crop unless replace=true. The reply is read back from VEGAS. Target by event_id or indices.",
         obj({**EVENT, "keyframes": {"type": "array", "minItems": 1, "maxItems": 16, "items": obj(
              {"time": TIME, "x": {"type": "number", "minimum": -100000, "maximum": 100000}, "y": {"type": "number", "minimum": -100000, "maximum": 100000},
               "width": SIZE, "height": SIZE,
               "interpolation": {"type": "string", "enum": ["linear", "hold", "slow", "fast", "smooth", "sharp"], "default": "linear"}},
              ("time", "x", "y", "width", "height"))},
              "replace": {**BOOL, "default": False}, **GUARD}, ("keyframes",))),
    tool("vegas_list_effects", "List installed VEGAS video effects (kind=video) or transitions (kind=transition) with exact names. With name: its exact preset names. Effect inputs exist only on an attached effect: vegas_add_effect returns them. Read-only.",
         obj({"kind": {"type": "string", "enum": ["video", "transition"], "default": "video"}, "name": TEXT})),
    tool("vegas_add_effect", "Add one installed video effect to an event (event_id or indices) or to a whole video track (track_index alone, absolute index). Optional exact preset, then OFX parameters, each with exactly one of number, boolean, choice, color [r,g,b(,a)] 0..1, point [x,y], or keyframes [{time, number, interpolation?}] in seconds from the event start (Double parameters). A failed call removes the effect it added. The reply is read back from VEGAS.",
         obj({**EVENT, "plugin": TEXT, "preset": TEXT,
              "parameters": {"type": "array", "maxItems": 32, "items": PARAMETER}, **GUARD}, ("plugin",))),
    tool("vegas_remove_effect", "Remove one video effect from an event (event_id or indices) or a video track (track_index alone): index in its chain as read from get_project detail=true, and the plug-in name read there, so a changed chain is refused.",
         obj({**EVENT, "index": {"type": "integer", "minimum": 0, "maximum": 1000}, "plugin": TEXT, **GUARD}, ("index", "plugin"))),
    tool("vegas_set_transition", "Put an installed transition on a video event's fade-in (side=in) or fade-out (side=out) and set that fade's duration. Between two events it needs them to overlap by that duration; otherwise it blends with the tracks below (or black). Target by event_id or indices.",
         obj({**EVENT, "side": {"type": "string", "enum": ["in", "out"]}, "plugin": TEXT, "preset": TEXT,
              "duration": {"type": "number", "minimum": 0.001, "maximum": 3600}, **GUARD}, ("side", "plugin", "duration"))),
    tool("vegas_undo_last", "Undo the most recent completed CutBridge timeline mutation by its job_id, only if the timeline is unchanged since. Reports whether the prior revision was restored.",
         obj({"job_id": {"type": "string", "pattern": "^[0-9a-f]{32}$"},
              "project_token": GUARD["project_token"]}, ("job_id",))),
    tool("vegas_save_project", "Save to an absolute .veg path. Parent must exist. Existing files require explicit overwrite=true.",
         obj({"path": PATH, "overwrite": {**BOOL, "default": False}, **GUARD}, ("path",))),
    tool("vegas_render", "Render the project or the [start, start+duration) region with exact installed renderer/template names. Existing files require overwrite=true. The reply lists the template's size and frame rate and warnings when they differ from the project or the sources. The render is written next to the output as <name>.cutbridge-<job>.partial.<ext> and moved to the final path only when it completes, so a cancelled or failed render does not touch an existing file.",
         obj({"path": PATH, "renderer": TEXT, "template": TEXT, "start": TIME,
              "duration": DURATION, "overwrite": {**BOOL, "default": False}, **GUARD},
             ("path", "renderer", "template"))),
    tool("vegas_cancel_render", "Ask VEGAS to stop a running render job. It does not use the job queue; poll the render job, which then fails as cancelled.",
         obj({"job_id": {"type": "string", "pattern": "^[0-9a-f]{32}$"}}, ("job_id",))),
]
TOOL_MAP = {entry["name"]: entry for entry in TOOLS}
MEDIA_TOOLS = ("cutbridge_media_info", "cutbridge_extract_frame", "cutbridge_contact_sheet", "cutbridge_audio_levels", "cutbridge_check_render")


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


def within_output_root(path):
    """Optional confinement: CUTBRIDGE_OUTPUT_ROOT unset means no restriction (the default)."""
    root = os.environ.get("CUTBRIDGE_OUTPUT_ROOT")
    if not root:
        return True
    root_real = os.path.normcase(os.path.realpath(root))
    target = os.path.normcase(os.path.join(os.path.realpath(path.parent), path.name))
    return target.startswith(root_real.rstrip("\\/") + os.sep)


def output_path(value, overwrite=False, *, veg=False, label="path"):
    path = absolute_path(value, label=label)
    if veg and path.suffix.lower() != ".veg":
        raise ToolError(f"{label}: project path must have the .veg extension")
    if not path.parent.is_dir():
        raise ToolError(f"{label}: output parent does not exist: {path.parent}")
    if not within_output_root(path):
        raise ToolError(f"{label}: output must be inside CUTBRIDGE_OUTPUT_ROOT ({os.environ.get('CUTBRIDGE_OUTPUT_ROOT')}).")
    if path.is_dir():
        raise ToolError(f"{label}: output path is a directory; give a file name: {path}")
    if path.exists() and not overwrite:
        raise ToolError(f"{label}: file exists: {path}. Pass overwrite=true only if the user asked to replace it; otherwise choose a new name.")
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
               "vegas_set_event_motion", "vegas_add_effect", "vegas_remove_effect", "vegas_set_transition")
INDEX_TARGETED = EVENT_TOOLS + ("vegas_set_audio",)


def validate_tool(name, arguments):
    """Validate and normalize arguments; returns the normalized copy to use."""
    entry = TOOL_MAP.get(name)
    if entry is None:
        raise ToolError(f"Unknown tool: {name}")
    arguments = validate(arguments, entry["inputSchema"])
    if "event_id" in arguments and int(arguments["event_id"]) > MAX_EVENT_ID:
        raise ToolError("arguments.event_id exceeds the largest VEGAS event ID; use an event_id from get_project")
    if name == "vegas_add_clips":
        for index, clip in enumerate(arguments["clips"]):
            absolute_path(clip["path"], file=True, label=f"arguments.clips[{index}].path")
            validate_fades(clip, f"arguments.clips[{index}]")
    elif name == "vegas_probe_media":
        for index, path in enumerate(arguments["paths"]):
            absolute_path(path, file=True, label=f"arguments.paths[{index}]")
    elif name in MEDIA_TOOLS:
        absolute_path(arguments["path"], file=True, label="arguments.path")
        if "end" in arguments and arguments["end"] <= arguments.get("start", 0):
            raise ToolError(f"arguments.end must be greater than arguments.start (got end={arguments['end']}, start={arguments.get('start', 0)})")
    for parameter in arguments.get("parameters", []) if name == "vegas_add_effect" else []:
        times = [key["time"] for key in parameter.get("keyframes", [])]
        if any(later <= earlier for earlier, later in zip(times, times[1:])):
            raise ToolError("parameter keyframe times must strictly increase")
    if name == "vegas_set_event_motion":
        times = [key["time"] for key in arguments["keyframes"]]
        if times[0] != 0 or any(later <= earlier for earlier, later in zip(times, times[1:])):
            raise ToolError("keyframe times must start at 0 and strictly increase")
    if name in ("vegas_add_effect", "vegas_remove_effect") and "event_id" not in arguments and "event_index" not in arguments:
        if "track_index" not in arguments:
            raise ToolError("Target an event (event_id or track_index+event_index) or a video track (track_index alone)")
    elif name in EVENT_TOOLS:
        has_indices = "track_index" in arguments and "event_index" in arguments
        if "event_id" not in arguments and not has_indices:
            raise ToolError("Target the event with event_id, or with both track_index and event_index")
        if ("track_index" in arguments) != ("event_index" in arguments):
            raise ToolError("track_index and event_index must be supplied together")
    if name == "vegas_get_project" and "end" in arguments and arguments["end"] <= arguments.get("start", 0):
        raise ToolError(f"arguments.end must be greater than arguments.start (got end={arguments['end']}, start={arguments.get('start', 0)})")
    if name == "vegas_set_project" and not {"width", "height", "fps"} & arguments.keys():
        raise ToolError("Supply width, height and/or fps")
    if name == "vegas_set_audio":
        if "volume_db" not in arguments and "envelope" not in arguments:
            raise ToolError("Supply volume_db and/or envelope")
        times = [point["time"] for point in arguments.get("envelope", [])]
        if any(later <= earlier for earlier, later in zip(times, times[1:])):
            raise ToolError("envelope times must be strictly increasing")
    if name == "vegas_edit_event":
        if not EDIT.keys() & arguments.keys():
            raise ToolError("Supply at least one property to edit")
        validate_fades(arguments)
    elif name in ("vegas_save_project", "vegas_render"):
        output_path(arguments["path"], arguments.get("overwrite", False), veg=name == "vegas_save_project", label="arguments.path")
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


def validate_fades(fields, label="arguments"):
    if "duration" in fields:
        for key in ("fade_in", "fade_out"):
            if fields.get(key, 0) > fields["duration"]:
                raise ToolError(f"{label}.{key} ({fields[key]}) must not exceed duration ({fields['duration']})")
