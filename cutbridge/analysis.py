"""Measures of one media file in bounded windows: stream clocks, picture (cuts, per-frame signal, shots) and sound (blocks,
silences, transients, level changes). Analysis only: nothing is stored here (the index does that) and no measure is a verdict.

File time is what an input -ss counts: the earliest stream is 0. A window owns its core [start, end) and reads OVERLAP seconds
beyond each side; a cut, frame, block or transient belongs to the window whose core holds its time, so one event is reported once.
Picture times are integer microseconds. At a constant rate a frame sits on that rate's grid, so two decodes of the same frames
agree exactly. Per-frame values live in arrays inside one window's result, never as objects kept beyond it.
"""

import json
import math
import operator
import os
import re
import statistics
import subprocess
import time
import uuid
from array import array
from bisect import bisect_left
from collections import Counter
from fractions import Fraction

from . import clocks, detectors, media, profiles
from .schemas import ToolError

RECIPES = {"picture": 2, "sound": 2}     # kind -> version: part of every derived fact's key (sound 2: transients carry level_db; picture 2: thumbnails)
CORE, OVERLAP = 600, 2                    # seconds per window, and seconds each window reads beyond its core
# What each derived fact depends on (index.unit_id keys a unit by source, kind, recipe, stream and core). A change of one parameter
# recomputes only the units whose key holds it; test_index checks each row. OVERLAP is in no key: changing it requires a RECIPES bump.
DEPENDS = {"picture unit": ("source content", "stream", "CORE (core)", "RECIPES picture", "OVERLAP needs a RECIPES bump"),
           "sound unit": ("source content", "stream", "CORE (core)", "RECIPES sound", "OVERLAP needs a RECIPES bump"),
           "shot": ("picture units and their cuts",), "sound observation": ("sound units",),
           "label, speech": ("annotation document only: never recomputed",)}
THREADS = str(min(4, os.cpu_count() or 1))  # ffmpeg decoder threads per decode
THUMB = (16, 9)                           # the grey thumbnail of each half second
SCDET = 10                                # scene threshold: media.detect's default
CLIPPED_HIGH, CLIPPED_LOW = 250.0, 5.0    # 90th percentile of luma at or above 250, or 10th at or below 5 (of 255)
SHAKY = 4.0                               # median frame-to-frame luma change (of 255): a proxy for shake, not a camera measurement
SILENT_DB = -120.0                        # floor of a level: digital silence
BLOCK_SECONDS = 5                         # sound blocks: rms and peak per 5 s
SILENCE_SECONDS = 0.1                     # silence is judged per 0.1 s block
MAX_PALETTE = 6
TRANSIENT_SECONDS = 0.005                 # a transient is a point: its observation spans the attack's first 5 ms
FRAME_LINE = re.compile(r"frame:\s*\d+\s+pts:\s*\S+\s+pts_time:(\S+)")
CANCEL_POLL = 0.2                         # seconds between two looks at the cancel flag while FFmpeg runs


class Cancelled(Exception):
    """analyse was asked to stop, before or during its decode. The caller keeps the units it completed."""


def _run_cancellable(command, timeout, cwd, cancelled):
    """media._run, except that a cancel kills FFmpeg within CANCEL_POLL seconds and raises Cancelled: a stopped decode keeps nothing."""
    if cancelled is None:
        return media._run(command, timeout, cwd=cwd)
    process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd)
    started = time.monotonic()
    try:
        while True:
            try:
                out, err = process.communicate(timeout=CANCEL_POLL)
                break
            except subprocess.TimeoutExpired:
                if cancelled():
                    raise Cancelled() from None
                if time.monotonic() - started > timeout:
                    raise ToolError(f"{os.path.splitext(os.path.basename(command[0]))[0]} exceeded {timeout}s; nothing was changed") from None
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()
    if process.returncode:
        raise ToolError(f"{os.path.splitext(os.path.basename(command[0]))[0]} failed: {err.decode('utf-8', 'replace')[-400:].strip()}")
    return subprocess.CompletedProcess(command, process.returncode, out, err)


