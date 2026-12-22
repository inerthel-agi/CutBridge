"""Speech ducking: the volume envelope that lowers a music track under speech.

Pure: no VEGAS, no FFmpeg. vegas_set_audio's duck field is expanded here into the plain envelope the connector already
accepts, so the connector's contract does not change. Times are timeline seconds, values dB relative to the track (0 outside
speech). Speech comes in file seconds with shift (timeline time of file 0 s), as in vegas_add_subtitles.
"""

import math

from .schemas import ToolError

MAX_POINTS = 500   # the envelope limit of vegas_set_audio


def envelope(duck):
    """(points, info) for a validated duck dict: points are {time, volume_db} sorted by time, info counts the passages used."""
    shift = duck.get("shift", 0)
    low, high = (duck["within"]["start"], duck["within"]["end"]) if "within" in duck else (0.0, math.inf)
    depth = duck.get("depth_db", -12)
    attack, hold, release = duck.get("attack", 0.15), duck.get("hold", 0.2), duck.get("release", 0.8)
    passages = []
    for cue in duck["speech"]:
        start, end = max(cue["start"] + shift, low), min(cue["end"] + shift, high)   # cut to the span within plays
        if end > start:
            passages.append([start, end])
    passages.sort()
    merged = []
    for start, end in passages:
        # Passages closer than attack + hold + release cannot each finish their release before the next attack: one passage.
        if merged and start - merged[-1][1] <= attack + hold + release:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    if not merged:
        raise ToolError("No speech falls inside the timeline (check shift and within).")
    raw = []
    for start, end in merged:
        if start > 0:   # the attack ends when the speech starts; a shorter one when the speech starts right after 0 s
            raw.append((max(start - attack, 0.0), 0.0))
        # within cuts the speech, not the envelope: the music comes back after a clip that ends mid-sentence.
        raw += [(start, depth), (end + hold, depth), (end + hold + release, 0.0)]
    if raw[0][0] > 0:
        raw.insert(0, (0.0, 0.0))   # the envelope's origin holds 0 dB up to the first ramp
    points = []
    for time, value in raw:
        time = round(time, 3)
        if points and time == points[-1]["time"]:
            points.pop()
        points.append({"time": time, "volume_db": value})
    if len(points) > MAX_POINTS:
        raise ToolError(f"duck needs {len(points)} envelope points (max {MAX_POINTS}): raise release or hold, or give longer passages.")
    return points, {"intervals": len(merged), "points": len(points)}
