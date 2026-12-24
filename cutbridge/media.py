"""Media inspection with FFmpeg/FFprobe: verified metadata, exact frames, contact sheets, audio levels.

Results are measurements, not interpretation. Images are written to a cache
(Bridge.media_cache says where); tools return paths and sizes so the agent decides
what to look at.
Frames are selected by decoded timestamp (`-ss` input seek or `select`), never by
the `fps` filter: on screen recordings it stamped frames that were not the frame
at that time (measured on a 60 fps capture, about one second off).
"""

import hashlib
import json
import math
import operator
import os
import re
import shutil
import stat
import subprocess
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path

from .bridge import publish_new, write_json
from .schemas import ToolError, output_path, within_output_root

CACHE_LIMIT = 512 * 1024 * 1024
CACHE_DAYS = 30  # an unused cache file is deleted after this many days; CUTBRIDGE_CACHE_DAYS changes it
MAX_WINDOWS = 1000
FONT = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / "arial.ttf"
SHOWINFO = re.compile(r"Parsed_showinfo_\d+ @ \w+\] n:\s*\d+ pts:\s*-?\d+ pts_time:(-?[\d.]+)")
SHOWINFO_N = re.compile(r"Parsed_showinfo_(\d+) @ \w+\] n:\s*\d+ pts:\s*-?\d+ pts_time:(-?[\d.]+)")
LEVEL = re.compile(r"pts_time:(\S+)\s+lavfi\.astats\.Overall\.RMS_level=(\S+)")
# Only files CutBridge wrote: <24 hex>.json / .jpg / .png / .mp4 (fx_preview clips), and the VEGAS snapshots and previews the
# server named (bridge.py: snapshot-<12 hex>-NN.png, preview-<12 hex>-NN.png). Anything else in the folder is never touched.
CACHE_NAME = re.compile(r"[0-9a-f]{24}\.(?:json|jpg|png|mp4)|(?:snapshot|preview)-[0-9a-f]{12}-\d{2}\.png")
# A builder's staging files (_cached), its shader, labels and measurements included, and write_json's; one older than an hour
# was left by a crash.
STAGING_NAME = re.compile(r"\.[0-9a-f]{24}-[0-9a-f]{32}\..+|\.cutbridge-[^.]+\.tmp")
STALE_STAGING = 3600
FILE_KINDS = ("image", "video")   # cached results published as a file beside their metadata
CACHE_VERSION = 4  # bump when a stored result changes shape (3: images published complete, never written in place; 4: unexpected_black capped, with its total)
FRAME_COUNT_SECONDS = 1800  # a decoded frame count is one decoding pass, like a scene detection
MAX_LISTED_MEDIA = 2000
MAX_LISTED_ENTRIES = 10000
MAX_NAMED_UNREADABLE = 20   # inaccessible entries named in a listing; the count is always exact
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


def _run(cmd, timeout, cwd=None):
    try:
        done = subprocess.run(cmd, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL, cwd=cwd)
    except subprocess.TimeoutExpired as error:
        raise ToolError(f"{Path(cmd[0]).stem} exceeded {timeout}s; nothing was changed") from error
    if done.returncode:
        raise ToolError(f"{Path(cmd[0]).stem} failed: {done.stderr.decode('utf-8', 'replace')[-400:].strip()}")
    return done


_CONTENT = ContextVar("media_content", default={})


def file_sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


@contextmanager
def content_keys(digests):
    """Share one fingerprint per input across the nested probes and measurements of a check."""
    token = _CONTENT.set(digests)
    try:
        yield
    finally:
        _CONTENT.reset(token)