def _us(seconds):
    """An exact time in whole microseconds, half up."""
    return (clocks.exact(seconds) * 1_000_000 + Fraction(1, 2)).__floor__()


def _sec(us):
    return us / 1_000_000


def _ratio(text):
    """'30000/1001', '1:1' or '20' as a fraction; None when absent, zero or unknown ('N/A', '0/0')."""
    match = re.fullmatch(r"\s*(\d+)(?:\s*[/:]\s*(\d+))?\s*", text) if isinstance(text, str) else None
    if match and int(match[1]) and int(match[2] or 1):
        return Fraction(int(match[1]), int(match[2] or 1))
    return None


def _seconds(value):
    return None if value in (None, "", "N/A") else clocks.exact(value)


def _stream_start(item):
    """A stream's start in container seconds: its start_pts in its time base (exact), else ffprobe's start_time."""
    base = _ratio(item.get("time_base"))
    if base is not None and isinstance(item.get("start_pts"), int):
        return item["start_pts"] * base
    return _seconds(item.get("start_time"))


def _probe(path, cache):
    def build(_):
        raw = json.loads(media._run([media._tool("ffprobe"), "-v", "error", "-print_format", "json", "-show_format", "-show_streams",
                                     str(path)], 60).stdout)
        keep = ("index", "codec_type", "start_pts", "start_time", "time_base", "duration", "avg_frame_rate", "r_frame_rate", "nb_frames",
                "width", "height", "sample_aspect_ratio", "sample_rate", "channels", "side_data_list")
        streams = []
        for item in raw.get("streams", []):
            kept = {key: item[key] for key in keep if key in item}
            if (item.get("tags") or {}).get("rotate") is not None:
                kept["rotate"] = item["tags"]["rotate"]
            streams.append(kept)
        return {"kind": "analysis_probe", "duration": raw.get("format", {}).get("duration"), "streams": streams}
    return media._cached(cache, media._key(path, "analysis_probe", shape=1), build)


def clock(path, cache):
    """The stream clocks of a file: exact container times, the video rate and whether it varies, shape and rotation, and each audio
    stream. Starts and durations are text fractions ("59/25"); unknown values are null with a note."""
    return media.mark_variable(_clock(_probe(path, cache)), path, cache)


def _rate_text(value):
    """N/D always, so an integer rate reads "30/1" as the plan schema requires."""
    fraction = clocks.rate(value)
    return f"{fraction.numerator}/{fraction.denominator}"


