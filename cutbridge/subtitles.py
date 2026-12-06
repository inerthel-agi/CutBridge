"""Subtitle cues: SRT parsing, word groups, line wrapping and styles, turned into the connector's add_subtitles action.

Everything here is pure text work; the connector draws each cue as one Titles & Text event.
"""

import re
from pathlib import Path

from .schemas import ToolError

MAX_CUES = 500
MAX_SRT_BYTES = 2 * 1024 * 1024
MIN_CUE = 0.05  # seconds: a shorter cue after trimming an overlap is refused, not drawn for a frame or two
TIMING = re.compile(r"(\d{1,3}):(\d{2}):(\d{2})[,.](\d{1,3})\s*-->\s*(\d{1,3}):(\d{2}):(\d{2})[,.](\d{1,3})")
TAG = re.compile(r"<[^>]*>|\{\\[^}]*\}")  # <i>, <font ...> and {\an8}-style overrides; VEGAS would draw them as text

# size is the Titles & Text point size (24 is about 9% of the frame height, measured at 3840x2160 only).
# Location is the text centre as a frame fraction, y counted from the bottom (measured in VEGAS 23, docs/verification.md).
STYLES = {
    "clean": {"font": "Arial", "size": 16, "color": [1, 1, 1, 1]},
    "bold": {"font": "Arial Black", "size": 24, "color": [1, 0.85, 0.1, 1]},
    "minimal": {"font": "Segoe UI", "size": 13, "color": [1, 1, 1, 0.9]},
}
POSITIONS = {"bottom": [0.5, 0.15], "center": [0.5, 0.5], "top": [0.5, 0.85]}
# A black outline on every style: white text without one vanished over a white picture (measured in VEGAS 23). OutlineWidth 8
# drew a stroke of about 3 px around Arial 16 at 1080 lines; 2 was barely visible, 16 started to eat into the letters.
OUTLINE = [{"name": "OutlineWidth", "number": 8}, {"name": "OutlineColor", "color": [0, 0, 0, 1]}]


def _seconds(h, m, s, ms):
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms.ljust(3, "0")) / 1000


def parse_srt(text):
    """SRT text to [{start, end, text}]; tags stripped, blocks without text skipped, bad timing lines refused."""
    cues = []
    for block in re.split(r"\n\s*\n", text.lstrip("﻿").replace("\r\n", "\n").replace("\r", "\n").strip()):
        lines = block.split("\n")
        at = next((k for k, line in enumerate(lines) if "-->" in line), None)
        if at is None:
            continue  # a stray number or note
        timing = TIMING.search(lines[at])
        if timing is None:
            raise ToolError(f"SRT timing not understood: {lines[at][:80]!r}")
        start, end = _seconds(*timing.groups()[:4]), _seconds(*timing.groups()[4:])
        body = "\n".join(line.strip() for line in (TAG.sub("", line) for line in lines[at + 1:]) if line.strip())
        if body and end > start:
            cues.append({"start": round(start, 3), "end": round(end, 3), "text": body})
    return cues


def read_srt(path):
    path = Path(path)
    if path.suffix.lower() != ".srt":
        raise ToolError("srt_path must be an .srt file")
    if path.stat().st_size > MAX_SRT_BYTES:
        raise ToolError(f"srt_path is larger than {MAX_SRT_BYTES} bytes")
    return parse_srt(path.read_bytes().decode("utf-8-sig", "replace"))


def group_words(cue, words):
    """Split a cue into groups of `words` words, timed in proportion to their characters (short vlog captions)."""
    tokens = cue["text"].split()
    groups = [" ".join(tokens[k:k + words]) for k in range(0, len(tokens), words)]
    total = sum(len(group) + 1 for group in groups)
    out, at, length = [], cue["start"], cue["end"] - cue["start"]
    for group in groups:
        end = at + length * (len(group) + 1) / total
        out.append({"start": round(at, 3), "end": round(end, 3), "text": group})
        at = end
    out[-1]["end"] = cue["end"]
    return out


def wrap(text, width):
    """Greedy wrap of each line to `width` characters; a longer single word stays whole."""
    lines = []
    for line in text.split("\n"):
        current = ""
        for word in line.split():
            if current and len(current) + 1 + len(word) > width:
                lines.append(current)
                current = word
            else:
                current = f"{current} {word}" if current else word
        lines.append(current)
    return "\n".join(line for line in lines if line)


def connector_params(arguments):
    """Arguments of vegas_add_subtitles to the add_subtitles action, plus warnings for the receipt."""
    cues = read_srt(arguments["srt_path"]) if "srt_path" in arguments else [dict(cue) for cue in arguments["cues"]]
    if not cues:
        raise ToolError("No cue with text was found")
    offset = arguments.get("shift", 0)
    # within: the timeline span the source plays in (the event); cues are cut to it, those outside dropped.
    low, high = (arguments["within"]["start"], arguments["within"]["end"]) if "within" in arguments else (0, float("inf"))
    kept = []
    for cue in cues:
        if cue["end"] <= cue["start"]:
            raise ToolError(f"cue at {cue['start']} s must end after it starts")
        start, end = max(cue["start"] + offset, low), min(cue["end"] + offset, high)
        if end - start >= MIN_CUE:
            kept.append({**cue, "start": round(start, 3), "end": round(end, 3)})
    if not kept:
        raise ToolError("No cue falls inside the timeline span (check shift and within)")
    cues = kept
    if arguments.get("words_per_cue"):
        cues = [part for cue in cues for part in group_words(cue, arguments["words_per_cue"])]
    cues.sort(key=lambda cue: cue["start"])
    warnings, trimmed = [], 0
    for previous, cue in zip(cues, cues[1:]):
        if previous["end"] > cue["start"]:  # rolling captions overlap; two titles overlapping on one track crossfade
            previous["end"], trimmed = cue["start"], trimmed + 1
            if previous["end"] - previous["start"] < MIN_CUE:
                raise ToolError(f"cue at {previous['start']} s overlaps the next one almost entirely; fix the timing first")
    if trimmed:
        warnings.append(f"{trimmed} cues overlapped the next one and were shortened to end where it starts")
    if len(cues) > MAX_CUES:
        raise ToolError(f"{len(cues)} cues; at most {MAX_CUES} per call. Split the timeline into several calls")
    width = arguments.get("max_line_chars", 42)
    style = STYLES[arguments.get("style", "clean")]
    parameters = [{"name": "TextColor", "color": style["color"]},
                  {"name": "Location", "point": POSITIONS[arguments.get("position", "bottom")]},
                  *OUTLINE, *arguments.get("parameters", [])]   # the caller's parameters come last, so they win
    params = {"cues": [{"start": cue["start"], "duration": round(cue["end"] - cue["start"], 3),
                        "text": wrap(cue["text"], width) if width else cue["text"]} for cue in cues],
              "font": arguments.get("font", style["font"]), "size": arguments.get("size", style["size"]),
              "parameters": parameters}
    for key in ("video_track", "insert_at", "project_token", "expected_revision"):
        if key in arguments:
            params[key] = arguments[key]
    return params, warnings
