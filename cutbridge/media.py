"""Media inspection with FFmpeg/FFprobe: verified metadata, exact frames, contact sheets, audio levels.

Results are measurements, not interpretation. Images are written to a cache next to
the mailbox; tools return paths and sizes so the agent decides what to look at.
Frames are selected by decoded timestamp (`-ss` input seek or `select`), never by
the `fps` filter: on screen recordings it stamped frames that were not the frame
at that time (measured on a 60 fps capture, about one second off).
"""

import hashlib
import json
import math
import os
import re
import shutil
import stat
import subprocess
from fractions import Fraction
from pathlib import Path

from .schemas import ToolError

CACHE_LIMIT = 512 * 1024 * 1024
MAX_WINDOWS = 1000
FONT = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / "arial.ttf"
SHOWINFO = re.compile(r"Parsed_showinfo_\d+ @ \w+\] n:\s*\d+ pts:\s*-?\d+ pts_time:(-?[\d.]+)")
SHOWINFO_N = re.compile(r"Parsed_showinfo_(\d+) @ \w+\] n:\s*\d+ pts:\s*-?\d+ pts_time:(-?[\d.]+)")
LEVEL = re.compile(r"pts_time:(\S+)\s+lavfi\.astats\.Overall\.RMS_level=(\S+)")
# Only files CutBridge wrote: <24 hex>.json / .jpg / .png. Anything else in the folder is never touched.
CACHE_NAME = re.compile(r"[0-9a-f]{24}\.(?:json|jpg|png)")
CACHE_VERSION = 2  # bump when a stored result changes shape
MAX_LISTED_MEDIA = 2000
MAX_LISTED_ENTRIES = 10000
NAME_SURROGATE = 0x20000000  # reparse tag bit set for symlinks and junctions only


def _tool(name):
    # Windows searches the current directory first unless this is set; a planted ffprobe.exe would run.
    os.environ["NoDefaultCurrentDirectoryInExePath"] = "1"
    path = shutil.which(name)
    if path is None:
        raise ToolError(f"{name} was not found on PATH. Nothing was installed.")
    if not os.path.isabs(path):
        raise ToolError(f"{name} resolved to a relative location ({path}) and was not run. Put an absolute FFmpeg directory on PATH.")
    return path