def _clock(probe):
    notes, streams = [], probe["streams"]
    starts = {item["index"]: _stream_start(item) for item in streams}
    if any(value is None for value in starts.values()):
        notes.append("a stream has no start time (raw or header-less audio): it is taken as 0")
    starts = {index: Fraction(0) if value is None else value for index, value in starts.items()}
    origin = min(starts.values(), default=Fraction(0))
    duration = _seconds(probe.get("duration"))
    if duration is None:
        ends = [starts[item["index"]] + _seconds(item["duration"]) for item in streams
                if starts[item["index"]] is not None and _seconds(item.get("duration")) is not None]
        duration = max(ends) - origin if ends else None
        notes.append("the container gives no duration: the longest stream is used" if duration is not None else "no duration known")
    video, audio_items = None, []
    for item in streams:
        if item.get("codec_type") == "video" and video is None:
            video = item
        elif item.get("codec_type") == "audio":
            audio_items.append(item)
    picture = None
    if video is not None:
        average, nominal = _ratio(video.get("avg_frame_rate")), _ratio(video.get("r_frame_rate"))
        rate = average or nominal
        if rate is None:
            notes.append("the video has no frame rate")
        variable = bool(average and nominal and abs(average - nominal) / nominal > Fraction(1, 100))
        if variable:
            notes.append("variable frame rate: frames keep their measured times and exact frame addressing is not claimed")
        par = _ratio(video.get("sample_aspect_ratio")) or Fraction(1)
        # ffprobe reports the display matrix as a counter-clockwise angle (-90 is a clockwise quarter turn); the legacy tag is clockwise
        rotations = [-int(item["rotation"]) for item in video.get("side_data_list", []) if isinstance(item, dict) and "rotation" in item]
        rotation = int(rotations[0] if rotations else video.get("rotate", 0)) % 360
        if rotation % 90:
            notes.append(f"rotation {rotation} is not a quarter turn: shapes are given unrotated")
        width, height = int(video.get("width") or 0), int(video.get("height") or 0)
        shown_width = round(width * par)
        turned = rotation in (90, 270)
        frames = video.get("nb_frames")
        start = starts[video["index"]]
        picture = {"stream": 0, "start": clocks.text(start) if start is not None else None,
                   "duration": clocks.text(_seconds(video["duration"])) if _seconds(video.get("duration")) is not None else None,
                   "rate": _rate_text(rate) if rate is not None else None, "variable": variable,
                   "frames": int(frames) if isinstance(frames, str) and frames.isdigit() else (frames if isinstance(frames, int) else None),
                   "width": width, "height": height, "par": f"{par.numerator}/{par.denominator}", "rotation": rotation,
                   "display_width": height if turned else shown_width, "display_height": shown_width if turned else height}
    audio = []
    for rank, item in enumerate(audio_items):
        start, length = starts[item["index"]], _seconds(item.get("duration"))
        audio.append({"stream": rank, "start": clocks.text(start) if start is not None else None,
                      "duration": clocks.text(length) if length is not None else None,
                      "sample_rate": int(item["sample_rate"]) if str(item.get("sample_rate", "")).isdigit() else None,
                      "channels": int(item["channels"]) if str(item.get("channels", "")).isdigit() else None})
    return {"duration": clocks.text(duration) if duration is not None else None, "start": clocks.text(origin), "video": picture,
            "audio": audio, "notes": notes}


def windows(duration, core=CORE, overlap=OVERLAP):
    """Units of a file of `duration` seconds as {core, read} text fractions. The cores tile [0, duration), the last may be short,
    and each read span is its core widened by `overlap` on both sides, inside the file."""
    total, core, overlap = clocks.exact(duration), clocks.exact(core), clocks.exact(overlap)
    if total <= 0 or core <= 0 or overlap < 0:
        raise ValueError("windows need a positive duration and core and an overlap of zero or more")
    units, start = [], Fraction(0)
    while start < total:
        end = min(total, start + core)
        units.append({"core": [clocks.text(start), clocks.text(end)],
                      "read": [clocks.text(max(Fraction(0), start - overlap)), clocks.text(min(total, end + overlap))]})
        start = end
    return units


def _obs(kind, start, end, value, stream, recipe, confidence="high"):
    return {"kind": kind, "start": float(start), "end": float(end), "stream": stream, "value": value, "origin": "measured",
            "confidence": confidence, "recipe": recipe}


def _empty_measures():
    return {"us": array("q"), "motion": array("d"), "luma": array("d"), "luma_low": array("d"), "luma_high": array("d"),
            "saturation": array("d"), "detail": array("d"), "sample_us": array("q"), "sample_rgb": array("q"), "thumb_us": array("q"), "thumbs": []}


def _thumb_phase(sample):
    """The frame of each half second that its thumbnail shows: the last one of its first half, as FFmpeg's fps filter picks it."""
    return (sample + 1) // 2 - 1