def _key(path, op, **params):
    stat = Path(path).stat()
    if digest := _CONTENT.get().get(Path(path)):
        params["content_sha256"] = digest
    blob = json.dumps([CACHE_VERSION, str(path), stat.st_size, stat.st_mtime_ns, op, params], sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()[:24]


def _touch(*paths):
    for path in paths:
        try:
            os.utime(path)
        except (OSError, TypeError):
            pass


def cache_days():
    """Days an unused cache file is kept; 0 means no age limit. A value that is not a whole number up to 3650 counts as the default."""
    text = os.environ.get("CUTBRIDGE_CACHE_DAYS", "").strip()
    return int(text) if re.fullmatch(r"[0-9]{1,4}", text) and int(text) <= 3650 else CACHE_DAYS


def _prune(cache):
    """Delete the cache files CutBridge created that were not used for cache_days(), then the oldest until the folder fits
    CACHE_LIMIT, and staging files a crashed builder left more than an hour ago; never anything else."""
    entries, total, days = [], 0, cache_days()
    oldest = time.time() - days * 86400 if days else -math.inf
    try:
        with os.scandir(cache) as scan:
            for entry in scan:
                try:
                    if (STAGING_NAME.fullmatch(entry.name) and entry.is_file(follow_symlinks=False)
                            and time.time() - entry.stat().st_mtime > STALE_STAGING):
                        os.unlink(entry.path)
                        continue
                    if CACHE_NAME.fullmatch(entry.name) and entry.is_file(follow_symlinks=False):
                        metadata = entry.stat()
                        if metadata.st_mtime < oldest:   # a hit renews the date (_touch)
                            os.unlink(entry.path)
                            continue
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


def _receipt(evidence, result, image):
    """What an extracted picture or clip shows, and of which file, for cutbridge_index evidence. The source is named by its size and time:
    reading a long recording again for each picture would take minutes; the index checks its bytes when the evidence is recorded."""
    source, kind, start, end = evidence
    if kind == "frame":
        start = result["observed_time"]
        end += start
    stat = Path(source).stat()
    return {"kind": kind, "start": start, "end": result.get("next_start") or end, "source": str(source), "source_bytes": stat.st_size,
            "source_modified_ns": str(stat.st_mtime_ns), "sha256": file_sha256(image)}


def _cached(cache, key, build, *, evidence=None):
    """Return a stored result while its files exist; otherwise build, store and prune.

    Several processes may build the same entry at once (CB-06). Each builds under its own staging name, and only
    complete files get a cache name: the image by a link that never replaces a peer's (equivalent) image, then the
    metadata by an atomic replace. A reader sees no entry or a complete one, never a partial image.
    """
    cache.mkdir(parents=True, exist_ok=True)
    store = cache / f"{key}.json"
    # CUTBRIDGE_CACHE_DIR is the user's explicit choice, inside the output root or not.
    if not os.environ.get("CUTBRIDGE_CACHE_DIR") and not within_output_root(store):
        raise ToolError(f"The media cache {cache} resolves outside CUTBRIDGE_OUTPUT_ROOT (a link?); it was not used.")
    if store.is_file():
        try:
            result = json.loads(store.read_text("utf-8"))
            # The image name derives from the key, so a hit always stays inside this cache.
            image = store.with_suffix(Path(result["path"]).suffix) if result["kind"] in FILE_KINDS else None
            receipt = result.pop("_evidence", None)
            if image is None or image.is_file():  # pruning may remove an image first
                if evidence and not (receipt and "source" in receipt):   # an entry of an earlier version: its key names the same file state
                    write_json(store, {**result, "_evidence": _receipt(evidence, result, image)})
                _touch(store, image)  # a hit counts as use, so pruning is least-recently-used
                return {**result, **({"path": str(image)} if image else {}), "cached": True}
        except (OSError, ValueError, KeyError, TypeError):
            pass  # an unreadable entry is rebuilt, never fatal
    staging = cache / f".{key}-{uuid.uuid4().hex}"  # builders add the image suffix
    try:
        before = Path(evidence[0]).stat() if evidence else None
        result = build(staging)
        if result["kind"] in FILE_KINDS:
            image = store.with_suffix(Path(result["path"]).suffix)
            try:
                publish_new(Path(result["path"]), image)
            except FileExistsError:
                pass  # a concurrent builder published the same entry first; its image is complete too
            result = {**result, "path": str(image), "bytes": image.stat().st_size}
        told = {}
        if evidence:
            after = Path(evidence[0]).stat()
            if (before.st_size, before.st_mtime_ns) == (after.st_size, after.st_mtime_ns):   # a file still being recorded gives a picture, not evidence
                told["_evidence"] = _receipt(evidence, result, result["path"])
        write_json(store, {**result, **told})
    finally:
        for leftover in cache.glob(staging.name + ".*"):
            try:
                leftover.unlink()
            except OSError:
                pass  # an unnamed staging file is never served
    _prune(cache)
    return {**result, "cached": False}


def _rate(text):
    try:
        return float(Fraction(text))
    except (ZeroDivisionError, ValueError, TypeError):
        return None


def _aspect(text):
    """ffprobe's "2:1" as given, or None when it is absent or unknown ("0:1", "N/A")."""
    return text if isinstance(text, str) and re.fullmatch(r"[1-9]\d*:[1-9]\d*", text) else None


# Fit a picture inside W x H by its display shape (dar counts the pixels' own shape), then make its pixels square: images
# carry no pixel shape that viewers honour, and force_original_aspect_ratio ignores it (a 2:1-pixel source filled the cell).
def _fit(width, height):
    return f"scale='min({width},{height}*dar)':'min({height},{width}/dar)',setsar=1"


def _width(width):
    """W wide at the display shape, even height, square pixels. scale=W:-2 kept the stored shape; round() as -2 does, so a
    square-pixel source gets the same size as before."""
    return f"scale={width}:'round({width}/dar/2)*2',setsar=1"


STREAM_TAGS = ("title", "name", "handler_name", "language")


def _stream_tags(raw):
    tags = {}
    if isinstance(raw, dict):
        for key, value in raw.items():
            lowered = str(key).lower()
            if lowered in STREAM_TAGS and isinstance(value, str) and value and lowered not in tags:
                tags[lowered] = value[:256]
    return tags


def info(path, cache):
    def build(_):
        ffprobe = _tool("ffprobe")
        # A container may name other files or URLs: only local files are read.
        raw = json.loads(_run([ffprobe, "-v", "error", "-protocol_whitelist", "file", "-print_format", "json", "-show_format", "-show_streams", str(path)], 60).stdout)
        version = _run([ffprobe, "-version"], 15).stdout.decode().splitlines()[0]
        streams = []
        for item in raw.get("streams", []):
            raw_disp = item.get("disposition")
            disposition = [str(key) for key, value in raw_disp.items() if value] if isinstance(raw_disp, dict) else []
            stream = {"index": item["index"], "type": item.get("codec_type"), "codec": item.get("codec_name"),
                      "start_time": float(item["start_time"]) if "start_time" in item else None,
                      "duration": float(item["duration"]) if "duration" in item else None,
                      "tags": _stream_tags(item.get("tags")), "disposition": disposition}
            if stream["type"] == "video":
                average, nominal = _rate(item.get("avg_frame_rate")), _rate(item.get("r_frame_rate"))
                turn = next((d["rotation"] for d in item.get("side_data_list", []) if "rotation" in d), (item.get("tags") or {}).get("rotate", 0))
                stream.update(width=item.get("width"), height=item.get("height"), rotation=int(float(turn)) % 360, pix_fmt=item.get("pix_fmt"),
                              fps=average or nominal, nominal_fps=nominal,
                              frames=int(item["nb_frames"]) if item.get("nb_frames", "").isdigit() else None,
                              sar=_aspect(item.get("sample_aspect_ratio")), dar=_aspect(item.get("display_aspect_ratio")),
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
    return _cached(cache, _key(path, "info", shape=4), build)   # shape=4: stream tags, disposition and rotation


def video_frames(path, cache, video):
    """(frames of the first video stream, "container" or "decoded"): the container's own count, else the frames ffprobe decodes.
    Never estimated from a duration, which can be the sound's (measured: a 2 s picture in a 6 s Matroska file), nor counted as
    packets, which are not all pictures (measured: VP8 alt-ref, 126 packets for 120 frames). Decoding costs about one scene
    detection pass (5.8 s for a minute of 1080p60 with -threads 0, 67 s without), once per file version: cached."""
    if video.get("frames"):
        return video["frames"], "container"

    def build(_):
        done = _run([_tool("ffprobe"), "-v", "error", "-threads", "0", "-count_frames", "-select_streams", "v:0", "-show_entries",
                     "stream=nb_read_frames", "-of", "csv=p=0", str(path)], FRAME_COUNT_SECONDS)
        text = done.stdout.decode().strip().rstrip(",")
        return {"kind": "video_frames", "frames": int(text) if text.isdigit() else 0}
    # count="decoded": a packet count cached by an earlier version is never read again.
    counted = _cached(cache, _key(path, "video_frames", count="decoded"), build)["frames"]
    if not counted:
        raise ToolError(f"The number of video frames of {Path(path).name} could not be read (the container holds none and ffprobe decoded none).")
    return counted, "decoded"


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
    video = _need_video(meta)
    if time >= meta["duration"]:
        raise ToolError(f"time must be before the end of the media ({meta['duration']:.3f}s)")

    def build(base):
        out = base.with_suffix("." + format)
        codec = ["-q:v", "3"] if format == "jpg" else []
        done = _run([_tool("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "info", "-y", "-ss", f"{time:.6f}", "-i", str(path),
                     "-frames:v", "1", "-vf", f"{_width(width)},showinfo", *codec, str(out)], 120)
        seen = _times(done, time)
        if not seen or not out.is_file():
            raise ToolError("No frame was decoded at that time")
        w, h = _size(out)
        return {"kind": "image", "path": str(out), "width": w, "height": h, "bytes": out.stat().st_size,
                "requested_time": time, "observed_time": seen[0]}
    return _cached(cache, _key(path, "frame", time=time, width=width, format=format, fit=2), build,
                   evidence=(path, "frame", None, 1 / video["fps"]) if video.get("fps") else None)


def _filter_path(path):
    # Inside a quoted filter option: forward slashes, and the drive colon escaped.
    return str(path).replace("\\", "/").replace(":", "\\:")


def _drawtext(text_option):
    """A label in the tile's top-left corner; text_option is text='...' or textfile='...':expansion=none."""
    return f",drawtext=fontfile='{_filter_path(FONT)}':{text_option}:x=4:y=4:fontsize=18:fontcolor=yellow:box=1:boxcolor=black@0.6"


def _xstack(branches, columns):
    """Filter graph laying single-frame tiles [t0], [t1]... of one size in rows of `columns`, mid grey where none is left."""
    count = len(branches)
    if count == 1:
        return branches[0], "[t0]"
    layout = "|".join(f"{'+'.join(['w0'] * (k % columns)) or '0'}_{'+'.join(['h0'] * (k // columns)) or '0'}" for k in range(count))
    return ";".join(branches) + ";" + "".join(f"[t{k}]" for k in range(count)) + f"xstack=inputs={count}:layout={layout}:fill=0x808080[sheet]", "[sheet]"


def _media_time(path, cache, time):
    """Checks that time is inside the media (a still image has one frame, at 0)."""
    meta = info(path, cache)
    video = next((stream for stream in meta["streams"] if stream["type"] == "video"), None)
    if meta["duration"] is None and video is not None and video.get("codec") in STILL_CODECS:
        if time != 0:
            raise ToolError(f"{path} is a still image: use time 0")
        return
    _need_video(meta)
    if time >= meta["duration"]:
        raise ToolError(f"time {time} is not before the end of {path} ({meta['duration']:.3f}s)")


def _publish_sheet(result, target):
    if target is None:
        return result
    target.parent.mkdir(exist_ok=True)
    staged = target.with_name(f".{target.stem}.{uuid.uuid4().hex}.cutbridge-sheet{target.suffix}")
    try:
        shutil.copyfile(result["path"], staged)
        try:
            publish_new(staged, target)
        except FileExistsError as error:
            raise ToolError(f"{target} appeared while writing; it was not replaced. Choose another name.") from error
    finally:
        staged.unlink(missing_ok=True)
    return {**result, "path": str(target), "cache_path": result["path"]}    # evidence names the cached original


def _guides(guides):
    """Filters drawing framing guides on a picture: lines at its thirds and, over the share of each side the caller reserves (a
    platform's buttons and captions), a red veil. The shares are the caller's: no platform's layout is written here."""
    lines = [f"drawbox=x={x}:y={y}:w={w}:h={h}:color=white@0.5:t=fill" for part in (1, 2)
             for x, y, w, h in ((f"iw*{part}/3", 0, 1, "ih"), (0, f"ih*{part}/3", "iw", 1))]
    boxes = {"top": lambda share: (0, 0, "iw", f"ih*{share}"), "bottom": lambda share: (0, f"ih*(1-{share})", "iw", f"ih*{share}"),
             "left": lambda share: (0, 0, f"iw*{share}", "ih"), "right": lambda share: (f"iw*(1-{share})", 0, f"iw*{share}", "ih")}
    for side, share in guides.items():
        if share:
            x, y, w, h = boxes[side](f"{share:.6f}")
            lines.append(f"drawbox=x={x}:y={y}:w={w}:h={h}:color=red@0.3:t=fill")
    return ",".join(lines)


def frame_sheet(cache, items, columns=4, tile_width=320, labels=True, output=None, guides=None):
    """A sheet of chosen frames, from one or several files: {path, time, crop?, label?} per tile, in reading order. Tiles
    keep their aspect ratio inside a 16:9 cell (grey bars), so files of any size line up. `guides` ({} for thirds only) are
    drawn on each picture, after its crop."""
    dest = output_path(str(output), label="arguments.output") if output is not None else None
    for item in items:
        _media_time(item["path"], cache, item["time"])
    columns = min(columns, len(items))
    tile_height = round(tile_width * 9 / 16 / 2) * 2
    use_labels = labels and FONT.is_file()
    signature = [[str(item["path"]), Path(item["path"]).stat().st_size, Path(item["path"]).stat().st_mtime_ns, item["time"],
                  item.get("crop"), item.get("label")] for item in items]

    def build(base):
        out = base.with_suffix(".jpg")
        command, branches = [_tool("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "info", "-y"], []
        for k, item in enumerate(items):
            command += ["-ss", f"{item['time']:.6f}", "-i", str(item["path"])]
            chain = f"[{k}:v:0]trim=end_frame=1"
            crop = item.get("crop")
            if crop:
                chain += f",crop=iw*{crop['width']}:ih*{crop['height']}:iw*{crop['x']}:ih*{crop['y']}"
            chain += f",{_fit(tile_width, tile_height)}{',' + _guides(guides) if guides is not None else ''},pad={tile_width}:{tile_height}:(ow-iw)/2:(oh-ih)/2:color=0x808080,showinfo"
            if use_labels:
                # The label is the caller's text: read from a file with expansion off, so no character is interpreted. The file is
                # named without its folder (FFmpeg runs in the cache): a quote in that path (O'Brien) would end the option.
                text = base.with_name(f"{base.name}.label{k}.txt")
                text.write_text(item.get("label") or f"{k + 1}  {Path(item['path']).name[:28]}  {item['time']:.2f}s", "utf-8")
                chain += _drawtext(f"textfile='{text.name}':expansion=none")
            branches.append(chain + f",setpts=PTS-STARTPTS[t{k}]")
        graph, label = _xstack(branches, columns)
        done = _run([*command, "-filter_complex", graph, "-map", label, "-frames:v", "1", "-q:v", "4", str(out)], 300, cwd=cache)
        found = sorted((int(index), float(value)) for index, value in SHOWINFO_N.findall(done.stderr.decode("utf-8", "replace")))
        if len(found) < len(items) or not out.is_file():
            raise ToolError("Not every tile produced a frame (a gap in a file?); check the times")
        w, h = _size(out)
        return {"kind": "image", "path": str(out), "width": w, "height": h, "bytes": out.stat().st_size, "columns": columns,
                "rows": math.ceil(len(items) / columns), "tiles": [{"path": str(item["path"]), "requested_time": item["time"],
                                                                   "observed_time": round(item["time"] + found[k][1], 3)}
                                                                  for k, item in enumerate(items)],
                "labels_burned": use_labels, "order": "left to right, top to bottom", **({"guides": guides} if guides is not None else {})}
    result = _cached(cache, _key(items[0]["path"], "frame_sheet", items=signature, columns=columns, tile_width=tile_width, labels=use_labels, fit=2,
                                 **({"guides": guides} if guides is not None else {})), build)
    return _publish_sheet(result, dest)


MAX_SHEET_TILES = 36


def _has_video_frame(path, start, end):
    """True when at least one decoded video frame lies in [start, end)."""
    done = _run([_tool("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "info", "-ss", f"{start:.6f}",
                 "-t", f"{max(0.001, end - start):.6f}", "-i", str(path), "-map", "0:v:0", "-frames:v", "1",
                 "-vf", "showinfo", "-fps_mode", "passthrough", "-f", "null", "-"], 120)
    seen = [start + float(value) for value in SHOWINFO.findall(done.stderr.decode("utf-8", "replace"))]
    margin = min(1e-5, (end - start) / 2)
    return any(at < end - margin for at in seen)


def _tile_levels(path, times, fps):
    """One RMS dBFS value per tile for [time, time + 1/fps) on audio stream 0, using _audio_rms."""
    step = 1.0 / fps
    measured = _audio_rms(path, max(0.0, times[0]), times[-1] + step, step, 0, align=True)
    if not measured:
        return [None] * len(times)
    tolerance = 0.5 * step + 0.002
    values = []
    for at in times:
        nearest = min(measured, key=lambda item: abs(item["time"] - at))
        values.append(nearest["rms_db"] if abs(nearest["time"] - at) <= tolerance else None)
    return values


def contact_sheet(path, cache, start=0.0, end=None, count=None, columns=4, tile_width=320, labels=True, output=None, fps=None):
    if fps is not None and count is not None:
        raise ToolError("Pass fps or count, not both: omit count to sample at fps, or omit fps to spread count frames evenly.")
    dest = output_path(str(output), label="arguments.output") if output is not None else None
    meta = info(path, cache)
    video = _need_video(meta)
    end = meta["duration"] if end is None else min(end, meta["duration"])
    if end <= start:
        raise ToolError("end must be greater than start and inside the media")
    use_labels = labels and FONT.is_file()
    if fps is not None:
        source_fps = video.get("fps")
        if not source_fps or source_fps <= 0:
            raise ToolError("The file's frame rate could not be determined; omit fps and use count instead.")
        if fps > source_fps:
            cap = math.floor(source_fps * 1000) / 1000
            raise ToolError(f"fps ({fps:g}) exceeds the file's frame rate ({source_fps:.3f} fps); use fps <= {cap:g} or omit fps and use count.")
        audio_streams = sum(1 for stream in meta["streams"] if stream["type"] == "audio")

        def build_fps(base):
            half = 0.5 / source_fps
            # A tile is the frame nearest its target, so a frame up to half a frame before start belongs to the range:
            # the refusal and next_start use the same tolerance, or a chain can end one frame short of the file.
            if not _has_video_frame(path, max(0.0, start - half), end):
                raise ToolError(f"No video frame falls in [{start:g}, {end:g}) s; widen the range or move start/end to where the video has frames.")
            out = base.with_suffix(".jpg")
            targets = [start + k / fps for k in range(MAX_SHEET_TILES) if k == 0 or start + k / fps < end - 1e-5]
            seek = math.floor(max(0.0, start - half - 1.0 / source_fps) * 1000) / 1000
            rel_start = start - seek
            max_t = end - seek + half
            dur = max(0.05, (targets[-1] - seek) + half + 2.0 / source_fps)
            # Single-pass decoded-timestamp selection (never the fps filter): picks the nearest source frame for each target.
            expr = (f"if(eq(n,0),st(0,0),0);"
                    f"if(lt(ld(0),{len(targets)})*lt(t,{max_t:.9f})*gte(t,{rel_start:.9f}+ld(0)/{fps:.9f}-{half + 1e-6:.9f}),"
                    f"st(0,max(ld(0)+1,floor((t-{rel_start:.9f}+{half - 1e-6:.9f})*{fps:.9f})+1)),0)")

            def render(cols, grid_rows):
                chain = f"showinfo,select='{expr}',{_width(tile_width)},showinfo"
                if use_labels:
                    chain += _drawtext(f"text='%{{pts\\:hms\\:{seek:.3f}}}'")
                chain += f",tile={cols}x{grid_rows}:color=0x808080"
                return _run([_tool("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "info", "-y",
                             "-ss", f"{seek:.6f}", "-t", f"{dur:.6f}", "-i", str(path), "-map", "0:v:0",
                             "-vf", chain, "-fps_mode", "passthrough", "-frames:v", "1", "-q:v", "4", str(out)], 300)

            cols = min(columns, len(targets))
            grid_rows = math.ceil(len(targets) / cols)
            done = render(cols, grid_rows)
            by_index = {}
            for index, value in SHOWINFO_N.findall(done.stderr.decode("utf-8", "replace")):
                by_index.setdefault(int(index), []).append(seek + float(value))
            indices = sorted(by_index)
            all_pts = by_index[indices[0]] if indices else []
            selected = by_index[indices[-1]] if len(indices) >= 2 else []
            in_range = any(start - half - 1e-4 <= at < end - 1e-5 for at in all_pts)
            if not in_range or not selected or not out.is_file():
                raise ToolError(f"No video frame falls in [{start:g}, {end:g}) s; widen the range or move start/end to where the video has frames.")
            actual_cols = min(columns, len(selected))
            actual_rows = math.ceil(len(selected) / actual_cols)
            if (actual_cols, actual_rows) != (cols, grid_rows):
                render(actual_cols, actual_rows)
                cols, grid_rows = actual_cols, actual_rows
            seen = [round(at, 3) + 0.0 for at in selected]
            w, h = _size(out)
            after = round(start + MAX_SHEET_TILES / fps, 6)
            next_start = after if (len(targets) == MAX_SHEET_TILES and after < end - 1e-5 and _has_video_frame(path, max(0.0, after - half), end)) else None
            result = {"kind": "image", "path": str(out), "width": w, "height": h, "bytes": out.stat().st_size,
                      "columns": cols, "rows": grid_rows, "tiles": len(seen), "times": seen,
                      "labels_burned": use_labels, "order": "left to right, top to bottom",
                      "fill": "unused cells are mid grey, not black", "fps": fps, "next_start": next_start}
            if audio_streams:
                result["levels_db"] = _tile_levels(path, selected, fps)
                note = "levels_db is dBFS RMS per [time, time + 1/fps) tile window on audio stream 0 (null means digital silence)."
                if audio_streams > 1:
                    note += f" The file has {audio_streams} audio streams."
                result["notes"] = note
            else:
                result["notes"] = "No audio stream in the file; levels_db omitted."
            return result

        result = _cached(cache, _key(path, "sheet", start=start, end=end, fps=fps, columns=columns, tile_width=tile_width, labels=use_labels, fit=2),
                         build_fps, evidence=(path, "sheet", start, end))
        return _publish_sheet(result, dest)

    count = 16 if count is None else count
    columns = min(columns, count)
    rows = math.ceil(count / columns)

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
            chain = f"[{k}:v:0]trim=end_frame=1,{_width(tile_width)},showinfo"
            if use_labels:
                chain += _drawtext(f"text='%{{pts\\:hms\\:{target:.3f}}}'")
            branches.append(chain + f",setpts=PTS-STARTPTS[t{k}]")
        graph, label = _xstack(branches, columns)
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
    result = _cached(cache, _key(path, "sheet", start=start, end=end, count=count, columns=columns, tile_width=tile_width, labels=use_labels, fit=2),
                     build, evidence=(path, "sheet", start, end))
    return _publish_sheet(result, dest)


STATS_SIZE = (320, 180)
STILL_CODECS = frozenset(("png", "mjpeg", "bmp", "tiff", "webp"))


def _picture_stats(pixels, width, height):
    """Measurements of one rgb24 frame: BT.709 luma mean and spread (0-255), the share of near-black (<=16) and near-white
    (>=240) pixels, mean saturation ((max-min)/max, percent) and sharpness (mean absolute 4-neighbour Laplacian of luma)."""
    red, green, blue = pixels[0::3], pixels[1::3], pixels[2::3]
    luma = [(54 * r + 183 * g + 19 * b + 128) >> 8 for r, g, b in zip(red, green, blue)]  # 0.2126/0.7152/0.0722 in 1/256
    count = len(luma)
    mean = sum(luma) / count
    spread = math.sqrt(max(0.0, sum(value * value for value in luma) / count - mean * mean))
    chroma = 0.0
    for r, g, b in zip(red, green, blue):
        high = max(r, g, b)
        if high:
            chroma += (high - min(r, g, b)) / high
    edges = 0
    for row in range(1, height - 1):
        at = row * width
        above, here, below = luma[at - width:at], luma[at:at + width], luma[at + width:at + 2 * width]
        edges += sum(abs(4 * c - l - r - u - d) for l, c, r, u, d in zip(here, here[1:], here[2:], above[1:], below[1:]))
    inner = max(1, (width - 2) * (height - 2))
    return {"luma_mean": round(mean, 1), "luma_spread": round(spread, 1),
            "black_percent": round(100 * sum(1 for value in luma if value <= 16) / count, 2),
            "white_percent": round(100 * sum(1 for value in luma if value >= 240) / count, 2),
            "saturation_percent": round(100 * chroma / count, 1), "sharpness": round(edges / inner, 2)}


SHOWINFO_GRID = re.compile(r"Parsed_showinfo_(\d+) @ \w+\][^\n]*?sar:(\d+)/(\d+) s:(\d+)x(\d+)")
GRID_FRAME = (320, 180)   # the picture a grid is measured on: scaled as frame_stats scales it, YUV 4:2:0 (the Y plane first)


def _cell_totals(rows, rowcell, edges, cols, nrows):
    """Sums per cell of per-row value lists (None rows are left out)."""
    totals = [[0.0] * cols for _ in range(nrows)]
    for y, values in enumerate(rows):
        if values is None:
            continue
        row = totals[rowcell[y]]
        for c in range(cols):
            row[c] += sum(values[edges[c]:edges[c + 1]])
    return totals


def _grid_measures(frames, cols, rows):
    """Per cell, for one time: (sharpness, contrast, motion) as rows x cols matrices; motion None without a next frame. Sharpness
    is the mean absolute 4-neighbour Laplacian of luma over the cell's inner pixels, contrast the luma standard deviation,
    motion the mean absolute luma difference to the next frame."""
    width, height = GRID_FRAME
    size = width * height
    edges_x = [round(c * width / cols) for c in range(cols + 1)]
    edges_y = [round(r * height / rows) for r in range(rows + 1)]
    rowcell = [next(r for r in range(rows) if edges_y[r] <= y < edges_y[r + 1]) for y in range(height)]
    luma = [[frame[y * width:(y + 1) * width] for y in range(height)] for frame in frames]
    count = [[(edges_x[c + 1] - edges_x[c]) * (edges_y[r + 1] - edges_y[r]) for c in range(cols)] for r in range(rows)]
    here = luma[0]
    laplacian = [None] + [[0] + [abs(4 * c - l - r - u - d) for l, c, r, u, d in zip(here[y], here[y][1:], here[y][2:],
                                                                                        here[y - 1][1:], here[y + 1][1:])] + [0]
                          for y in range(1, height - 1)] + [None]
    inner = [[max(0, min(edges_x[c + 1], width - 1) - max(edges_x[c], 1)) * max(0, min(edges_y[r + 1], height - 1) - max(edges_y[r], 1))
              for c in range(cols)] for r in range(rows)]   # interior pixels of each cell: the Laplacian needs a neighbour on each side
    sharp = _cell_totals(laplacian, rowcell, edges_x, cols, rows)
    sharpness = [[sharp[r][c] / inner[r][c] if inner[r][c] else 0.0 for c in range(cols)] for r in range(rows)]
    total = _cell_totals(here, rowcell, edges_x, cols, rows)
    squares = _cell_totals([[v * v for v in row] for row in here], rowcell, edges_x, cols, rows)
    contrast = [[math.sqrt(max(0.0, squares[r][c] / count[r][c] - (total[r][c] / count[r][c]) ** 2)) for c in range(cols)]
                for r in range(rows)]
    motion = None
    if len(frames) > 1:
        diff = _cell_totals([[abs(p - q) for p, q in zip(a, b)] for a, b in zip(here, luma[1])], rowcell, edges_x, cols, rows)
        motion = [[diff[r][c] / count[r][c] for c in range(cols)] for r in range(rows)]
    return sharpness, contrast, motion, size


def _shares(matrix):
    total = sum(sum(row) for row in matrix)
    return [[value / total if total else 0.0 for value in row] for row in matrix]


def _grid_stats(path, cache, times, crop, grid):
    """Per cell of a grid over the listed times: sharpness, contrast and motion, their means over the times, each measure's share
    of the picture (and the mean of the three shares, "combined"), column and row totals of the combined share, and the 9:16
    window that holds the most of it. One FFmpeg call decodes each time's frame and the next one; the window is in full-frame
    fractions, so a crop can take it unchanged."""
    columns, rows = grid
    width, height = GRID_FRAME

    def build(base):
        inputs, graph, outputs = [], [], []
        for k, target in enumerate(times):
            inputs += ["-ss", f"{target:.6f}", "-i", str(path)]
            chain = f"[{k}:v:0]trim=end_frame=2,showinfo[i{k}];[i{k}]"
            if crop:
                chain += f"crop=iw*{crop['width']}:ih*{crop['height']}:iw*{crop['x']}:ih*{crop['y']},"
            graph.append(chain + f"scale={width}:{height},format=yuv420p[g{k}]")
            outputs += ["-map", f"[g{k}]", "-frames:v", "2", "-f", "rawvideo", f"{base.name}.{k}.raw"]   # _cached deletes them, also after a failure
        command = [_tool("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "info", *inputs, "-filter_complex", ";".join(graph), *outputs]
        done = _run(command, 300, cwd=cache)
        # Every branch decodes the same file, so one picture size and SAR serve all of them (showinfo runs before the crop).
        found = SHOWINFO_GRID.search(done.stderr.decode("utf-8", "replace"))
        if found is None:
            raise ToolError("FFmpeg reported no picture size for the measured frames")
        shape = tuple(int(value) for value in found.groups()[1:])
        cell_sums = []
        frame_size = width * height * 3 // 2
        for k in range(len(times)):
            data = (cache / f"{base.name}.{k}.raw").read_bytes()
            frames = [data[i * frame_size:i * frame_size + width * height] for i in range(len(data) // frame_size)]
            if not frames:
                raise ToolError("Not every requested time produced a frame (a gap in the media?); measure fewer times")
            cell_sums.append((_grid_measures(frames, columns, rows), shape))
        return cell_sums
    key = _key(path, "frame_stats", times=times, crop=crop, grid=grid, shape=1)
    return _cached(cache, key, lambda base: _grid_result(path, times, crop, grid, build(base)))


def _grid_result(path, times, crop, grid, measured):
    columns, rows = grid
    count = len(measured)
    sharpness = [[sum(item[0][0][r][c] for item in measured) / count for c in range(columns)] for r in range(rows)]
    contrast = [[sum(item[0][1][r][c] for item in measured) / count for c in range(columns)] for r in range(rows)]
    motions = [item[0][2] for item in measured if item[0][2] is not None]
    motion = [[sum(m[r][c] for m in motions) / len(motions) for c in range(columns)] for r in range(rows)] if motions else None
    shares = {"sharpness": _shares(sharpness), "contrast": _shares(contrast)}
    measures = [shares["sharpness"], shares["contrast"]]
    if motion is not None:
        shares["motion"] = _shares(motion)
        measures.append(shares["motion"])
    combined = [[sum(m[r][c] for m in measures) / len(measures) for c in range(columns)] for r in range(rows)]
    shares["combined"] = combined
    columns_total = [sum(combined[r][c] for r in range(rows)) for c in range(columns)]
    rows_total = [sum(row) for row in combined]
    result = {"kind": "frame_grid", "grid": {"columns": columns, "rows": rows,
              "sharpness": [[round(v, 3) for v in row] for row in sharpness], "contrast": [[round(v, 3) for v in row] for row in contrast],
              "motion": None if motion is None else [[round(v, 3) for v in row] for row in motion],
              "shares": {name: [[round(v, 4) for v in row] for row in matrix] for name, matrix in shares.items()},
              "columns_total": [round(v, 4) for v in columns_total], "rows_total": [round(v, 4) for v in rows_total]},
              "grid_units": "sharpness: mean absolute Laplacian of luma (0-255 scale of 320x180 YUV); contrast: luma standard deviation; "
                       "motion: mean absolute luma difference to the next frame, null without one; shares: each cell's part of the "
                       "picture's total for that measure, combined = their mean. Values are means over the listed times."}
    # The densest 9:16 window, as full-frame fractions (crop applied to x and width). Absent when the picture is not wider than 9:16.
    sn, sd, w, h = measured[0][1]
    if not sn or not sd:   # FFmpeg writes an unknown pixel shape 0/1: square
        sn = sd = 1
    display = w * sn / (h * sd) * ((crop["width"] / crop["height"]) if crop else 1)
    if display > 9 / 16 + 1e-9:
        fraction = (9 / 16) / display
        offset = crop["x"] if crop else 0.0
        scale = crop["width"] if crop else 1.0
        best = None
        for step in range(0, round((1 - fraction) * columns * 20) + 1):
            left = (1 - fraction) * step / (round((1 - fraction) * columns * 20) or 1)
            share = 0.0
            for c in range(columns):
                overlap = max(0.0, min(left + fraction, (c + 1) / columns) - max(left, c / columns))
                share += columns_total[c] * overlap * columns
            rank = (round(share, 6), -abs(left - (1 - fraction) / 2))   # an even picture has no densest side: the middle
            if best is None or rank > best[2]:
                best = (left, share, rank)
        result["densest_9x16_window"] = {"x": round(offset + best[0] * scale, 4), "width": round(fraction * scale, 4),
                                         "share": round(best[1], 4)}
    return result


def frame_stats(path, cache, times, crop=None, grid=None):
    """Picture measurements at given times in one FFmpeg call: each frame (optionally cropped, as fractions of the frame
    so a crop survives a change of source size) is scaled to 320x180 and measured in Python."""
    meta = info(path, cache)
    video = next((stream for stream in meta["streams"] if stream["type"] == "video"), None)
    if meta["duration"] is None and video is not None and video.get("codec") in STILL_CODECS:
        # A still (a VEGAS snapshot, a PNG overlay) has one frame and no duration.
        if any(value != 0 for value in times):
            raise ToolError("A still image has a single frame: use times [0]")
    else:
        _need_video(meta)
        late = [value for value in times if value >= meta["duration"]]
        if late:
            raise ToolError(f"times must be before the end of the media ({meta['duration']:.3f}s): {late[:4]}")
    if grid:   # the per-frame measures as without a grid, plus the cells
        cells = _grid_stats(path, cache, times, crop, grid)
        return {**frame_stats(path, cache, times, crop), **{key: value for key, value in cells.items() if key not in ("kind", "cached")}}
    width, height = STATS_SIZE

    def build(_):
        command = [_tool("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "info"]
        branches = []
        for k, target in enumerate(times):
            command += ["-ss", f"{target:.6f}", "-i", str(path)]
            chain = f"[{k}:v:0]trim=end_frame=1"
            if crop:
                chain += f",crop=iw*{crop['width']}:ih*{crop['height']}:iw*{crop['x']}:ih*{crop['y']}"
            branches.append(chain + f",scale={width}:{height},format=rgb24,showinfo,setpts=PTS-STARTPTS[f{k}]")
        if len(times) == 1:
            graph, label = branches[0], "[f0]"
        else:
            graph = ";".join(branches) + ";" + "".join(f"[f{k}]" for k in range(len(times))) + f"vstack=inputs={len(times)}[all]"
            label = "[all]"
        done = _run([*command, "-filter_complex", graph, "-map", label, "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], 300)
        size = width * height * 3
        if len(done.stdout) != size * len(times):
            raise ToolError("Not every requested time produced a frame (a gap in the media?); measure fewer times")
        found = sorted((int(index), float(value)) for index, value in SHOWINFO_N.findall(done.stderr.decode("utf-8", "replace")))
        frames = []
        for k, target in enumerate(times):
            observed = round(target + found[k][1], 3) if k < len(found) else None
            frames.append({"requested_time": target, "observed_time": observed,
                           **_picture_stats(done.stdout[k * size:(k + 1) * size], width, height)})
        return {"kind": "frame_stats", "path": str(path), "crop": crop, "measured_size": [width, height], "frames": frames,
                "units": "luma 0-255 (BT.709 on full-range RGB); percents of pixels; sharpness is the mean absolute "
                         "Laplacian at 320x180, comparable only between frames measured the same way"}
    return _cached(cache, _key(path, "frame_stats", times=times, crop=crop), build)


LRA = re.compile(r"Summary:.*?\bLRA:\s+([\d.]+) LU", re.S)


def _loudness(path, start=None, length=None, timeout=900):
    """EBU R128 integrated loudness, loudness range and true peak of the first audio stream (optionally of a range)."""
    span = (["-ss", f"{start:.6f}", "-t", f"{length:.6f}"] if start is not None else [])
    done = _run([_tool("ffmpeg"), "-nostdin", "-hide_banner", "-nostats", *span, "-i", str(path), "-map", "0:a:0",
                 "-af", "ebur128=peak=true", "-f", "null", "-"], timeout)
    log = done.stderr.decode("utf-8", "replace")
    loud, spread = LOUDNESS.search(log), LRA.search(log)
    number = lambda text: None if text is None or text == "-inf" else float(text)
    level = number(loud.group(1)) if loud else None
    # FFmpeg prints -70 LUFS (the absolute gate) when every block was gated out: that is silence, not a level.
    return {"integrated_lufs": None if level is None or level <= -70 else level, "true_peak_dbfs": number(loud.group(2)) if loud else None,
            "loudness_range_lu": number(spread.group(1)) if spread else None}


def _need_audio(meta):
    audio = next((stream for stream in meta["streams"] if stream["type"] == "audio"), None)
    if audio is None or meta["duration"] is None:
        raise ToolError("The file has no audio stream or no known duration")
    return audio


def loudness(path, cache, ranges=None):
    """Integrated loudness, loudness range and true peak, for the whole file or per [start, end) range (one pass each)."""
    meta = info(path, cache)
    _need_audio(meta)
    spans = ranges or [{"start": 0.0, "end": meta["duration"]}]
    for span in spans:
        if span["end"] <= span["start"]:
            raise ToolError(f"each range needs end > start (got {span})")
        if span["start"] >= meta["duration"]:
            raise ToolError(f"range starts after the end of the media ({meta['duration']:.3f}s): {span}")

    def build(_):
        measured = []
        for span in spans:
            end = min(span["end"], meta["duration"])
            values = _loudness(path, span["start"], end - span["start"]) if ranges else _loudness(path)
            measured.append({"start": span["start"], "end": round(end, 3), **values})
        return {"kind": "loudness", "path": str(path), "ranges": measured,
                "notes": "EBU R128 on the first audio stream. Integrated loudness needs at least 0.4 s of sound above the "
                         "gate; null means silence or a range too short to measure."}
    return _cached(cache, _key(path, "loudness", ranges=ranges), build)


MASTER_SUFFIXES = (".mp4", ".m4v", ".mov", ".mkv", ".m4a")
MASTER_PASSES = 4


def master_audio(path, cache, output, target_lufs=-14.0, true_peak_max=-1.0, overwrite=False):
    """Bring the first audio stream to a loudness target with a true-peak ceiling; video is copied untouched.

    Each pass applies gain and a limiter, encodes AAC, then measures the encoded file, because AAC overshoots the
    limiter (measured on game sound: a -1 dB ceiling still read 0 dBTP after encoding; -4 dB was needed). Up to four
    passes correct gain and ceiling from those measurements. The source is never written; the output appears only complete.
    """
    meta = info(path, cache)
    _need_audio(meta)
    source = _loudness(path)
    if source["integrated_lufs"] is None:
        raise ToolError("The audio is silent or too short to measure; nothing was written")
    gain, ceiling = target_lufs - source["integrated_lufs"], true_peak_max - 3.0
    container = ["-movflags", "+faststart"] if output.suffix.lower() in (".mp4", ".m4v", ".mov", ".m4a") else []
    output.parent.mkdir(exist_ok=True)
    passes, staged = [], None
    try:
        for _ in range(MASTER_PASSES):
            if staged is not None:
                staged.unlink(missing_ok=True)
            staged = output.with_name(f".{output.stem}.{uuid.uuid4().hex}.cutbridge-master{output.suffix}")
            limit = max(0.0625, min(1.0, 10 ** (ceiling / 20)))  # alimiter accepts 0.0625..1
            chain = (f"volume={gain:.2f}dB,alimiter=limit={limit:.4f}:attack=2:release=80:level=false:latency=true,"
                     "aresample=48000")
            _run([_tool("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(path), "-map", "0:v?", "-map", "0:a:0",
                  "-c:v", "copy", "-af", chain, "-c:a", "aac", "-b:a", "256k", *container, str(staged)], 1800)
            result = _loudness(staged)
            passes.append({"gain_db": round(gain, 2), "ceiling_db": round(ceiling, 2), **result})
            level, peak = result["integrated_lufs"], result["true_peak_dbfs"]
            if level is not None and abs(level - target_lufs) <= 0.5 and peak is not None and peak <= true_peak_max:
                break
            if peak is not None and peak > true_peak_max:
                ceiling -= peak - true_peak_max + 0.3
            if level is not None:
                gain += target_lufs - level
        if overwrite:
            os.replace(staged, output)
        else:
            try:
                publish_new(staged, output)
            except FileExistsError as error:
                raise ToolError(f"{output} appeared while mastering; it was not replaced. Choose another name.") from error
            staged.unlink(missing_ok=True)
        staged = None
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)
    final = passes[-1]
    problems = []
    if final["integrated_lufs"] is None or abs(final["integrated_lufs"] - target_lufs) > 0.5:
        problems.append(f"integrated loudness {final['integrated_lufs']} LUFS is not within 0.5 LU of {target_lufs}")
    if final["true_peak_dbfs"] is None or final["true_peak_dbfs"] > true_peak_max:
        problems.append(f"true peak {final['true_peak_dbfs']} dBFS is above {true_peak_max}")
    return {"kind": "master", "path": str(path), "output": str(output), "source": source, "passes": passes,
            "result": {key: final[key] for key in ("integrated_lufs", "true_peak_dbfs", "loudness_range_lu")},
            "target_lufs": target_lufs, "true_peak_max": true_peak_max, "problems": problems, "ok": not problems,
            "notes": "Only the first audio stream is kept (AAC 256 kb/s, 48 kHz); video streams are copied without re-encoding."}


def _audio_rms(path, start, end, window, audio_stream=0, align=False):
    samples = max(1, round(48000 * window))
    resample = "aresample=48000:first_pts=0" if align else "aresample=48000"
    chain = f"{resample},asetnsamples=n={samples}:p=0,astats=metadata=1:reset=1,ametadata=print:key=lavfi.astats.Overall.RMS_level:file=-"
    done = _run([_tool("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error", "-ss", f"{start:.6f}", "-t", f"{end - start:.6f}",
                 "-i", str(path), "-map", f"0:a:{audio_stream}", "-af", chain, "-f", "null", "-"], 300)
    return [{"time": round(start + float(t), 3), "rms_db": None if "inf" in value else round(float(value), 1)}
            for t, value in LEVEL.findall(done.stdout.decode("utf-8", "replace"))]


def audio_levels(path, cache, start=0.0, end=None, window=None, audio_stream=0, series=False):
    meta = info(path, cache)
    streams = sum(1 for stream in meta["streams"] if stream["type"] == "audio")
    if not streams or meta["duration"] is None:
        raise ToolError("The file has no audio stream or no known duration")
    if audio_stream >= streams:
        raise ToolError(f"audio_stream {audio_stream} does not exist: the file has {streams} audio stream(s), numbered 0 to {streams - 1}")
    end = meta["duration"] if end is None else min(end, meta["duration"])
    if end <= start:
        raise ToolError("end must be greater than start and inside the media")
    span = end - start
    smallest = math.ceil(span / MAX_WINDOWS * 10) / 10
    if span / smallest > MAX_WINDOWS:
        smallest = round(smallest + 0.1, 1)
    if window is None:
        # Smallest window (0.1 s steps, at least 1 s, at most 60 s) that keeps the range within MAX_WINDOWS.
        window = min(60.0, max(1.0, smallest))
    if span / window > MAX_WINDOWS:
        if smallest > 60.0:
            raise ToolError(f"More than {MAX_WINDOWS} windows requested; narrow the range to at most {MAX_WINDOWS * 60} s (window is capped at 60 s)")
        raise ToolError(f"More than {MAX_WINDOWS} windows requested; narrow the range or use window >= {max(0.1, smallest):g} s")

    def build(_):
        levels = _audio_rms(path, start, end, window, audio_stream)
        loud = sorted((item for item in levels if item["rms_db"] is not None), key=lambda item: -item["rms_db"])[:8]
        warnings = [f"The file has {streams} audio streams; only stream {audio_stream} was measured. Pass audio_stream to measure another."] if streams > 1 else []
        return {"kind": "levels", "path": str(path), "window": window, "windows": len(levels), "levels": levels,
                "loudest": loud, "audio_stream": audio_stream, "audio_stream_count": streams, "warnings": warnings,
                "unit": "dBFS RMS per window; null means digital silence"}
    result = _cached(cache, _key(path, "levels", start=start, end=end, window=window, audio_stream=audio_stream), build)
    if series:
        return result
    # Compact by default: one row per window costs about 35 characters of client context (450 rows for 7 minutes at 1 s).
    measured = [item["rms_db"] for item in result["levels"] if item["rms_db"] is not None]
    compact = {key: value for key, value in result.items() if key != "levels"}
    return {**compact, "range": [round(start, 3), round(end, 3)], "rms_db_min": min(measured, default=None),
            "rms_db_max": max(measured, default=None), "silent_windows": len(result["levels"]) - len(measured),
            "series": "omitted; pass series=true for every window"}


SILENCE_START = re.compile(r"silence_start:\s*(-?[\d.]+)")
SILENCE_END = re.compile(r"silence_end:\s*(-?[\d.]+)")
MAX_DETECTED = 1000


def _span(meta, start, end):
    end = meta["duration"] if end is None else min(end, meta["duration"])
    if end <= start:
        raise ToolError("end must be greater than start and inside the media")
    return end


TRANSIENT_RATE = 16000        # Hz: the high band (2-7 kHz) holds hi-hats and snare noise, which 8 kHz would cut at 4 kHz
# Hz. The edges of mid and high are filtered twice (24 dB an octave): with one filter a kick's 55 Hz filled the mid band. The mid band
# starts at 300 Hz: a kick's sweep from 140 Hz leaked through a 200 Hz edge as a false mid hit at every kick.
TRANSIENT_BANDS = {"low": (40, 160), "mid": (300, 2000), "high": (2000, 7000), "full": (40, 7000)}
# Percent of the band's strongest hit. Measured on a synthetic drum mix: hi-hats 19 dB under the snare were kept (11 to 14), except
# in the tail of a snare, and the kick's own attack in the mid band read 13.
TRANSIENT_THRESHOLD = 10
TRANSIENT_STEP = 80           # samples per 5 ms block
TRANSIENT_WINDOW = 8          # blocks per 40 ms energy window (the window's level changes by one block per step)
TRANSIENT_RISE = 3.0          # dB in one step: the smallest attack that is a hit candidate
TRANSIENT_WINDOW_RISE = 6.0   # dB across the 40 ms window that ends at a candidate
TRANSIENT_SPACING = 12        # steps (60 ms) between two kept hits of one band
LEVEL_BLOCK = 8000            # samples (0.5 s) of one level
LEVEL_CHANGE = 3.0            # dB between the 2 s before and the 2 s after a level change
MAX_TRANSIENT_SECONDS = 600   # 16 kHz x 4 bands of 16-bit samples: about 38 MB at that length
MAX_HITS, MAX_CHANGES = 1000, 200
LEAK_SHARE, LEAK_WINDOW = 50, 0.06   # percent of the band's strongest hit; seconds between a mid attack and a low attack it may leak from
LEAK_DB = 24.0                       # a mid or high band whose strongest attack is this far under the full band's holds only leakage


def _transient_hits(channel, start, threshold, low=()):
    """Hits of one band: attacks where the level rises at least TRANSIENT_RISE dB in one 5 ms step and TRANSIENT_WINDOW_RISE dB
    over the 40 ms window that ends there. Strength is the amplitude the attack adds, in percent of the band's strongest: in dB
    alone, the faint leak of a hi-hat into a silent bass band rose as much as a kick. Hits below `threshold` percent are left
    out. Returns ((seconds, strength) pairs, strongest first; the dBFS RMS the strongest one adds, None without a hit)."""
    blocks = [sum(map(operator.mul, channel[k:k + TRANSIENT_STEP], channel[k:k + TRANSIENT_STEP]))
              for k in range(0, len(channel) - TRANSIENT_STEP + 1, TRANSIENT_STEP)]
    norm = TRANSIENT_STEP * TRANSIENT_WINDOW * 32768 ** 2
    prefix = [0]
    for value in blocks:
        prefix.append(prefix[-1] + value)
    window = [prefix[k + TRANSIENT_WINDOW] - prefix[k] for k in range(len(blocks) - TRANSIENT_WINDOW + 1)]
    db = [10 * math.log10(max(value / norm, 1e-12)) for value in window]
    rise = [0.0] + [db[k] - db[k - 1] for k in range(1, len(db))]
    candidates = [k for k in range(TRANSIENT_WINDOW, len(db) - 1)
                  if rise[k] >= TRANSIENT_RISE and rise[k] >= rise[k - 1] and rise[k] > rise[k + 1]
                  and db[k] - db[k - TRANSIENT_WINDOW] >= TRANSIENT_WINDOW_RISE]
    if not candidates:
        return [], None
    amplitude = [math.sqrt(value / norm) for value in window]
    added = {k: max(amplitude[k:k + TRANSIENT_WINDOW + 1]) - amplitude[k - TRANSIENT_WINDOW] for k in candidates}
    # An attack that coincides with a low-band attack is the kick's skirt unless it is strong: it may not set the band's reference.
    coincide = {k for k in candidates if any(abs(start + (k + TRANSIENT_WINDOW - 1) * TRANSIENT_STEP / TRANSIENT_RATE - u) <= LEAK_WINDOW for u in low)}
    independent = [added[k] for k in candidates if k not in coincide]
    reference = max(independent) if independent else max(added.values())
    candidates = [k for k in candidates if k not in coincide or added[k] >= LEAK_SHARE / 100 * reference]
    strongest = max(added[k] for k in candidates)
    kept = []
    for k in sorted(candidates, key=lambda k: -added[k]):
        strength = 100 * added[k] / strongest
        if strength < threshold or any(abs(k - other) < TRANSIENT_SPACING for other, _ in kept):
            continue
        kept.append((k, strength))
    # The attack enters the newest block of its window: its time is that block's middle.
    return [(start + (k + TRANSIENT_WINDOW - 1) * TRANSIENT_STEP / TRANSIENT_RATE + TRANSIENT_STEP / 2 / TRANSIENT_RATE,
             round(strength, 1)) for k, strength in kept], (round(20 * math.log10(strongest), 1) if strongest > 0 else None)


def _block_levels(channel, size=LEVEL_BLOCK):
    """dBFS RMS of each block of `size` samples (default 0.5 s) of one band (a short last block is left out)."""
    levels = []
    for k in range(0, len(channel) - size + 1, size):
        power = sum(map(operator.mul, channel[k:k + size], channel[k:k + size])) / size / 32768 ** 2
        levels.append(round(10 * math.log10(max(power, 1e-12)), 2))
    return levels


def _level_changes(levels, start):
    """Points where the mean of the 2 s after differs from the mean of the 2 s before by at least LEVEL_CHANGE dB; a point is kept
    when it is the strongest of its 2 s. Returns (block index, before, after) of each."""
    spans = [(i, sum(levels[i - 4:i]) / 4, sum(levels[i:i + 4]) / 4) for i in range(4, len(levels) - 3)]
    candidates = [(abs(after - before), i, before, after) for i, before, after in spans if abs(after - before) >= LEVEL_CHANGE]
    kept = []
    for delta, i, before, after in sorted(candidates, reverse=True):
        if all(abs(i - other[1]) >= 4 for other in kept):
            kept.append((delta, i, before, after))
    return [(i, before, after) for _, i, before, after in sorted(kept, key=lambda item: item[1])]


FRAME_SAMPLE = 600        # frames read from the start of a file to judge its rate: a bounded sample
VARIABLE_SPREAD = 0.05    # the 10-90 % spread of frame intervals, over the median interval, above which the rate varies


def frame_times_vary(times):
    """Whether frame intervals vary: their 10-90 % spread is more than 5 % of the median interval. None under 8 frame times. Isolated late
    frames do not count (the average rate and the frame count catch those); a rate that drifts or alternates does."""
    if len(times) < 8:
        return None
    gaps = sorted(b - a for a, b in zip(times, times[1:]))
    median = gaps[len(gaps) // 2]
    if median <= 0:
        return None
    return (gaps[int(0.9 * (len(gaps) - 1))] - gaps[int(0.1 * (len(gaps) - 1))]) / median > VARIABLE_SPREAD


def _frame_times(path, cache):
    def build(_):
        done = _run([_tool("ffprobe"), "-v", "error", "-select_streams", "v:0", "-read_intervals", f"%+#{FRAME_SAMPLE}", "-show_entries",
                     "frame=pts_time", "-of", "csv=p=0", str(path)], 120)
        times = []
        for token in done.stdout.decode("utf-8", "replace").split():
            try:
                times.append(float(token))
            except ValueError:   # "N/A" for a frame without a time
                pass
        return {"kind": "frame_times", "times": times}
    return _cached(cache, _key(path, "frame_times", shape=1, sample=FRAME_SAMPLE), build)["times"]


def mark_variable(clock, path, cache):
    """analysis.clock with its video marked variable when the frame times vary although the average rate looks nominal."""
    video = clock.get("video")
    if video is None:
        return clock
    varies = frame_times_vary(_frame_times(path, cache))
    if varies and not video["variable"]:
        video["variable"] = True
        clock["notes"].append("frame times vary although the average rate looks nominal: exact frame addressing is not claimed")
    return clock


def band_hits(channels, start, threshold=TRANSIENT_THRESHOLD):
    """{band: (hits, strongest dB)} of band_channels output, with the leakage rules: a mid or high attack that coincides with a
    low-band attack must be strong to count, and a band whose strongest attack sits LEAK_DB under the full band's holds no hits."""
    found = {"low": _transient_hits(channels["low"], start, threshold)}
    low_times = [t for t, _ in found["low"][0]]   # the kick's skirt leaks into mid and high
    for name in ("mid", "high"):
        found[name] = _transient_hits(channels[name], start, threshold, low_times)
    full_db = _transient_hits(channels["full"], start, threshold)[1]
    for name in ("mid", "high"):
        if found[name][1] is None or full_db is None or found[name][1] < full_db - LEAK_DB:
            found[name] = ([], found[name][1])
    return found


def band_channels(path, start, end, stream=0):
    """The four analysis bands of audio stream `stream` (its rank among the audio streams) over [start, end) seconds, as mono
    16-bit samples at TRANSIENT_RATE: {low, mid, high, full}. Shared by transients and analysis."""
    from array import array
    names = "".join(f"[{name}]" for name in TRANSIENT_BANDS)
    graph = (f"[0:a:{stream}]aresample={TRANSIENT_RATE},aformat=channel_layouts=mono,asplit={len(TRANSIENT_BANDS)}{names};"
             + ";".join(f"[{name}]" + ",".join([f"highpass=f={low}"] * (2 if name in ("mid", "high") else 1) + [f"lowpass=f={high}"] * (2 if name == "mid" else 1)) + f"[{name}1]"
                        for name, (low, high) in TRANSIENT_BANDS.items())   # the mid band's upper edge is doubled too: a hat at 6 kHz leaked through one
             + ";" + "".join(f"[{name}1]" for name in TRANSIENT_BANDS) + f"amerge=inputs={len(TRANSIENT_BANDS)}[all]")
    done = _run([_tool("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error", "-ss", f"{start:.6f}", "-t", f"{end - start:.6f}",
                 "-i", str(path), "-filter_complex", graph, "-map", "[all]", "-f", "s16le", "-acodec", "pcm_s16le", "-"], 600)
    samples = array("h")
    samples.frombytes(done.stdout[:len(done.stdout) - len(done.stdout) % 8])
    return {name: samples[index::4] for index, name in enumerate(("low", "mid", "high", "full"))}


def transients(path, cache, start=0.0, end=None, threshold=None):
    """Hits of attacks in the low (40-160 Hz), mid (200-2000 Hz) and high (2-7 kHz) bands, the level changes of the four bands
    (low, mid, high and the full 40-7000 Hz band) and the sections between the changes with their levels and trends. It needs
    no tempo. Names of the sections are for the reader: the tool measures levels only."""
    from .profiles import leads
    meta = info(path, cache)
    audio = _need_audio(meta)
    end = _span(meta, start, end)
    video_lead, audio_lead = leads(meta)
    start = max(start, float(audio_lead))
    if audio.get("duration") is not None:
        end = min(end, float(audio_lead) + audio["duration"])
    if end - start > MAX_TRANSIENT_SECONDS:
        raise ToolError(f"transients analyses at most {MAX_TRANSIENT_SECONDS // 60} min at a time; pass start and end")
    if end - start < 1:
        raise ToolError("transients needs at least 1 s of sound in the range")
    level = TRANSIENT_THRESHOLD if threshold is None else threshold

    def build(_):
        channels = band_channels(path, start, end)
        found = band_hits(channels, start, level)
        hits = {name: pairs for name, (pairs, _) in found.items()}
        levels = {name: _block_levels(channels[name]) for name in channels}
        changes = []
        for name in channels:
            changes += [{"band": name, "time": round(start + i * LEVEL_BLOCK / TRANSIENT_RATE, 3), "before_db": before, "after_db": after,
                         "delta_db": round(after - before, 1)} for i, before, after in
                        [(i, round(b, 1), round(a, 1)) for i, b, a in _level_changes(levels[name], start)]]
        changes.sort(key=lambda item: item["time"])
        bounds = sorted({item["time"] for item in changes})
        edges = [round(start, 3), *bounds, round(end, 3)]
        sections = []
        for a, b in zip(edges, edges[1:]):
            if b <= a:
                continue
            index = [i for i in range(len(levels["full"])) if a <= start + i * LEVEL_BLOCK / TRANSIENT_RATE < b]
            if not index:
                continue
            means = {name: round(sum(levels[name][i] for i in index) / len(index), 1) for name in levels}
            times = [start + i * LEVEL_BLOCK / TRANSIENT_RATE for i in index]
            trend = None
            if len(index) >= 2:
                mean_t, mean_l = sum(times) / len(times), sum(levels["full"][i] for i in index) / len(index)
                denominator = sum((t - mean_t) ** 2 for t in times)
                trend = round(sum((t - mean_t) * (levels["full"][i] - mean_l) for t, i in zip(times, index)) / denominator, 2)
            sections.append({"start": a, "end": b, "levels_db": means, "trend_db_per_s": trend})
        truncated = any(len(values) > MAX_HITS for values in hits.values()) or len(changes) > MAX_CHANGES or len(sections) > MAX_CHANGES
        return {"kind": "transients", "path": str(path), "start": round(start, 3), "end": round(end, 3), "threshold": level,
                "analysis_rate": TRANSIENT_RATE, "bands_hz": {name: list(edge) for name, edge in TRANSIENT_BANDS.items()},
                "hits": {name: [{"time": round(t, 3), "strength": s} for t, s in sorted(values[:MAX_HITS])] for name, values in hits.items()},
                "hit_count": {name: len(values) for name, values in hits.items()},
                "strongest_db": {name: strongest for name, (_, strongest) in found.items()},
                "changes": changes[:MAX_CHANGES], "change_count": len(changes), "sections": sections[:MAX_CHANGES],
                "truncated": truncated, "notes": "hit strength is the amplitude the attack adds, in percent of the band's strongest hit (past the limit the strongest "
                "are kept) and strongest_db what that hit adds, in dBFS RMS: a band far below the others holds only what leaks into it; a snare "
                "or a hi-hat is broadband, so it can be a hit in several bands; levels are dBFS RMS over "
                "0.5 s; a change is a difference of at least 3 dB between the 2 s after and the 2 s before a point; a section is the "
                "span between two changes, with the mean level of each band and a trend in dB per second of the full band. The "
                "tool gives levels and changes only: a name for a section is the reader's."}
    key = _key(path, "transients", start=start, end=end, threshold=level, shape=1)
    return _cached(cache, key, build)


def scenes_result(path, log, start, end, level, fps):
    """detect's result for the log of scdet over [start, end): shared with profiles, which runs scdet in its own pass."""
    changes = [{"time": round(start + float(at), 3), "score": float(score)} for score, at in SCENE.findall(log)]
    # A shot of one or two frames between two changes is a flash: usually a cut mistake.
    short = [{"start": a["time"], "end": b["time"], "frames": round((b["time"] - a["time"]) * fps)}
             for a, b in zip(changes, changes[1:]) if fps and b["time"] - a["time"] < 2.5 / fps]
    return {"kind": "scenes", "path": str(path), "start": start, "end": round(end, 3), "threshold": level,
            "changes": changes[:MAX_DETECTED], "count": len(changes), "truncated": len(changes) > MAX_DETECTED,
            "short_shots": short[:MAX_DETECTED], "notes": "score is scdet's mean frame difference in percent; fast "
            "motion and flashes score too. A short shot lasts one or two frames between two changes."}


def scenes_key(path, meta, threshold=None):
    """The cache key of detect(kind="scenes") over the whole file: profiles seed it from their own decoding pass."""
    return _key(path, "detect", kind="scenes", start=0.0, end=_span(meta, 0.0, None), threshold=threshold, min_duration=None)


def frames_key(path):
    """The cache key of a decoded frame count (video_frames)."""
    return _key(path, "video_frames", count="decoded")


def is_cached(cache, key):
    return (cache / f"{key}.json").is_file()


def detect(path, cache, kind, start=0.0, end=None, threshold=None, min_duration=None):
    """Scene changes (FFmpeg scdet: score = mean frame difference in percent, default threshold 10) with the shots of one
    or two frames between them, or silences (silencedetect: below threshold dBFS, default -50, for min_duration s)."""
    if kind == "transients":
        if min_duration is not None:
            raise ToolError("kind transients takes no min_duration")
        return transients(path, cache, start, end, threshold)
    meta = info(path, cache)
    _need_video(meta) if kind == "scenes" else _need_audio(meta)
    end = _span(meta, start, end)
    if kind == "scenes":
        fps = next(stream for stream in meta["streams"] if stream["type"] == "video").get("fps") or 0
        level = 10 if threshold is None else threshold
        chain = ["-map", "0:v:0", "-vf", f"scdet=threshold={level}"]
    else:
        level, minimum = (-50 if threshold is None else threshold), (0.5 if min_duration is None else min_duration)
        chain = ["-map", "0:a:0", "-af", f"silencedetect=noise={level}dB:d={minimum}"]

    def build(_):
        done = _run([_tool("ffmpeg"), "-nostdin", "-hide_banner", "-nostats", "-loglevel", "level+info", "-ss", f"{start:.6f}",
                     "-t", f"{end - start:.6f}", "-i", str(path), *chain, "-f", "null", "-"], 1800)
        log = done.stderr.decode("utf-8", "replace")
        if kind == "scenes":
            return scenes_result(path, log, start, end, level, fps)
        starts = [float(value) for value in SILENCE_START.findall(log)]
        ends = [float(value) for value in SILENCE_END.findall(log)]
        silences = [{"start": round(start + a, 3), "end": round(start + (ends[k] if k < len(ends) else end - start), 3)}
                    for k, a in enumerate(starts)]
        return {"kind": "silences", "path": str(path), "start": start, "end": round(end, 3), "threshold_db": level,
                "min_duration": minimum, "silences": silences[:MAX_DETECTED], "count": len(silences),
                "truncated": len(silences) > MAX_DETECTED, "silent_seconds": round(sum(s["end"] - s["start"] for s in silences), 3)}
    return _cached(cache, _key(path, "detect", kind=kind, start=start, end=end, threshold=threshold, min_duration=min_duration), build)


def transcribe(path, cache, model, language="auto", start=0.0, end=None, max_len=42, use_gpu=True):
    """Speech to timed cues with FFmpeg's whisper filter (whisper.cpp). The model is a ggml .bin file the user supplies;
    nothing is downloaded. Cue times are seconds of the file. The filter writes SRT, parsed like vegas_add_subtitles."""
    from .subtitles import parse_srt
    meta = info(path, cache)
    _need_audio(meta)
    end = _span(meta, start, end)
    if not re.fullmatch(r"auto|[A-Za-z]{2,3}(?:-[A-Za-z]{2,4})?", language):   # it goes into a filter graph, where , and : have a meaning
        raise ToolError(f"language is auto or a language code such as fr or en: {language!r}")
    model = Path(model)
    if "'" in str(model):
        raise ToolError(f"the model path cannot contain a quote: {model}")
    stamp = (str(model), model.stat().st_size, model.stat().st_mtime_ns)

    def build(base):
        out = Path(f"{base}.srt")
        options = [f"model='{_filter_path(model)}'", f"language={language}", "format=srt", f"max_len={max_len}",
                   f"use_gpu={'true' if use_gpu else 'false'}", f"destination='{out.name}'"]   # FFmpeg runs in the cache, as in frame_sheet
        # whisper.cpp takes 16 kHz mono; the filter reads timestamps from the trimmed input, so start is added back.
        _run([_tool("ffmpeg"), "-nostdin", "-hide_banner", "-nostats", "-ss", f"{start:.6f}", "-t", f"{end - start:.6f}",
              "-i", str(path), "-map", "0:a:0", "-af", "aresample=16000,aformat=channel_layouts=mono,whisper=" + ":".join(options),
              "-f", "null", "-"], 3600, cwd=cache)
        if not out.is_file():
            raise ToolError("ffmpeg's whisper filter wrote no transcript; check the model file")
        cues = [{**cue, "start": round(cue["start"] + start, 3), "end": round(cue["end"] + start, 3)}
                for cue in parse_srt(out.read_text("utf-8", "replace"))]
        return {"kind": "transcript", "path": str(path), "start": start, "end": round(end, 3), "language": language,
                "model": str(model), "cues": cues, "count": len(cues),
                "notes": "Machine transcript: check names, slang and numbers before burning it in. Cue times are file seconds: for vegas_add_subtitles, "
                         "offset = event start - event source offset (the timeline time of the file's 0 s); drop cues outside the event."}
    return _cached(cache, _key(path, "transcribe", model=stamp, language=language, start=start, end=end, max_len=max_len,
                                use_gpu=use_gpu), build)


BEAT_RATE = 8000      # Hz of the analysed signal: enough for the 40-4000 Hz band
BEAT_HOP = 40         # samples per envelope step: 5 ms
BEAT_WINDOW = 320     # samples per energy window: 40 ms, longer than a 40 Hz bass period (the old script used 46 ms)
MAX_BEATS = 4000
MAX_BEAT_SECONDS = 1800  # 30 min: the 8 kHz signal of both bands is held in memory (about 58 MB at that length)


class BeatGridTooShort(ToolError):
    """Profiles can still report cuts and loudness when the decoded audio is too short."""


def _onsets(samples):
    """Positive change of log energy in 40 ms windows every 5 ms, scaled to a peak of 1. A window shorter than the bass
    period would follow the bass waveform itself rather than its attacks."""
    blocks = [sum(map(operator.mul, part, part)) for part in (samples[k:k + BEAT_HOP] for k in range(0, len(samples) - BEAT_HOP + 1, BEAT_HOP))]
    per = BEAT_WINDOW // BEAT_HOP
    window = sum(blocks[:per])
    energy = [math.log1p(window / 1e7)]
    for k in range(per, len(blocks)):  # window k covers blocks k .. k + per - 1, so it starts at k * 5 ms
        window += blocks[k] - blocks[k - per]
        energy.append(math.log1p(window / 1e7))
    flux = [0.0] + [max(0.0, b - a) for a, b in zip(energy, energy[1:])]
    peak = max(flux) or 1.0
    return [value / peak for value in flux]


def _fold(envelope, period, lo=0, hi=None):
    """Best phase (in steps) of a beat comb of `period` steps and the mean envelope on its teeth, over steps [lo, hi)."""
    hi = len(envelope) if hi is None else hi
    bins = max(1, int(round(period)))
    sums, counts = [0.0] * bins, [0] * bins
    for n in range(lo, hi):
        slot = int((n % period) / period * bins) % bins
        sums[slot] += envelope[n]
        counts[slot] += 1
    best = max(range(bins), key=lambda k: sums[k] / counts[k] if counts[k] else 0.0)
    return (best + 0.5) * period / bins, (sums[best] / counts[best] if counts[best] else 0.0)


def _bar_energy(pcm, start, end, first, beat):
    """Measure complete four-beat groups from the grid phase, without assuming a musical downbeat."""
    def db(samples):
        power = sum(map(operator.mul, samples, samples)) / len(samples) / 32768**2
        return 10 * math.log10(max(power, 10 ** (-96 / 10)))

    bars, shifts = [], []
    low_band, full_band = pcm[0::2], pcm[1::2]
    length = 4 * beat
    limit = min(len(full_band), round((end - start) * BEAT_RATE))
    left = round((first - start) * BEAT_RATE)
    while left < limit:
        i = len(bars)
        right = round((first - start + (i + 1) * length) * BEAT_RATE)
        if right > limit:
            break
        at = round(first + i * length, 3)
        low = db(low_band[left:right])
        full = db(full_band[left:right])
        if bars:
            full_delta, low_delta = full - previous_full, low - previous_low
            if max(abs(full_delta), abs(low_delta)) >= 6:
                shifts.append({"start": at, "full_delta_db": round(full_delta, 1), "low_delta_db": round(low_delta, 1)})
        previous_full, previous_low = full, low
        bars.append({"start": at, "full_db": round(full, 1), "low_db": round(low, 1)})
        left = right
    return bars, shifts


def beat_grid(path, cache, start=0.0, end=None, bpm_min=70.0, bpm_max=200.0, snap=None, energy=False):
    """Constant-tempo beat grid of a music file (port of the montage scripts' beat_grid.py, standard library only).

    FFmpeg gives a mono 8 kHz signal split in two bands, 40-160 Hz (kick) and 40-4000 Hz; Python takes the onsets every 5 ms
    (0.6 low + 0.4 full, as the old script), finds the period by autocorrelation in [bpm_min, bpm_max], refines it by folding
    the onsets on candidate periods (best phase = comb with the most onset energy), and scores each third of the range and
    the half and double tempos so a wrong octave or a tempo change shows."""
    from .profiles import leads
    meta = info(path, cache)
    audio = _need_audio(meta)
    end = _span(meta, start, end)
    if end - start > MAX_BEAT_SECONDS:
        raise ToolError(f"beat_grid analyses at most {MAX_BEAT_SECONDS // 60} min at a time; pass start and end")
    # Raw PCM has no timestamps. Its first sample can be later than the requested start.
    video_lead, audio_lead = leads(meta)
    start = max(start, float(audio_lead))
    if audio.get("duration") is not None:
        end = min(end, float(audio_lead) + audio["duration"])
    if round((end - start) * BEAT_RATE) < 10 * BEAT_RATE:
        raise BeatGridTooShort("beat_grid needs at least 10 s of audio in the requested range")
    if bpm_max <= bpm_min:
        raise ToolError("bpm_max must be greater than bpm_min")

    def build(_):
        graph = (f"[0:a:0]aresample={BEAT_RATE},aformat=channel_layouts=mono,asplit=2[a][b];[a]highpass=f=40,lowpass=f=160[low];"
                 f"[b]highpass=f=40,lowpass=f=4000[full];[low][full]amerge=inputs=2[both]")
        seek = ["-ss", f"{start:.6f}"] if start else []
        done = _run([_tool("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error", *seek, "-t", f"{end - start:.6f}",
                     "-i", str(path), "-filter_complex", graph, "-map", "[both]", "-f", "s16le", "-acodec", "pcm_s16le", "-"], 600)
        pcm = memoryview(done.stdout).cast("h")
        # A container can outlast an audio stream whose duration ffprobe could not determine.
        samples = len(pcm) // 2
        if samples < 10 * BEAT_RATE:
            raise BeatGridTooShort("beat_grid needs at least 10 s of decoded audio in the requested range")
        covered_end = min(end, start + samples / BEAT_RATE)
        low, full = _onsets(pcm[0::2]), _onsets(pcm[1::2])
        raw = [0.6 * a + 0.4 * b for a, b in zip(low, full)]
        envelope = [(raw[max(0, n - 1)] + raw[n] + raw[min(len(raw) - 1, n + 1)]) / 3 for n in range(len(raw))]
        step = BEAT_HOP / BEAT_RATE
        mean = sum(envelope) / len(envelope)
        centred = [value - mean for value in envelope]
        lags = range(max(1, int(60 / bpm_max / step)), int(60 / bpm_min / step) + 2)
        correlation = {lag: sum(a * b for a, b in zip(centred, centred[lag:])) / (len(centred) - lag) for lag in lags}
        coarse = 60 / (max(correlation, key=correlation.get) * step)
        # +-1.2 % covers the one-step lag resolution; half and double are tried too, as the old script searched every tempo.
        candidates = [coarse * octave * (1 + k / 1000) for octave in (0.5, 1, 2) for k in range(-12, 13)]
        inside = [bpm for bpm in candidates if bpm_min <= bpm <= bpm_max] or [min(bpm_max, max(bpm_min, coarse))]
        bpm = max((_fold(envelope, 60 / bpm / step)[1], bpm) for bpm in inside)[1]
        for _ in range(2):  # finer steps around the best candidate
            width = 0.0015 if _ == 0 else 0.0002
            scored = [(_fold(envelope, 60 / b / step)[1], b) for b in (bpm * (1 + width * k / 5) for k in range(-5, 6))]
            bpm = max(scored)[1]
        period = 60 / bpm / step
        phase, score = _fold(envelope, period)
        thirds = [_fold(envelope, period, len(envelope) * k // 3, len(envelope) * (k + 1) // 3)[1] for k in range(3)]
        beat = 60 / bpm
        # Step k's window starts at k * 5 ms and an attack enters it at its far end: without this shift every beat read
        # 33 ms early on synthetic kicks and noise hits (measured). Wrapped so the first beat is the earliest one.
        first = start + (phase * step + (BEAT_WINDOW - BEAT_HOP) / BEAT_RATE) % beat
        beats = [round(first + k * beat, 3) for k in range(int((covered_end - first) / beat) + 1)]
        result = {"kind": "beat_grid", "path": str(path), "start": start, "end": round(covered_end, 3), "bpm": round(bpm, 3),
                  "beat_seconds": round(beat, 5), "first_beat": round(first, 3), "beat_count": len(beats),
                  "beats": beats[:MAX_BEATS], "beats_truncated": len(beats) > MAX_BEATS,
                  "score": round(score, 4), "baseline": round(mean, 4), "thirds": [round(value, 4) for value in thirds],
                  "alternatives": {"half": round(_fold(envelope, period * 2)[1], 4), "chosen": round(score, 4),
                                   "double": round(_fold(envelope, period / 2)[1], 4)},
                  "notes": "score is the mean onset strength (0-1) on the best phase of the grid; baseline is the mean over "
                           "all steps. Picking the best phase lifts score above baseline even for random sound, more on short "
                           "ranges (random pulses: 2.4x on 10 s, 1.2x on 10 min), so judge a grid by thirds that agree and "
                           "by alternatives. A third far below the others suggests a tempo change there; a double score close "
                           "to the chosen one suggests the double tempo."}
        if energy:
            result["bars"], result["shifts"] = _bar_energy(pcm, start, covered_end, first, beat)
        return result
    params = dict(start=start, end=end, bpm_min=bpm_min, bpm_max=bpm_max)
    # Keep default keys for aligned streams with known duration. Old energy and uncertain timing entries need remeasurement.
    if energy or audio_lead or video_lead or audio.get("duration") is None:
        params["shape"] = 2
    if energy:
        params["energy"] = True
    result = _cached(cache, _key(path, "beat_grid", **params), build)
    if snap:
        result["snapped"] = [_snap(at, result["first_beat"], result["beat_seconds"]) for at in snap]
    return result


def _snap(at, first, beat):
    index = round((at - first) / beat)
    nearest = first + index * beat
    return {"time": at, "beat": round(nearest, 3), "beat_index": index, "offset": round(at - nearest, 3)}


COMPARE_SIZE = (480, 270)
SHOWINFO_FRAME = re.compile(r"Parsed_showinfo_\d+ @ \w+\] n:\s*(\d+) pts:\s*-?\d+ pts_time:(-?[\d.]+)")
SSIM_FRAME = re.compile(r"n:(\d+) .*?All:(-?[\d.]+)")


def _compare_reference(reference, reference_time, meta, target):
    """Extract the frame of `reference` closest in PTS to `reference_time` as a 480x270 gray PGM, and return its observed time."""
    width, height = COMPARE_SIZE
    size = width * height
    fps = next(stream for stream in meta["streams"] if stream["type"] == "video").get("fps") or 30
    pad = min(2.0, max(0.05, 2.0 / fps))
    begin = max(0.0, reference_time - pad)
    stop = min(meta["duration"], reference_time + pad)
    chain = f"scale={width}:{height},format=gray,showinfo"
    done = _run([_tool("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "info", "-ss", f"{begin:.6f}",
                 "-t", f"{stop - begin:.6f}", "-i", str(reference), "-map", "0:v:0", "-vf", chain,
                 "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", "gray", "-"], 120)   # no picture repeated to hold a constant rate
    shown = [(int(index), float(value)) for index, value in SHOWINFO_FRAME.findall(done.stderr.decode("utf-8", "replace"))]
    if not shown:
        done = _run([_tool("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "info", "-ss", f"{begin:.6f}",
                     "-i", str(reference), "-map", "0:v:0", "-frames:v", "1", "-vf", chain,
                     "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", "gray", "-"], 120)
        shown = [(int(index), float(value)) for index, value in SHOWINFO_FRAME.findall(done.stderr.decode("utf-8", "replace"))]
    if not shown:
        raise ToolError("No reference frame was decoded near that time")
    if [index for index, _ in shown] != list(range(len(shown))) or len(done.stdout) != len(shown) * size:
        raise ToolError(f"Reference frame decode mismatch: showinfo reported {len(shown)} frame(s) for {len(done.stdout) // size} picture(s)")
    best = min(range(len(shown)), key=lambda k: abs((begin + shown[k][1]) - reference_time))
    target.write_bytes(f"P5\n{width} {height}\n255\n".encode("ascii") + done.stdout[best * size:(best + 1) * size])
    return round(begin + shown[best][1], 3) + 0.0


def compare(path, cache, time, reference, reference_time, search=0.5):
    """Which frame of `path` near `time` shows the frame of `reference` closest to `reference_time`: SSIM (480x270, luma) of
    every frame of path in [time - search, time + search] against that one frame."""
    _media_time(reference, cache, reference_time)
    meta = info(path, cache)
    _need_video(meta)
    begin = max(0.0, time - search)
    stop = min(meta["duration"], time + search)
    if stop <= begin:
        raise ToolError("time is outside the media")
    ref_meta = info(reference, cache)
    still = ref_meta["duration"] is None  # a PNG or JPEG: used as it is

    def build(base):
        width, height = COMPARE_SIZE
        ref_pgm = None if still else Path(f"{base}.pgm")
        try:
            ref_observed = 0.0 if still else _compare_reference(reference, reference_time, ref_meta, ref_pgm)
            image = reference if still else ref_pgm
            # setpts=N gives [a] monotonic non-negative PTS after showinfo logs real pts_time, so framesync pairs every frame 1:1 with [b].
            graph = (f"[0:v:0]scale={width}:{height},format=gray,showinfo,setpts=N[a];"
                     f"[1:v:0]trim=end_frame=1,scale={width}:{height},format=gray,setpts=0[b];"
                     "[a][b]ssim=stats_file=-:eof_action=repeat")
            done = _run([_tool("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "info", "-ss", f"{begin:.6f}", "-t", f"{stop - begin:.6f}",
                         "-i", str(path), "-i", str(image), "-filter_complex", graph, "-f", "null", "-"], 300)
        finally:
            if ref_pgm is not None:
                ref_pgm.unlink(missing_ok=True)
        shown = [(int(index), float(value)) for index, value in SHOWINFO_FRAME.findall(done.stderr.decode("utf-8", "replace"))]
        stdout_lines = [line for line in done.stdout.decode("utf-8", "replace").splitlines() if line.strip()]
        parsed = [SSIM_FRAME.search(line) for line in stdout_lines]
        scored = [(int(match.group(1)), float(match.group(2))) for match in parsed if match is not None]
        if not shown and not stdout_lines:
            raise ToolError("No frame was compared; check the times")
        if (len(shown) != len(scored) or len(scored) != len(stdout_lines)
                or [index for index, _ in shown] != list(range(len(shown)))
                or [index for index, _ in scored] != list(range(1, len(scored) + 1))):
            raise ToolError(f"Frame timing mismatch while comparing: showinfo reported {len(shown)} frame(s) and ssim scored {len(scored)}")
        frames = [{"time": round(begin + pts, 3) + 0.0, "ssim": round(score, 4)} for (_, pts), (_, score) in zip(shown, scored)]
        best = max(range(len(frames)), key=lambda k: frames[k]["ssim"])
        # Margin over the best frame at least two frames away: a near-tie means the match does not single out one frame.
        others = [frame["ssim"] for k, frame in enumerate(frames) if abs(k - best) >= 2]
        margin = round(frames[best]["ssim"] - max(others), 4) if others else None
        return {"kind": "compare", "path": str(path), "reference": str(reference), "reference_time": reference_time,
                "reference_observed_time": ref_observed,
                "time": time, "best_time": frames[best]["time"], "best_ssim": frames[best]["ssim"],
                "offset": round(frames[best]["time"] - time, 3), "margin": margin, "weak": margin is None or margin < 0.03,
                "frames": frames,
                "notes": "offset = best_time - time. reference_observed_time is the decoded reference frame time. "
                         "weak is true when another frame two or more frames away scores within 0.03 "
                         "(static or repetitive shots): the match is then weak evidence."}
    signature = [str(reference), Path(reference).stat().st_size, Path(reference).stat().st_mtime_ns]
    return _cached(cache, _key(path, "compare", time=time, reference=signature, reference_time=reference_time, search=search, shape=2), build)


# [Parsed_blackdetect_N @ ..] [info] black_start:.. : N is the detector's place in the chain.
BLACK = re.compile(r"Parsed_blackdetect_(\d+) @ \w+\][^\n]*?black_start:\s*(\S+)\s+black_end:\s*(\S+)\s+black_duration:\s*(\S+)")
LOUDNESS = re.compile(r"Summary:.*?\bI:\s+(-?[\d.]+|-inf) LUFS.*?\bPeak:\s+(-?[\d.]+|-inf) dBFS", re.S)
ERROR_LINE = re.compile(r"\[(?:error|fatal)\]")
# [Parsed_scdet_N @ ..] [info] lavfi.scd.score: 18.109, lavfi.scd.time: 2
SCENE = re.compile(r"Parsed_scdet_\d+ @ \w+\][^\n]*?lavfi\.scd\.score:\s*([\d.]+),\s*lavfi\.scd\.time:\s*(\S+)")
# scdet's score is the mean frame difference in percent. A testsrc-to-fractal cut scored 18; game-footage cuts between similar
# shots score lower, so detection is permissive and only changes near an expected cut are considered.
CUT_THRESHOLD = 6
MAX_BLACK_LISTED = 200


def _outside(intervals, allowed):
    """The parts of intervals not covered by the allowed [start, end] ranges (a planned fade to black, a black title card)."""
    if any(span["end"] <= span["start"] for span in allowed):
        raise ToolError("allowed_black ranges need end greater than start")   # an inverted range doubles the pieces at every pass
    left = []
    for item in intervals:
        pieces = [(item["start"], item["end"])]
        for span in allowed:
            pieces = [part for a, b in pieces for part in ((a, min(b, span["start"])), (max(a, span["end"]), b)) if part[1] - part[0] > 1e-6]
        left += [{"start": round(a, 6), "end": round(b, 6), "duration": round(b - a, 6)} for a, b in pieces]
    return left


def _expect_problems(expect, result, scene_changes=(), frames=(), unexpected=()):
    """The expectation's problems, each {code, severity: problem, message, value?, limit?, unit?, start?}: the message is the
    text render_check has always reported; the other keys are the measured numbers (never parsed back out of the text)."""
    problems = []

    def fail(code, message, **fields):
        problems.append({"code": code, "severity": "problem", "message": message, **{k: v for k, v in fields.items() if v is not None}})

    fps = result["fps"] or 0
    seconds = result["decoded_seconds"] if result["decoded_seconds"] is not None else result["container_duration"]
    if "width" in expect and result["width"] != expect["width"]:
        fail("width_mismatch", f"width is {result['width']}, expected {expect['width']}", value=result["width"], limit=expect["width"], unit="px")
    if "height" in expect and result["height"] != expect["height"]:
        fail("height_mismatch", f"height is {result['height']}, expected {expect['height']}", value=result["height"], limit=expect["height"], unit="px")
    if "fps" in expect and (not fps or abs(fps - expect["fps"]) > 0.01):
        fail("rate_mismatch", f"frame rate is {fps}, expected {expect['fps']}", value=fps or None, limit=expect["fps"], unit="fps")
    if "duration" in expect and (seconds is None or abs(seconds - expect["duration"]) > max(0.1, 2 / fps if fps else 0)):
        fail("duration_mismatch", f"duration is {seconds}, expected {expect['duration']}", value=seconds, limit=expect["duration"], unit="s")
    if unexpected:   # every fragment, not only the listed ones
        first, last = unexpected[0], unexpected[-1]
        fail("black_outside_allowed", f"{len(unexpected)} black interval(s) outside allowed_black, first {first['start']}-{first['end']} s"
             + (f", last {last['start']}-{last['end']} s" if len(unexpected) > 1 else ""), value=len(unexpected), unit="intervals",
             start=first["start"], end=first["end"])
    if "max_black_seconds" in expect and (result["black_seconds"] or 0) > expect["max_black_seconds"]:
        fail("black_too_long", f"black for {result['black_seconds']} s, more than the allowed {expect['max_black_seconds']} s",
             value=result["black_seconds"], limit=expect["max_black_seconds"], unit="s")
    lufs, peak = result["integrated_lufs"], result["true_peak_dbfs"]
    if "lufs_min" in expect and (lufs is None or lufs < expect["lufs_min"]):
        fail("loudness_below", f"integrated loudness is {lufs} LUFS, below {expect['lufs_min']}", value=lufs, limit=expect["lufs_min"], unit="LUFS")
    if "lufs_max" in expect and (lufs is None or lufs > expect["lufs_max"]):
        fail("loudness_above", f"integrated loudness is {lufs} LUFS, above {expect['lufs_max']}", value=lufs, limit=expect["lufs_max"], unit="LUFS")
    if "true_peak_max" in expect and (peak is None or peak > expect["true_peak_max"]):
        fail("true_peak_above", f"true peak is {peak} dBFS, above {expect['true_peak_max']}", value=peak, limit=expect["true_peak_max"], unit="dBFS")
    # One frame either way: VEGAS snaps cuts to frames, and scdet reports the first frame of the new shot.
    tolerance = (1 / fps if fps else 0.04) + 0.001
    missing = [at for at in expect.get("cuts", []) if not any(abs(change["time"] - at) <= tolerance for change in scene_changes)]
    if missing:
        fail("cut_missing", f"no hard cut within one frame of {len(missing)} expected time(s): {missing[:10]}", value=len(missing), unit="cuts",
             start=missing[0])
    for check, measured in zip(expect.get("frames", []), frames):
        at = check["time"]
        if "min_luma" in check and measured["luma_mean"] < check["min_luma"]:
            fail("frame_luma_low", f"frame at {at} s has mean luma {measured['luma_mean']}, below {check['min_luma']}",
                 value=measured["luma_mean"], limit=check["min_luma"], unit="luma", start=at)
        if "max_luma" in check and measured["luma_mean"] > check["max_luma"]:
            fail("frame_luma_high", f"frame at {at} s has mean luma {measured['luma_mean']}, above {check['max_luma']}",
                 value=measured["luma_mean"], limit=check["max_luma"], unit="luma", start=at)
        if "max_white_percent" in check and measured["white_percent"] > check["max_white_percent"]:
            fail("frame_white_high", f"frame at {at} s is {measured['white_percent']} % near-white, above {check['max_white_percent']} %",
                 value=measured["white_percent"], limit=check["max_white_percent"], unit="percent", start=at)
    return problems


def _render_check(path, cache, black_min_duration=None, expect=None):
    """One decoding pass over a render: black intervals, decode errors, and with audio EBU R128 loudness and true peak."""
    meta = info(path, cache)
    video = next((stream for stream in meta["streams"] if stream["type"] == "video"), None)
    audio = [stream for stream in meta["streams"] if stream["type"] == "audio"]
    if video is None and not audio:
        raise ToolError("The file has no video or audio stream")
    fps = (video or {}).get("fps")
    expect = expect or {}
    if (expect.get("cuts") or expect.get("frames")) and video is None:
        raise ToolError("expect.cuts and expect.frames need a video stream")
    # Half a frame: every frame lasts at least that long, so a one-frame flash is seen. Zero would report every dark scene.
    minimum = black_min_duration if black_min_duration is not None else (round(0.5 / fps, 6) if fps else 0.01)

    def build(_):
        command = [_tool("ffmpeg"), "-nostdin", "-hide_banner", "-nostats", "-progress", "pipe:1", "-loglevel", "level+info", "-i", str(path)]
        if video is not None:
            # The second detector accepts frames that are 80 % black, so a dark frame under a small overlay still shows.
            command += ["-map", "0:v:0", "-vf", f"blackdetect=d={minimum}:pix_th=0.10,blackdetect=d={minimum}:pic_th=0.80:pix_th=0.10"
                        + (f",scdet=threshold={CUT_THRESHOLD}" if expect.get("cuts") else "")]
        if audio:
            command += ["-map", "0:a:0", "-af", "ebur128=peak=true:framelog=verbose"]
        done = _run([*command, "-f", "null", "-"], 1800)
        log = done.stderr.decode("utf-8", "replace")
        progress = done.stdout.decode("utf-8", "replace")
        found = {"0": [], "1": []}
        for index, a, b, c in BLACK.findall(log):
            found.get(index, []).append({"start": float(a), "end": float(b), "duration": float(c)})
        black, mostly = found["0"], found["1"]
        unexpected = _outside(black, expect["allowed_black"]) if "allowed_black" in expect else []
        loud = LOUDNESS.search(log) if audio else None
        number = lambda text: None if text == "-inf" else float(text)
        seconds, frames = re.findall(r"out_time_us=(\d+)", progress), re.findall(r"\bframe=(\d+)", progress)
        decoded = round(int(seconds[-1]) / 1e6, 3) if seconds else None
        decode_errors = len(ERROR_LINE.findall(log))
        reference = next((stream["duration"] for stream in ([video] if video else []) + audio[:1] if stream.get("duration")), None) or meta["duration"]
        tolerance = max(0.25, 4 / fps if fps else 0)
        problems, warnings, findings = [], [], []

        def add(severity, code, message, **fields):
            # The text goes to problems or warnings as it always did; the structured twin keeps the numbers.
            findings.append({"code": code, "severity": severity, "message": message,
                             **{key: value for key, value in fields.items() if value is not None}})
            (problems if severity == "problem" else warnings).append(message)

        end_delta = None
        end_limit = expect.get("max_av_end_delta_seconds", 0.1)
        end_warning = None if "max_av_end_delta_seconds" in expect else 0.04
        if video and audio and all(stream.get(key) is not None for stream in (video, audio[0]) for key in ("start_time", "duration")):
            end_delta = round((audio[0]["start_time"] + audio[0]["duration"]) - (video["start_time"] + video["duration"]), 6)
            message = f"Audio ends {abs(end_delta)} s {'before' if end_delta < 0 else 'after'} video"
            code = "audio_ends_early" if end_delta < 0 else "audio_ends_late"
            if abs(end_delta) > end_limit:
                add("problem", code, f"{message} (limit {end_limit} s)", value=abs(end_delta), limit=end_limit, unit="s")
            elif end_warning is not None and abs(end_delta) > end_warning:
                add("warning", code, f"{message} (warning above {end_warning} s)", value=abs(end_delta), limit=end_warning, unit="s")
        elif "max_av_end_delta_seconds" in expect:
            add("problem", "endpoints_unknown", "Cannot compare endpoints: both video and audio need a start time and duration")
        elif video and audio:
            add("warning", "endpoints_unknown", "Cannot compare audio and video endpoints: missing stream start time or duration")
        if decode_errors:
            add("problem", "decode_errors", f"FFmpeg reported {decode_errors} decoding error line(s); the file may be corrupt or truncated",
                value=decode_errors, unit="lines")
        if reference and decoded is not None and abs(decoded - reference) > tolerance:
            add("problem", "decoded_short", f"Only {decoded} s were decoded but the file declares {reference} s", value=decoded, limit=reference, unit="s")
        if video is not None and fps and minimum > 1 / fps:
            add("warning", "black_min_duration_long", f"black_min_duration {minimum} s is longer than one frame ({round(1 / fps, 4)} s): "
                "shorter black flashes are not reported", value=minimum, limit=round(1 / fps, 4), unit="s")
        if max(len(black), len(mostly), len(unexpected)) > MAX_BLACK_LISTED:
            add("warning", "listing_truncated", f"Only the first {MAX_BLACK_LISTED} intervals are listed; the totals count all of them",
                value=max(len(black), len(mostly), len(unexpected)), limit=MAX_BLACK_LISTED, unit="intervals")
        if len(audio) > 1:
            add("warning", "audio_streams_multiple", f"The file has {len(audio)} audio streams; only the first was measured. "
                "Use cutbridge_audio_levels with audio_stream for the others.", value=len(audio), unit="streams")
        orphans = [item for item in mostly if not any(item["start"] < other["end"] and other["start"] < item["end"] for other in black)]
        if orphans:
            add("warning", "mostly_black", "mostly_black_intervals (at least 80 % of pixels black) can be a dark scene or a missing layer: look at those frames",
                value=len(orphans), unit="intervals", start=orphans[0]["start"], end=orphans[0]["end"])
        result = {"kind": "check", "path": str(path), "container_duration": meta["duration"], "decoded_seconds": decoded,
                  "decoded_frames": int(frames[-1]) if frames else None, "decode_errors": decode_errors,
                  "width": (video or {}).get("width"), "height": (video or {}).get("height"), "fps": fps,
                  "has_video": video is not None, "has_audio": bool(audio), "audio_stream_count": len(audio),
                  "black_intervals": black[:MAX_BLACK_LISTED], "black_intervals_total": len(black),
                  "black_intervals_truncated": len(black) > MAX_BLACK_LISTED,
                  "black_seconds": round(sum(item["duration"] for item in black), 3) if video is not None else None,
                  "mostly_black_intervals": mostly[:MAX_BLACK_LISTED], "mostly_black_intervals_total": len(mostly),
                  "integrated_lufs": number(loud.group(1)) if loud else None, "true_peak_dbfs": number(loud.group(2)) if loud else None,
                  "av_end_delta_seconds": end_delta,
                  "thresholds": {"max_av_end_delta_seconds": end_limit, "warn_av_end_delta_seconds": end_warning,
                                 "black_min_duration": minimum, "pixel_black": 0.10, "picture_black": 0.98, "mostly_black_picture": 0.80}}
        if "allowed_black" in expect:
            result.update(unexpected_black=unexpected[:MAX_BLACK_LISTED], unexpected_black_total=len(unexpected),
                          unexpected_black_truncated=len(unexpected) > MAX_BLACK_LISTED)
        changes = [{"time": float(at), "score": float(score)} for score, at in SCENE.findall(log)]
        frames = frame_stats(path, cache, [check["time"] for check in expect["frames"]])["frames"] if expect.get("frames") else []
        if expect.get("cuts"):
            tolerance = (1 / fps if fps else 0.04) + 0.001
            result["cuts"] = [{"expected": at, "found": next((change for change in changes if abs(change["time"] - at) <= tolerance), None)}
                              for at in expect["cuts"]]
        if frames:
            result["frames"] = [{"time": check["time"], **{key: measured[key] for key in ("luma_mean", "black_percent", "white_percent")}}
                                for check, measured in zip(expect["frames"], frames)]
        if expect:
            expected = _expect_problems(expect, result, changes, frames, unexpected)
            problems += [item["message"] for item in expected]
            findings += expected
        if expect.get("cuts"):   # the scene changes themselves: a quality audit finds the cuts that were not expected
            result.update(scene_changes=[{"time": round(item["time"], 3), "score": item["score"]} for item in changes[:MAX_DETECTED]],
                          scene_changes_total=len(changes))
        return {**result, "problems": problems, "warnings": warnings, "ok": not problems, "findings": findings}
    return _cached(cache, _key(path, "check", shape=6, black_min_duration=minimum, expect=expect or None), build)


def render_check(path, cache, black_min_duration=None, expect=None, structured=False):
    """The check of one render. The reply keeps its shape; structured=True adds `findings` (every problem and warning as
    {code, severity, message, value?, limit?, unit?, start?, end?}) and `scene_changes` (quality.py reads both; the reply does not carry them)."""
    if Path(path) in _CONTENT.get():
        result = _render_check(path, cache, black_min_duration, expect)
    else:
        with content_keys({Path(path): file_sha256(path)}):
            result = _render_check(path, cache, black_min_duration, expect)
    if structured:
        return result
    return {key: value for key, value in result.items() if key not in ("findings", "scene_changes", "scene_changes_total")}


SSIM = re.compile(r"Parsed_ssim_\d+ @ \w+\] SSIM .*?All:([\d.]+)")
PREVIEW_NAME = re.compile(r"preview-[0-9a-f]{12}-\d{2}\.png")


def still_difference(cache, reference, other):
    """SSIM over all planes at 960x540 between two stills, and the change of the frame_stats measurements."""
    def build(_):
        done = _run([_tool("ffmpeg"), "-nostdin", "-hide_banner", "-i", str(reference), "-i", str(other), "-lavfi",
                     "[0:v]scale=960:540[a];[1:v]scale=960:540[b];[a][b]ssim", "-f", "null", "-"], 120)
        found = SSIM.search(done.stderr.decode("utf-8", "replace"))
        if found is None:
            raise ToolError("FFmpeg reported no SSIM for these images")
        before, after = frame_stats(reference, cache, [0])["frames"][0], frame_stats(other, cache, [0])["frames"][0]
        return {"kind": "still_difference", "ssim": round(float(found.group(1)), 4),
                **{f"{key}_change": round(after[key] - before[key], 2) for key in ("luma_mean", "saturation_percent", "sharpness")}}
    return _cached(cache, _key(other, "still_difference", reference=str(reference)), build)


def compare_previews(cache, reference, variants):
    """One row per preset of a preview_effect reply: mean SSIM against the reference shots and mean measurement changes."""
    def own(shot):
        # The connector reports the paths it was given; read only the server's own preview files.
        path = Path(shot["path"])
        if path.parent != cache or not PREVIEW_NAME.fullmatch(path.name):
            raise ToolError(f"Unexpected preview path {path}")
        return path if shot.get("exists") else None
    references = [own(shot) for shot in reference]
    rows = []
    for variant in variants:
        pairs = [(base, own(shot)) for base, shot in zip(references, variant["shots"])]
        measured = [still_difference(cache, base, path) for base, path in pairs if base is not None and path is not None]
        if not measured:
            rows.append({"preset": variant["preset"], "compared_times": 0})
            continue
        mean = lambda key: round(sum(item[key] for item in measured) / len(measured), 4 if key == "ssim" else 2)
        ssim = mean("ssim")
        rows.append({"preset": variant["preset"], "compared_times": len(measured), "ssim": ssim, "strength": round(1 - ssim, 4),
                     "identical": ssim >= 0.9995, **{key: mean(key) for key in ("luma_mean_change", "saturation_percent_change", "sharpness_change")}})
    return {"rows": rows, "notes": "strength is 1 - SSIM against the frames without the effect (0 = no visible change). identical means "
                                   "the preset changed nothing visible at these times, or the snapshot did not show the effect."}


def is_link(metadata):
    """Symlinks and junctions only. Cloud placeholders (OneDrive) and App Execution Aliases are reparse points too, but plain files."""
    if stat.S_ISLNK(metadata.st_mode):
        return True
    if not getattr(metadata, "st_file_attributes", 0) & 0x400:
        return False
    tag = getattr(metadata, "st_reparse_tag", 0)
    return not tag or bool(tag & NAME_SURROGATE)  # an unknown tag is treated as a link, the safe side


def list_media(directory, recursive=False, projects=False, limit=100, offset=0, sort="path", match=None, token=None):
    """Media files (or .veg projects) under a directory without following links, one page at a time (sort path or newest).
    Reports every cap and every skip reason; truncated means the scan stopped at a cap, next_offset that more pages exist.
    token identifies the ordered listing: a later page needs it and is refused when the listing changed in between."""
    if offset and token is None:   # before the scan
        raise ToolError("offset needs the token returned with next_offset: without it a listing that changed "
                        "between pages cannot be detected. Start from offset 0.")
    from .schemas import absolute_path
    try:
        from .schemas import MEDIA_EXTENSIONS
    except ImportError:
        from .bridge import MEDIA_EXTENSIONS
    extensions = frozenset((".veg",)) if projects else MEDIA_EXTENSIONS  # a VEGAS backup is *.veg.bak: suffix .bak
    root = absolute_path(directory, directory=True)
    if is_link(os.lstat(root)):
        raise ToolError("Media directory cannot be a symbolic link or junction")
    media, pending, scanned, reasons, unreadable = [], [root], 0, {}, []
    truncated = None

    def skip(reason, path=None):
        reasons[reason] = reasons.get(reason, 0) + 1
        if path is not None and len(unreadable) < MAX_NAMED_UNREADABLE:
            unreadable.append({"path": str(path), "reason": reason})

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
                        elif (entry.is_file(follow_symlinks=False) and Path(entry.name).suffix.lower() in extensions
                              and (not match or match.casefold() in entry.name.casefold())):
                            if len(media) >= MAX_LISTED_MEDIA:
                                truncated = "media"  # a further media file exists beyond the cap
                                break
                            media.append({"path": entry.path, "bytes": metadata.st_size, "mtime": metadata.st_mtime})
                    except OSError:
                        skip("unreadable_entry", entry.path)
        except OSError:
            skip("unreadable_directory", current)
    media.sort(key=lambda value: value["path"].casefold())
    if sort == "newest":
        media.sort(key=lambda value: -value["mtime"])  # stable: equal times stay in path order
    # offset counts in the order of the matched paths: a page is valid only for the listing that issued its token.
    current = hashlib.sha256("\0".join(item["path"] for item in media).encode("utf-8", "surrogatepass")).hexdigest()[:16]
    if token is not None and token != current:
        raise ToolError("The listing changed since the page that returned this token (a file added, removed, renamed "
                        "or reordered, or other search arguments). Start again from offset 0.")
    page =[{"path": item["path"], "bytes": item["bytes"],
             "modified": datetime.fromtimestamp(item["mtime"], timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
            for item in media[offset:offset + limit]]
    more = offset + limit < len(media)
    return {"directory": str(root), "media": page, "total": len(media), "offset": offset, "next_offset": offset + limit if more else None,
            "token": current, "sort": sort, "truncated": truncated is not None, "truncated_reason": truncated,
            "scanned_entries": min(scanned, MAX_LISTED_ENTRIES), "skipped_entries": sum(reasons.values()), "skipped_reasons": reasons,
            "unreadable": unreadable, "unreadable_count": sum(reasons.get(key, 0) for key in ("unreadable_entry", "unreadable_directory")),
            "limits": {"max_media": MAX_LISTED_MEDIA, "max_entries_scanned": MAX_LISTED_ENTRIES}}


def call(cache, name, arguments):
    if name == "cutbridge_frame_sheet":
        return frame_sheet(cache, [{**item, "path": Path(item["path"])} for item in arguments["items"]],
                           **{key: value for key, value in arguments.items() if key != "items"})
    path = Path(arguments["path"])
    options = {key: value for key, value in arguments.items() if key != "path"}
    if name == "cutbridge_media_info":
        return info(path, cache)
    if name == "cutbridge_extract_frame":
        return frame(path, cache, **options)
    if name == "cutbridge_contact_sheet":
        return contact_sheet(path, cache, **options)
    if name == "cutbridge_check_render":
        return render_check(path, cache, **{key: value for key, value in options.items() if key != "background"})
    if name == "cutbridge_frame_stats":
        return frame_stats(path, cache, **options)
    if name == "cutbridge_loudness":
        return loudness(path, cache, **options)
    if name == "cutbridge_master_audio":
        return master_audio(path, cache, Path(options.pop("output")), **options)
    if name == "cutbridge_detect":
        return detect(path, cache, **options)
    if name == "cutbridge_transcribe":
        return transcribe(path, cache, **options)
    if name == "cutbridge_beat_grid":
        return beat_grid(path, cache, **options)
    if name == "cutbridge_compare":
        return compare(path, cache, reference=Path(options.pop("reference")), **options)
    return audio_levels(path, cache, **options)