def _run(cmd, timeout):
    try:
        done = subprocess.run(cmd, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired as error:
        raise ToolError(f"{Path(cmd[0]).stem} exceeded {timeout}s; nothing was changed") from error
    if done.returncode:
        raise ToolError(f"{Path(cmd[0]).stem} failed: {done.stderr.decode('utf-8', 'replace')[-400:].strip()}")
    return done


def _key(path, op, **params):
    stat = Path(path).stat()
    blob = json.dumps([CACHE_VERSION, str(path), stat.st_size, stat.st_mtime_ns, op, params], sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()[:24]


def _touch(*paths):
    for path in paths:
        try:
            os.utime(path)
        except (OSError, TypeError):
            pass


def _prune(cache):
    """Delete the oldest cache files CutBridge created until the folder fits CACHE_LIMIT; never anything else."""
    entries, total = [], 0
    try:
        with os.scandir(cache) as scan:
            for entry in scan:
                try:
                    if CACHE_NAME.fullmatch(entry.name) and entry.is_file(follow_symlinks=False):
                        metadata = entry.stat()
                        entries.append((metadata.st_mtime, metadata.st_size, entry.path))
                        total += metadata.st_size
                except OSError:
                    continue  # vanished or unreadable: another process is pruning too
    except OSError:
        return
    if total <= CACHE_LIMIT:
        return
    for _, size, path in sorted(entries):
        if total <= CACHE_LIMIT:
            break
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        except OSError:
            continue
        total -= size


def _cached(cache, key, build):
    """Return a stored result while its files exist; otherwise build, store and prune."""
    cache.mkdir(parents=True, exist_ok=True)
    store = cache / f"{key}.json"
    if store.is_file():
        try:
            result = json.loads(store.read_text("utf-8"))
            image = Path(result["path"]) if result["kind"] == "image" else None
            if image is None or image.is_file():  # pruning may remove an image first
                _touch(store, image)  # a hit counts as use, so pruning is least-recently-used
                return {**result, "cached": True}
        except (OSError, ValueError, KeyError, TypeError):
            pass  # an unreadable entry is rebuilt, never fatal
    result = build(cache / key)
    temporary = cache / f".{key}.tmp"
    temporary.write_text(json.dumps(result), "utf-8")
    os.replace(temporary, store)
    _prune(cache)
    return {**result, "cached": False}


def _rate(text):
    try:
        return float(Fraction(text))
    except (ZeroDivisionError, ValueError, TypeError):
        return None


def info(path, cache):
    def build(_):
        ffprobe = _tool("ffprobe")
        raw = json.loads(_run([ffprobe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)], 60).stdout)
        version = _run([ffprobe, "-version"], 15).stdout.decode().splitlines()[0]
        streams = []
        for item in raw.get("streams", []):
            stream = {"index": item["index"], "type": item.get("codec_type"), "codec": item.get("codec_name"),
                      "start_time": float(item["start_time"]) if "start_time" in item else None,
                      "duration": float(item["duration"]) if "duration" in item else None}
            if stream["type"] == "video":
                average, nominal = _rate(item.get("avg_frame_rate")), _rate(item.get("r_frame_rate"))
                stream.update(width=item.get("width"), height=item.get("height"), pix_fmt=item.get("pix_fmt"),
                              fps=average or nominal, nominal_fps=nominal,
                              frames=int(item["nb_frames"]) if item.get("nb_frames", "").isdigit() else None,
                              variable_rate=bool(average and nominal and abs(average - nominal) / nominal > 0.01))
            elif stream["type"] == "audio":
                stream.update(channels=item.get("channels"), sample_rate=int(item["sample_rate"]) if "sample_rate" in item else None,
                              layout=item.get("channel_layout"))
            streams.append(stream)
        form = raw.get("format", {})
        return {"kind": "info", "source": version, "path": str(path), "container": form.get("format_name"),
                "duration": float(form["duration"]) if "duration" in form else None,
                "bytes": int(form["size"]) if "size" in form else None,
                "bit_rate": int(form["bit_rate"]) if "bit_rate" in form else None, "streams": streams}
    return _cached(cache, _key(path, "info"), build)


def _need_video(meta):
    video = next((stream for stream in meta["streams"] if stream["type"] == "video"), None)
    if video is None or meta["duration"] is None:
        raise ToolError("The file has no video stream or no known duration")
    return video


def _size(path):
    out = _run([_tool("ffprobe"), "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "csv=p=0", str(path)], 30)
    width, height = out.stdout.decode().strip().split(",")
    return int(width), int(height)


def _times(done, start):
    return [round(start + float(value), 3) for value in SHOWINFO.findall(done.stderr.decode("utf-8", "replace"))]


def frame(path, cache, time, width=960, format="jpg"):
    meta = info(path, cache)
    _need_video(meta)
    if time >= meta["duration"]:
        raise ToolError(f"time must be before the end of the media ({meta['duration']:.3f}s)")

    def build(base):
        out = base.with_suffix("." + format)
        codec = ["-q:v", "3"] if format == "jpg" else []
        done = _run([_tool("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "info", "-y", "-ss", f"{time:.6f}", "-i", str(path),
                     "-frames:v", "1", "-vf", f"scale={width}:-2,showinfo", *codec, str(out)], 120)
        seen = _times(done, time)
        if not seen or not out.is_file():
            raise ToolError("No frame was decoded at that time")
        w, h = _size(out)
        return {"kind": "image", "path": str(out), "width": w, "height": h, "bytes": out.stat().st_size,
                "requested_time": time, "observed_time": seen[0]}
    return _cached(cache, _key(path, "frame", time=time, width=width, format=format), build)


def contact_sheet(path, cache, start=0.0, end=None, count=16, columns=4, tile_width=320, labels=True):
    meta = info(path, cache)
    _need_video(meta)
    end = meta["duration"] if end is None else min(end, meta["duration"])
    if end <= start:
        raise ToolError("end must be greater than start and inside the media")
    columns = min(columns, count)
    rows = math.ceil(count / columns)
    use_labels = labels and FONT.is_file()

    def build(base):
        out = base.with_suffix(".jpg")
        step = (end - start) / count
        # One seek per tile: cost does not grow with the length of the range, and spacing stays even
        # across gaps. Targets are absolute (start + k * step), so rounding never accumulates.
        targets = [start + k * step for k in range(count)]
        command = [_tool("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "info", "-y"]
        branches = []
        for k, target in enumerate(targets):
            command += ["-ss", f"{target:.6f}", "-i", str(path)]
            chain = f"[{k}:v:0]trim=end_frame=1,scale={tile_width}:-2,showinfo"
            if use_labels:
                font = str(FONT).replace("\\", "/").replace(":", "\\:")
                chain += f",drawtext=fontfile='{font}':text='%{{pts\\:hms\\:{target:.3f}}}':x=4:y=4:fontsize=18:fontcolor=yellow:box=1:boxcolor=black@0.6"
            branches.append(chain + f",setpts=PTS-STARTPTS[t{k}]")
        if count == 1:
            graph, label = branches[0], "[t0]"
        else:
            layout = "|".join(f"{'+'.join(['w0'] * (k % columns)) or '0'}_{'+'.join(['h0'] * (k // columns)) or '0'}" for k in range(count))
            graph = ";".join(branches) + ";" + "".join(f"[t{k}]" for k in range(count)) + f"xstack=inputs={count}:layout={layout}:fill=0x808080[sheet]"
            label = "[sheet]"
        done = _run([*command, "-filter_complex", graph, "-map", label, "-frames:v", "1", "-q:v", "4", str(out)], 300)
        found = sorted((int(index), float(value)) for index, value in SHOWINFO_N.findall(done.stderr.decode("utf-8", "replace")))
        seen = [round(target + value, 3) for target, (_, value) in zip(targets, found)]
        if not seen or not out.is_file():
            raise ToolError("No frames were selected in that range")
        w, h = _size(out)
        result = {"kind": "image", "path": str(out), "width": w, "height": h, "bytes": out.stat().st_size, "columns": columns,
                  "rows": rows, "tiles": len(seen), "times": seen, "labels_burned": use_labels,
                  "order": "left to right, top to bottom", "fill": "unused cells are mid grey, not black"}
        repeated = sum(1 for a, b in zip(seen, seen[1:]) if b - a < 0.001)
        if repeated:
            result["repeated_tiles"] = repeated
            result["warning"] = "Some tiles show the same frame: the media has no frames at those positions (a gap). Their times repeat."
        if len(seen) < count:
            result["warning"] = f"Only {len(seen)} of {count} positions produced a frame; the rest are grey."
        return result
    return _cached(cache, _key(path, "sheet", start=start, end=end, count=count, columns=columns, tile_width=tile_width, labels=use_labels), build)


def audio_levels(path, cache, start=0.0, end=None, window=None, audio_stream=0):
    meta = info(path, cache)
    streams = sum(1 for stream in meta["streams"] if stream["type"] == "audio")
    if not streams or meta["duration"] is None:
        raise ToolError("The file has no audio stream or no known duration")
    if audio_stream >= streams:
        raise ToolError(f"audio_stream {audio_stream} does not exist: the file has {streams} audio stream(s), numbered 0 to {streams - 1}")
    end = meta["duration"] if end is None else min(end, meta["duration"])
    if end <= start:
        raise ToolError("end must be greater than start and inside the media")
    if window is None:
        # Smallest window (0.1 s steps, at least 1 s, at most 60 s) that keeps the range within MAX_WINDOWS.
        window = min(60.0, max(1.0, math.ceil((end - start) / MAX_WINDOWS * 10) / 10))
    if (end - start) / window > MAX_WINDOWS:
        raise ToolError(f"More than {MAX_WINDOWS} windows requested; narrow the range or enlarge the window")

    def build(_):
        samples = round(48000 * window)
        chain = f"aresample=48000,asetnsamples=n={samples}:p=0,astats=metadata=1:reset=1,ametadata=print:key=lavfi.astats.Overall.RMS_level:file=-"
        done = _run([_tool("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error", "-ss", f"{start:.6f}", "-t", f"{end - start:.6f}",
                     "-i", str(path), "-map", f"0:a:{audio_stream}", "-af", chain, "-f", "null", "-"], 300)
        levels = [{"time": round(start + float(t), 3), "rms_db": None if "inf" in value else round(float(value), 1)}
                  for t, value in LEVEL.findall(done.stdout.decode("utf-8", "replace"))]
        loud = sorted((item for item in levels if item["rms_db"] is not None), key=lambda item: -item["rms_db"])[:8]
        warnings = [f"The file has {streams} audio streams; only stream {audio_stream} was measured. Pass audio_stream to measure another."] if streams > 1 else []
        return {"kind": "levels", "path": str(path), "window": window, "windows": len(levels), "levels": levels,
                "loudest": loud, "audio_stream": audio_stream, "audio_stream_count": streams, "warnings": warnings,
                "unit": "dBFS RMS per window; null means digital silence"}
    return _cached(cache, _key(path, "levels", start=start, end=end, window=window, audio_stream=audio_stream), build)


# [Parsed_blackdetect_N @ ..] [info] black_start:.. : N is the detector's place in the chain.
BLACK = re.compile(r"Parsed_blackdetect_(\d+) @ \w+\][^\n]*?black_start:\s*(\S+)\s+black_end:\s*(\S+)\s+black_duration:\s*(\S+)")
LOUDNESS = re.compile(r"Summary:.*?\bI:\s+(-?[\d.]+|-inf) LUFS.*?\bPeak:\s+(-?[\d.]+|-inf) dBFS", re.S)
ERROR_LINE = re.compile(r"\[(?:error|fatal)\]")
MAX_BLACK_LISTED = 200


def _expect_problems(expect, result):
    problems = []
    fps = result["fps"] or 0
    seconds = result["decoded_seconds"] if result["decoded_seconds"] is not None else result["container_duration"]
    if "width" in expect and result["width"] != expect["width"]:
        problems.append(f"width is {result['width']}, expected {expect['width']}")
    if "height" in expect and result["height"] != expect["height"]:
        problems.append(f"height is {result['height']}, expected {expect['height']}")
    if "fps" in expect and (not fps or abs(fps - expect["fps"]) > 0.01):
        problems.append(f"frame rate is {fps}, expected {expect['fps']}")
    if "duration" in expect and (seconds is None or abs(seconds - expect["duration"]) > max(0.1, 2 / fps if fps else 0)):
        problems.append(f"duration is {seconds}, expected {expect['duration']}")
    if "max_black_seconds" in expect and (result["black_seconds"] or 0) > expect["max_black_seconds"]:
        problems.append(f"black for {result['black_seconds']} s, more than the allowed {expect['max_black_seconds']} s")
    return problems


def render_check(path, cache, black_min_duration=None, expect=None):
    """One decoding pass over a render: black intervals, decode errors, and with audio EBU R128 loudness and true peak."""
    meta = info(path, cache)
    video = next((stream for stream in meta["streams"] if stream["type"] == "video"), None)
    audio = [stream for stream in meta["streams"] if stream["type"] == "audio"]
    if video is None and not audio:
        raise ToolError("The file has no video or audio stream")
    fps = (video or {}).get("fps")
    # Half a frame: every frame lasts at least that long, so a one-frame flash is seen. Zero would report every dark scene.
    minimum = black_min_duration if black_min_duration is not None else (round(0.5 / fps, 6) if fps else 0.01)

    def build(_):
        command = [_tool("ffmpeg"), "-nostdin", "-hide_banner", "-nostats", "-progress", "pipe:1", "-loglevel", "level+info", "-i", str(path)]
        if video is not None:
            # The second detector accepts frames that are 80 % black, so a dark frame under a small overlay still shows.
            command += ["-map", "0:v:0", "-vf", f"blackdetect=d={minimum}:pix_th=0.10,blackdetect=d={minimum}:pic_th=0.80:pix_th=0.10"]
        if audio:
            command += ["-map", "0:a:0", "-af", "ebur128=peak=true:framelog=verbose"]
        done = _run([*command, "-f", "null", "-"], 1800)
        log = done.stderr.decode("utf-8", "replace")
        progress = done.stdout.decode("utf-8", "replace")
        found = {"0": [], "1": []}
        for index, a, b, c in BLACK.findall(log):
            found.get(index, []).append({"start": float(a), "end": float(b), "duration": float(c)})
        black, mostly = found["0"], found["1"]
        loud = LOUDNESS.search(log) if audio else None
        number = lambda text: None if text == "-inf" else float(text)
        seconds, frames = re.findall(r"out_time_us=(\d+)", progress), re.findall(r"\bframe=(\d+)", progress)
        decoded = round(int(seconds[-1]) / 1e6, 3) if seconds else None
        decode_errors = len(ERROR_LINE.findall(log))
        reference = next((stream["duration"] for stream in ([video] if video else []) + audio[:1] if stream.get("duration")), None) or meta["duration"]
        tolerance = max(0.25, 4 / fps if fps else 0)
        problems, warnings = [], []
        if decode_errors:
            problems.append(f"FFmpeg reported {decode_errors} decoding error line(s); the file may be corrupt or truncated")
        if reference and decoded is not None and abs(decoded - reference) > tolerance:
            problems.append(f"Only {decoded} s were decoded but the file declares {reference} s")
        if video is not None and fps and minimum > 1 / fps:
            warnings.append(f"black_min_duration {minimum} s is longer than one frame ({round(1 / fps, 4)} s): shorter black flashes are not reported")
        if len(black) > MAX_BLACK_LISTED or len(mostly) > MAX_BLACK_LISTED:
            warnings.append(f"Only the first {MAX_BLACK_LISTED} intervals are listed; the totals count all of them")
        if len(audio) > 1:
            warnings.append(f"The file has {len(audio)} audio streams; only the first was measured. Use cutbridge_audio_levels with audio_stream for the others.")
        if any(not any(item["start"] < other["end"] and other["start"] < item["end"] for other in black) for item in mostly):
            warnings.append("mostly_black_intervals (at least 80 % of pixels black) can be a dark scene or a missing layer: look at those frames")
        result = {"kind": "check", "path": str(path), "container_duration": meta["duration"], "decoded_seconds": decoded,
                  "decoded_frames": int(frames[-1]) if frames else None, "decode_errors": decode_errors,
                  "width": (video or {}).get("width"), "height": (video or {}).get("height"), "fps": fps,
                  "has_video": video is not None, "has_audio": bool(audio), "audio_stream_count": len(audio),
                  "black_intervals": black[:MAX_BLACK_LISTED], "black_intervals_total": len(black),
                  "black_intervals_truncated": len(black) > MAX_BLACK_LISTED,
                  "black_seconds": round(sum(item["duration"] for item in black), 3) if video is not None else None,
                  "mostly_black_intervals": mostly[:MAX_BLACK_LISTED], "mostly_black_intervals_total": len(mostly),
                  "integrated_lufs": number(loud.group(1)) if loud else None, "true_peak_dbfs": number(loud.group(2)) if loud else None,
                  "thresholds": {"black_min_duration": minimum, "pixel_black": 0.10, "picture_black": 0.98, "mostly_black_picture": 0.80}}
        if expect:
            problems += _expect_problems(expect, result)
        return {**result, "problems": problems, "warnings": warnings, "ok": not problems}
    return _cached(cache, _key(path, "check", black_min_duration=minimum, expect=expect), build)


def is_link(metadata):
    """Symlinks and junctions only. Cloud placeholders (OneDrive) and App Execution Aliases are reparse points too, but plain files."""
    if stat.S_ISLNK(metadata.st_mode):
        return True
    if not getattr(metadata, "st_file_attributes", 0) & 0x400:
        return False
    tag = getattr(metadata, "st_reparse_tag", 0)
    return not tag or bool(tag & NAME_SURROGATE)  # an unknown tag is treated as a link, the safe side


def list_media(directory, recursive=False):
    """Media files under a directory without following links. Reports every cap and every skip reason."""
    from .schemas import absolute_path
    try:
        from .schemas import MEDIA_EXTENSIONS
    except ImportError:
        from .bridge import MEDIA_EXTENSIONS
    root = absolute_path(directory, directory=True)
    if is_link(os.lstat(root)):
        raise ToolError("Media directory cannot be a symbolic link or junction")
    media, pending, scanned, reasons = [], [root], 0, {}
    truncated = None

    def skip(reason):
        reasons[reason] = reasons.get(reason, 0) + 1

    while pending and truncated is None:
        current = pending.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    scanned += 1
                    if scanned > MAX_LISTED_ENTRIES:
                        truncated = "entries"
                        break
                    try:
                        metadata = entry.stat(follow_symlinks=False)
                        if is_link(metadata):
                            skip("link")
                        elif entry.is_dir(follow_symlinks=False):
                            if recursive:
                                pending.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False) and Path(entry.name).suffix.lower() in MEDIA_EXTENSIONS:
                            if len(media) >= MAX_LISTED_MEDIA:
                                truncated = "media"  # a further media file exists beyond the cap
                                break
                            media.append({"path": entry.path, "bytes": metadata.st_size})
                    except OSError:
                        skip("unreadable_entry")
        except OSError:
            skip("unreadable_directory")
    media.sort(key=lambda value: value["path"].casefold())
    return {"directory": str(root), "media": media, "truncated": truncated is not None, "truncated_reason": truncated,
            "scanned_entries": min(scanned, MAX_LISTED_ENTRIES), "skipped_entries": sum(reasons.values()), "skipped_reasons": reasons,
            "limits": {"max_media": MAX_LISTED_MEDIA, "max_entries_scanned": MAX_LISTED_ENTRIES}}


def call(cache, name, arguments):
    path = Path(arguments["path"])
    options = {key: value for key, value in arguments.items() if key != "path"}
    if name == "cutbridge_media_info":
        return info(path, cache)
    if name == "cutbridge_extract_frame":
        return frame(path, cache, **options)
    if name == "cutbridge_contact_sheet":
        return contact_sheet(path, cache, **options)
    if name == "cutbridge_check_render":
        return render_check(path, cache, **options)
    return audio_levels(path, cache, **options)