def analyse(path, cache, clock, unit, cancelled=None):
    """Measures of one unit ({kind: picture|sound, stream, core, read}) of one file: its observations, the cuts it owns, what it
    could not read and the number of FFmpeg commands (one decode per call). A failed decode becomes an unreadable interval of its
    core. Raises Cancelled before decoding when cancelled() is true."""
    kind = unit.get("kind")
    if kind not in RECIPES:
        raise ToolError(f"analysis kinds are {', '.join(RECIPES)}; {kind!r} is not one")
    if cancelled is not None and cancelled():
        raise Cancelled()
    core = [clocks.exact(value) for value in unit["core"]]
    read = [clocks.exact(value) for value in unit["read"]]
    if not (0 <= read[0] <= core[0] < core[1] <= read[1]):
        raise ToolError("a unit's read span must hold its core inside the file")
    recipe, stream = f"{kind}@{RECIPES[kind]}", unit.get("stream", 0)
    result = {"kind": kind, "recipe": recipe, "stream": stream, "core": [clocks.text(core[0]), clocks.text(core[1])],
              "read": [clocks.text(read[0]), clocks.text(read[1])], "observations": [], "cuts_us": [], "unreadable": [],
              "commands": 0, "decoded_seconds": 0.0, "notes": [], "measures": _empty_measures(), "box": None, "failed": None}
    try:
        if kind == "picture":
            _picture(path, cache, clock, core, read, result, cancelled)
        else:
            _sound(path, clock, stream, core, read, result)
    except ToolError as error:
        # A failed decode keeps none of its partial results: the whole core is unreadable, and the caller must not store the unit.
        result.update(observations=[], cuts_us=[], unreadable=[], measures=_empty_measures(), box=None, failed=str(error)[:300])
        _unreadable(result, core[0], core[1], str(error)[:300])
    return result


def _unreadable(result, start, end, reason):
    if end <= start:
        return
    result["unreadable"].append([float(start), float(end)])
    result["observations"].append(_obs("unreadable", start, end, {"reason": reason}, result["stream"], result["recipe"], confidence=None))


def _stats(path):
    """(rows, crop) of one metadata print file: a [pts, {signal key: value}] row per decoded frame, and the last crop box read."""
    rows, crop = [], {}
    if not path.is_file():
        return rows, crop
    with path.open(encoding="ascii", errors="replace") as lines:
        for line in lines:
            if line.startswith("frame:"):
                match = FRAME_LINE.match(line)
                try:
                    rows.append([clocks.exact(match[1]) if match else None, {}])
                except ValueError:
                    rows.append([None, {}])
            elif line.startswith("lavfi.cropdetect."):
                key, _, value = line.rstrip("\n").partition("=")
                crop[key[17:]] = value
            elif line.startswith("lavfi.signalstats.") and rows:
                key, _, value = line.rstrip("\n").partition("=")
                try:
                    rows[-1][1][key[18:]] = float(value)
                except ValueError:
                    pass
    return rows, crop


def _decode_picture(path, cache, read, rate, cancelled=None):
    """One FFmpeg decode of [read] seconds: scene changes, the signal measures of every frame (on the picture at 320 pixels wide),
    an edge map's detail, the crop box, and every `sample` frames a palette picture and a grey thumbnail (highlights reads them). Samples are chosen by absolute frame index, so
    two decodes of the same frames pick the same pictures. Returns the parsed rows; temporary files are removed. A cancel stops it."""
    start, length = float(read[0]), float(read[1] - read[0])
    cache.mkdir(parents=True, exist_ok=True)
    base = cache / f".analysis-{uuid.uuid4().hex}"
    stats, edges, colours, grey = (base.with_suffix(suffix) for suffix in (".stats.txt", ".edges.txt", ".rgb", ".gray"))
    sample = max(1, round(float(rate) / 2))
    frame = f"mod(floor(({start:.9f}+t)*{rate.numerator}/{rate.denominator}+0.5),{sample})"      # the absolute frame, inside its half second
    width, height = profiles.PALETTE_SIZE
    graph = ("[0:v:0]scale=320:-2:out_range=pc,format=yuv420p,split=5[s][a][b][g][e];"
             f"[s]scdet=threshold={SCDET}[sc];"
             f"[a]signalstats,cropdetect=limit=2:round=2:reset=0,metadata=mode=print:file={stats.name}[c];"
             f"[b]select='not({frame})+eq(n,0)',scale={width}:{height},format=rgb24[d];"
             f"[g]select='eq({frame},{_thumb_phase(sample)})+eq(n,0)',scale={THUMB[0]}:{THUMB[1]},format=gray[h];"
             f"[e]edgedetect=low=0.1:high=0.4,signalstats,metadata=mode=print:file={edges.name}[f]")
    command = [media._tool("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "level+info", "-nostats", "-threads", THREADS,
               "-ss", f"{start:.6f}", "-t", f"{length:.6f}", "-i", str(path), "-filter_complex", graph,
               "-map", "[sc]", "-f", "null", "-", "-map", "[c]", "-f", "null", "-", "-map", "[f]", "-f", "null", "-",
               "-map", "[d]", "-fps_mode", "passthrough", "-f", "rawvideo", colours.name,
               "-map", "[h]", "-fps_mode", "passthrough", "-f", "rawvideo", grey.name]
    try:
        done = _run_cancellable(command, 1800, base.parent, cancelled)
        log = done.stderr.decode("utf-8", "replace")
        rows, crop = _stats(stats)
        edge_rows, _ = _stats(edges)
        cuts = []
        for _, at in media.SCENE.findall(log):
            try:
                cuts.append(clocks.exact(at))
            except ValueError:
                pass
        return {"rows": rows, "edges": edge_rows, "crop": crop, "cuts": cuts, "errors": len(media.ERROR_LINE.findall(log)),
                "palette": colours.read_bytes() if colours.is_file() else b"", "grey": grey.read_bytes() if grey.is_file() else b""}
    finally:
        for leftover in cache.glob(base.name + ".*"):
            leftover.unlink(missing_ok=True)


def _nan(value):
    return float("nan") if value is None else value


def _picture(path, cache, clock, core, read, result, cancelled=None):
    video = clock.get("video")
    if not video or not video.get("rate"):
        raise ToolError("the file has no video stream with a known frame rate")
    rate = clocks.rate(video["rate"])
    decoded = _decode_picture(path, cache, read, rate, cancelled)
    result["commands"] += 1
    result["decoded_seconds"] = float(read[1] - read[0])
    if decoded["errors"]:
        result["notes"].append(f"{decoded['errors']} decoder error line(s) in this window; frames missing from it are unreadable")
    rows = decoded["rows"]
    if not rows or any(pts is None for pts, _ in rows):
        raise ToolError("FFmpeg measured no frame of this interval")
    variable = video["variable"]
    frame_us = _us(Fraction(1) / rate)
    times = []
    for pts, _ in rows:
        absolute = read[0] + pts
        times.append(_us(absolute) if variable else _us(Fraction((absolute * rate + Fraction(1, 2)).__floor__()) / rate))
    first, last = _us(core[0]), _us(core[1])
    owned = [i for i, us in enumerate(times) if first <= us < last]
    if not owned and not (first > times[-1]):   # a core after the last frame the file holds (NTSC duration rounding) has nothing to measure
        raise ToolError("FFmpeg measured no frame inside this window's core")
    measures, edges = _empty_measures(), decoded["edges"]
    keys = {"motion": "YDIF", "luma": "YAVG", "luma_low": "YLOW", "luma_high": "YHIGH", "saturation": "SATAVG"}
    for i in owned:
        values = rows[i][1]
        measures["us"].append(times[i])
        for name, key in keys.items():
            measures[name].append(_nan(values.get(key)))
        measures["detail"].append(_nan(edges[i][1].get("YAVG")) if i < len(edges) else float("nan"))
    cuts = set()
    for at in decoded["cuts"]:
        target = _us(read[0] + at)
        k = bisect_left(times, target)
        near = min((j for j in (k - 1, k) if 0 <= j < len(times)), key=lambda j: abs(times[j] - target), default=None)
        if near is None or abs(times[near] - target) > frame_us // 2 + 1:
            result["notes"].append("a scene change without a frame was ignored")
            continue
        if first <= times[near] < last:
            cuts.add(times[near])
    result["cuts_us"] = sorted(cuts)
    size = profiles.PALETTE_SIZE[0] * profiles.PALETTE_SIZE[1] * 3
    picture, step = decoded["palette"], max(1, round(float(rate) / 2))
    # The graph also passes the first frame to both outputs, so neither is empty (FFmpeg fails an output that gets no packet): that
    # extra frame is a sample only when its index fits, and it is dropped here otherwise.
    def on(i, phase):
        return ((read[0] + rows[i][0]) * rate + Fraction(1, 2)).__floor__() % step == phase
    sampled = [i for i in range(len(rows)) if i == 0 or on(i, 0)]
    if len(sampled) != len(picture) // size:
        result["notes"].append("palette pictures and frames disagree in number; palette samples are partial")
    cells, grey = THUMB[0] * THUMB[1], decoded.get("grey", b"")
    thumbed = [i for i in range(len(rows)) if i == 0 or on(i, _thumb_phase(step))]
    for block, i in enumerate(thumbed[:len(grey) // cells]):
        if on(i, _thumb_phase(step)) and first <= times[i] < last:
            measures["thumb_us"].append(times[i])
            measures["thumbs"].append(grey[block * cells:(block + 1) * cells].hex())
    for block, i in enumerate(sampled[:len(picture) // size]):
        if on(i, 0) and first <= times[i] < last:
            found = profiles._palette(picture[block * size:(block + 1) * size])
            measures["sample_us"].append(times[i])
            measures["sample_rgb"].append(int(found[0]["color"][1:], 16) if found else -1)
    if not variable:
        for prev, cur in zip(times, times[1:]):
            if cur - prev > frame_us * 3 // 2 and first <= prev + frame_us < last:
                missing = round((cur - prev) / frame_us) - 1
                _unreadable(result, Fraction(prev + frame_us, 1_000_000), Fraction(cur, 1_000_000),
                            f"{missing} frame(s) not decoded")
    else:
        result["notes"].append("variable frame rate: missing frames are not detected")
    crop = decoded["crop"]
    if all(key in crop for key in ("x1", "y1", "x2", "y2")):
        result["box"] = [int(float(crop[key])) for key in ("x1", "y1", "x2", "y2")]
    result["measures"] = measures


def _sound(path, clock, stream, core, read, result):
    audio = clock["audio"][stream] if stream < len(clock.get("audio", [])) else None
    if audio is None:
        raise ToolError(f"the file has no audio stream {stream}")
    if audio["start"] is None:
        raise ToolError(f"audio stream {stream} has no known start")
    origin = Fraction(clock["start"])
    begin = Fraction(audio["start"]) - origin
    finish = begin + Fraction(audio["duration"]) if audio["duration"] is not None else read[1]
    t0, end = max(read[0], begin), min(read[1], finish)
    if end <= t0:
        _unreadable(result, core[0], core[1], "no sound in this interval (the stream does not cover it)")
        return
    _unreadable(result, core[0], min(core[1], t0), "no sound before the audio stream starts")
    _unreadable(result, max(core[0], end), core[1], "no sound after the audio stream ends")
    if t0 >= core[1] or end <= core[0]:
        return
    channels = media.band_channels(path, float(t0), float(end), stream)
    result["commands"] += 1
    result["decoded_seconds"] = float(end - t0)
    full, rate_hz = channels["full"], media.TRANSIENT_RATE
    recipe, owned = result["recipe"], lambda at: core[0] <= at < core[1]

    def index(at):
        return min(len(full), max(0, round((at - t0) * rate_hz)))
    for k in range(math.floor(core[0] / BLOCK_SECONDS), math.ceil(core[1] / BLOCK_SECONDS)):
        block = Fraction(k * BLOCK_SECONDS)
        if not owned(block):
            continue
        lo, hi = max(block, t0), min(block + BLOCK_SECONDS, end)
        if hi - lo < Fraction(1, 2):   # a short tail is named as unreadable, so coverage does not count it as measured
            _unreadable(result, lo, hi, "a sound tail shorter than 0.5 s is not measured")
            continue
        seg = full[index(lo):index(hi)]
        if not seg:   # the decode ended before the stream's own duration: this block is not measured
            _unreadable(result, lo, hi, "the decode ended before this block")
            continue
        power = sum(map(operator.mul, seg, seg)) / len(seg) / 32768 ** 2
        peak = max(map(abs, seg)) / 32768
        result["observations"].append(_obs("sound", lo, hi, {"rms_db": round(max(10 * math.log10(max(power, 1e-12)), SILENT_DB), 2),
                                                                  "peak_db": round(max(20 * math.log10(max(peak, 1e-6)), SILENT_DB), 2),
                                                                  "seconds": float(hi - lo)}, stream, recipe))
    # Silence is read in 0.1 s blocks (a block's own level, so a silence starts within 0.1 s of its true edge); the attack
    # changes use 0.5 s blocks, the scale media.transients works on.
    quiet_size = round(rate_hz * SILENCE_SECONDS)
    quiet, step = media._block_levels(full, quiet_size), Fraction(quiet_size, rate_hz)
    run = None
    for j, level in enumerate(quiet + [None]):
        at = t0 + j * step
        silent = level is not None and level < detectors.AUDIBLE and owned(at)
        if silent and run is None:
            run = j
        elif not silent and run is not None:
            result["observations"].append(_obs("silence", t0 + run * step, min(end, t0 + j * step),
                                               {"threshold_db": detectors.AUDIBLE}, stream, recipe))
            run = None
    levels = media._block_levels(full)
    found = media.band_hits(channels, float(t0), media.TRANSIENT_THRESHOLD)   # the same leakage rules as media.transients
    for band in ("low", "mid", "high"):
        hits, strongest = found[band]
        for at, strength in hits:
            if owned(at):
                # strength is relative to this window's strongest attack; level_db is the attack's own dBFS, which ranks it across windows
                level = round(strongest + 20 * math.log10(max(strength, 1e-6) / 100), 1)
                result["observations"].append(_obs("transient", at, at + TRANSIENT_SECONDS, {"band": band, "strength": round(strength / 100, 3),
                                                                                       "window_strongest_db": strongest, "level_db": level},
                                                   stream, recipe))
    for i, before, after in media._level_changes(levels, float(t0)):
        at = t0 + Fraction(i, 2)
        if owned(at):
            result["observations"].append(_obs("level_change", at, at + Fraction(1, 2),
                                               {"change_db": round(after - before, 1), "before_db": before, "after_db": after},
                                               stream, recipe))


def _mean(values):
    kept = [value for value in values if not math.isnan(value)]
    return sum(kept) / len(kept) if kept else None


def _shot(start, end, lo, hi, picture, samples, borders, rate):
    """One shot's observation from the frames [lo, hi) of the whole file: the first frame of a shot is left out of the motion."""
    seconds = _sec(end - start)
    base = {"kind": "shot", "start": _sec(start), "end": _sec(end), "stream": 0, "origin": "measured",
            "recipe": f"picture@{RECIPES['picture']}"}
    if hi <= lo:
        return {**base, "value": {"frames": 0, "motion": None, "reason": "no decoded frame in this shot"}, "confidence": None}
    body = lo + 1 if picture["us"][lo] == start else lo
    motion = list(picture["motion"][body:hi])
    moving = [value for value in motion if not math.isnan(value)]
    mean_motion = _mean(motion)
    luma, low, high = _mean(picture["luma"][lo:hi]), _mean(picture["luma_low"][lo:hi]), _mean(picture["luma_high"][lo:hi])
    contrast = _mean([h - l for h, l in zip(picture["luma_high"][lo:hi], picture["luma_low"][lo:hi])
                      if not (math.isnan(h) or math.isnan(l))])
    colours = Counter(c for c in samples["rgb"][bisect_left(samples["us"], start):bisect_left(samples["us"], end)] if c >= 0)
    sampled = sum(colours.values())
    palette = [{"color": f"#{c:06x}", "share": round(n / sampled, 3)} for c, n in colours.most_common(MAX_PALETTE)] if sampled else None
    flags = []
    if mean_motion is not None and seconds >= detectors.STILL_SECONDS and mean_motion < detectors.STILL:
        flags.append("still")
    if high is not None and high < detectors.DARK_HIGH:
        flags.append("dark")
    if low is not None and low > detectors.BRIGHT_LOW:
        flags.append("bright")
    if high is not None and high >= CLIPPED_HIGH:
        flags.append("clipped_high")
    if low is not None and low <= CLIPPED_LOW:
        flags.append("clipped_low")
    if moving and statistics.median(moving) >= SHAKY:
        flags.append("shaky")
    if borders:
        flags.append("borders")
    value = {"motion": _round(mean_motion), "motion_peak": _round(max(moving) if moving else None), "detail": _round(_mean(picture["detail"][lo:hi])),
             "contrast": _round(contrast), "luma": _round(luma), "luma_low": _round(low), "luma_high": _round(high),
             "saturation": _round(_mean(picture["saturation"][lo:hi])), "palette": palette, "frames": hi - lo,
             "cadence_seconds": round(float(1 / rate), 6), "flags": flags}
    count = hi - lo
    return {**base, "value": value, "confidence": "high" if count >= 8 else "medium" if count >= 2 else "low"}


def _round(value):
    return None if value is None else round(value, 3)


def assemble_shots(clock, units):
    """Shot observations of the whole file from the picture units (see analyse), whose cores must tile [0, duration). Each cut
    is counted once, the shots between cuts carry means over their own frames, and a shot without frames says so. The file's
    crop borders, when any, are a flag on every shot."""
    video = clock.get("video")
    if not video or not video.get("rate") or clock.get("duration") is None:
        raise ToolError("shots need a video stream with a known rate and a known duration")
    rate, end_us = clocks.rate(video["rate"]), _us(clock["duration"])
    picture_units = sorted((unit for unit in units if unit.get("kind") == "picture"), key=lambda unit: _us(unit["core"][0]))
    position = 0
    for unit in picture_units:
        start, stop = _us(unit["core"][0]), _us(unit["core"][1])
        if start != position:
            raise ToolError(f"the picture units leave {_sec(position)} to {_sec(start)} s unanalysed; the cores must tile the file")
        position = stop
    if position != end_us:
        raise ToolError(f"the picture units end at {_sec(position)} s but the file lasts {_sec(end_us)} s")
    picture = {name: array("q" if name == "us" else "d") for name in ("us", "motion", "luma", "luma_low", "luma_high", "saturation", "detail")}
    samples = {"us": array("q"), "rgb": array("q")}
    cuts = set()
    boxes = []
    for unit in picture_units:
        for name in picture:
            picture[name].extend(unit["measures"][name])
        samples["us"].extend(unit["measures"]["sample_us"])
        samples["rgb"].extend(unit["measures"]["sample_rgb"])
        cuts.update(unit["cuts_us"])
        if unit.get("box"):
            boxes.append(unit["box"])
    borders = {}
    if boxes:
        union = [min(box[0] for box in boxes), min(box[1] for box in boxes), max(box[2] for box in boxes), max(box[3] for box in boxes)]
        borders = detectors.borders(union, video.get("display_width"), video.get("display_height"))
    bounds = sorted({0, *cuts, end_us})
    shots = []
    for start, end in zip(bounds, bounds[1:]):
        lo, hi = bisect_left(picture["us"], start), bisect_left(picture["us"], end)
        shots.append(_shot(start, end, lo, hi, picture, samples, borders, rate))
    return shots


def assemble_sound(units):
    """The observations of the units in time order, with silences that continue across a window edge joined into one per stream.
    A missing stream stays an unreadable interval, never a silence."""
    found = sorted((obs for unit in units for obs in unit["observations"]), key=lambda obs: (obs["start"], obs["end"]))
    merged = []
    for obs in found:
        last = merged[-1] if merged else None
        if (obs["kind"] == "silence" and last is not None and last["kind"] == "silence" and last["stream"] == obs["stream"]
                and last["end"] >= obs["start"] - 1e-9):
            merged[-1] = {**last, "end": max(last["end"], obs["end"])}
        else:
            merged.append(obs)
    return merged
