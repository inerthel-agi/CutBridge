"""Evidence packs (art direction, D2): files an evaluator looks at, each frame labelled with its source frame number.

Files only, written to the media cache: nothing is returned inline, and no file path is burned into a picture. Frames are
counted at the file's nominal rate from its first decoded frame, as in profiles and the effects engine, so a finding can cite
the number it reads on screen.
"""

import math
from fractions import Fraction
from pathlib import Path

from . import media, profiles
from .schemas import ToolError

MAX_CLIP_FRAMES = 600
# An evidence clip is small and short: the processor encoder is fast enough; mpeg4 is built into every FFmpeg.
ENCODERS = (("libx264", ["-crf", "23", "-preset", "veryfast"]), ("mpeg4", ["-q:v", "3"]))
SCORE_WIDTH, TRACK_HEIGHT, LOUDNESS_HEIGHT, BEAT_HEIGHT = 1280, 160, 100, 12
THUMBNAILS, THUMB_SIZE = 16, (80, 45)
CUT_SIZE = (64, 36)   # rgb copy of each frame of a cut row: means need no more
SCOPE_WIDTH, SCOPE_HEIGHT = 480, 256   # FFmpeg's scopes plot 8-bit values one row (or column) each
LUMA_MIX = "rr=.2126:rg=.7152:rb=.0722:gr=.2126:gg=.7152:gb=.0722:br=.2126:bg=.7152:bb=.0722"   # BT.709 luma in every channel
MOTION_TOP = 40   # levels of motion at the top of the score's loudness area: fixed, so two scores compare
HEAT_GAIN = 4   # the difference map saturates at 255 / 4 levels: fixed, so two maps compare


def _facts(path, cache):
    meta = media.info(path, cache)
    video = profiles._video(meta)
    rate = profiles.nominal_rate(video)
    return meta, {**video, "lead": profiles.leads(meta)[0]}, rate, media.video_frames(path, cache, video)[0]


def _seek(first, rate, video):
    return profiles.seek(first, rate, video["lead"])


def _frames(first, count, rate):
    """Stamp frames by rank in integer ticks of the exact rate, then keep `count` of them."""
    return f"settb={rate.denominator}/{rate.numerator},setpts=N,trim=end_frame={count}"


def _number(first, size, step=1):
    """The source frame number burned at the bottom left."""
    if not media.FONT.is_file():
        raise ToolError(f"The font {media.FONT} is missing, so frame numbers cannot be burned; nothing was written.")
    index = "n" if step == 1 else f"floor(n*{step})"
    return (f"drawtext=fontfile='{media._filter_path(media.FONT)}':text='%{{eif\\:{index}+{first}\\:d}}':x=3:y=h-th-3:fontsize={size}:"
            "fontcolor=yellow:box=1:boxcolor=black@0.7")


def _count(path):
    done = media._run([media._tool("ffprobe"), "-v", "error", "-count_frames", "-select_streams", "v:0", "-show_entries",
                       "stream=nb_read_frames", "-of", "csv=p=0", str(path)], 120)
    return int(done.stdout.decode().strip() or 0)


def _inside(first, count, total):
    if first < 0 or first + count > total:
        raise ToolError(f"Frames {first} to {first + count - 1} are not all inside the file (frames 0 to {total - 1}).")


def _cell_height(video, width, crop=None):
    """Even display height for `width` pixels matching the (possibly cropped) display shape."""
    dar = Fraction(video["dar"].replace(":", "/")) if video.get("dar") else Fraction(video["width"], video["height"])
    if crop:
        dar *= Fraction(str(crop["width"])) / Fraction(str(crop["height"]))
    return max(2, min(width * 3, round(width / dar / 2) * 2))


def clip(path, cache, start_frame, frames, width=480, audio=False, crop=None, fps=None, beside=None, speed=1):
    """Sample both pictures at the same elapsed times. Slow playback changes only the output clock."""
    meta, video, rate, total = _facts(path, cache)
    if frames > MAX_CLIP_FRAMES:
        raise ToolError(f"An evidence clip holds at most {MAX_CLIP_FRAMES} frames.")
    if fps is not None and not 1 <= fps <= rate:
        raise ToolError(f"Review fps must be at least 1 and at most the source rate ({rate} fps).")
    review_rate = Fraction(fps) if fps is not None else rate
    output_rate = review_rate * Fraction(speed)
    rate_text = f"{output_rate.numerator}/{output_rate.denominator}"
    step = rate / review_rate
    _inside(start_frame, math.ceil(frames * step), total)
    with_audio = audio and any(stream["type"] == "audio" for stream in meta["streams"])
    key_options = {}
    if speed != 1:
        key_options["speed"] = speed
    if beside:
        other, first = Path(beside["path"]), beside["start_frame"]
        try:
            _, right, right_rate, right_total = _facts(other, cache)
            right_step = right_rate / review_rate
            _inside(first, math.ceil(frames * right_step), right_total)
        except ToolError as error:
            raise ToolError(f"beside: {error}") from error
        key_options["beside"] = media._key(other, "beside", start=first)
    if beside or speed != 1:
        width -= width % 2

    def build(base):
        out = base.with_suffix(".mp4")
        inputs = [*_seek(start_frame, rate, video), "-i", str(path)]
        # Pick the source frame on screen at each output time before scaling. Keep the ratio exact for NTSC rates.
        select = f"select='eq(n,floor(selected_n*{step}))'," if step != 1 else ""
        region = _region(crop)
        scale = f"scale={width}:-2"
        size = max(12, width // 30)
        if beside:
            inputs += [*_seek(first, right_rate, right), "-i", str(other)]
            # Equal cells at the primary display shape, including sources with non-square pixels.
            height = _cell_height(video, width)
            scale = f"{media._fit(width, height)},pad={width}:{height}:(ow-iw)/2:(oh-ih)/2"
        picture = f"{region}{scale}"
        chain = f"[0:v:0]{select}{_frames(start_frame, frames, output_rate)},{picture},{_number(start_frame, size, step)},format=yuv420p"
        if beside:
            # Round each right frame's arrival up to the first review tick on or after it, including repeated frames.
            chain += (f"[left];[1:v:0]settb={1 / right_rate},setpts=N,fps={review_rate}:round=up,"
                      f"{_frames(first, frames, output_rate)},{picture},{_number(first, size, right_step)},format=yuv420p[right];"
                      "[left][right]hstack=shortest=1")
        chain += "[v]"
        # The sound keeps its place against the picture, a later start included.
        sound = (["-map", "0:a:0", *profiles.sound_filter(profiles.sound_offset(start_frame, rate, video["lead"])), "-c:a", "aac",
                  "-b:a", "128k"] if with_audio else ["-an"])
        errors = []
        for encoder, options in ENCODERS:
            try:
                media._run([media._tool("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error", "-y", *inputs,
                            "-filter_complex", chain, "-map", "[v]", *sound, "-c:v", encoder, *options, "-fps_mode", "cfr",
                            "-r", rate_text, "-t", f"{float(frames / output_rate):.6f}", "-movflags", "+faststart",
                            str(out)], 300)
                break
            except ToolError as error:
                errors.append(f"{encoder}: {error}")
                out.unlink(missing_ok=True)
        else:
            raise ToolError("No encoder worked: " + " | ".join(errors))
        if _count(out) != frames:
            raise ToolError(f"The evidence clip does not hold {frames} frames; the file's timestamps are not regular enough.")
        w, h = media._size(out)
        return {"kind": "video", "path": str(out), "width": w, "height": h, "bytes": out.stat().st_size, "start_frame": start_frame,
                "frames": frames, "rate": rate_text, "audio": with_audio,
                **({"source_rate": f"{rate.numerator}/{rate.denominator}"} if fps is not None or speed != 1 else {}),
                **({"speed": speed} if speed != 1 else {}),
                **({"beside": {**beside, "source_rate": f"{right_rate.numerator}/{right_rate.denominator}"}} if beside else {}),
                "labels": ("each side" if beside else "each frame") + " shows its source frame number at the bottom left"}
    # seek=2: the sound of a clip from frame 0 of a picture starting after its sound now starts with the picture.
    # sync=2 (clips with sound only): a sound that starts after the picture keeps its delay.
    start = float(video["lead"] + start_frame / rate)
    return media._cached(cache, media._key(path, "evidence_clip", start=start_frame, frames=frames, width=width, audio=with_audio, crop=crop, seek=2,
                                           **({"sync": 2} if with_audio else {}), **({"fps": fps} if fps is not None else {}), **key_options), build,
                         evidence=(path, "clip", start, start + float(frames / review_rate)))


def _cut_measures(data, index):
    """Mean luma of each frame of a row (0-255, as frame_stats) and, between the frame before the cut and the cut frame (`index`),
    the luma change and the mean absolute RGB difference: two takes of one shot differ little, a flash changes and comes back."""
    size = CUT_SIZE[0] * CUT_SIZE[1] * 3
    frames = [data[at:at + size] for at in range(0, len(data), size)]
    luma = [media._picture_stats(frame, *CUT_SIZE)["luma_mean"] for frame in frames]
    if not index:
        return {"luma": luma}
    before, after = frames[index - 1], frames[index]
    return {"luma": luma, "step": {"luma": round(luma[index] - luma[index - 1], 1),
                                   "rgb": round(sum(abs(a - b) for a, b in zip(before, after)) / size, 1)}}


def cut_rows(path, cache, cuts, around=2, tile_width=192, music=None):
    """One row per cut: the 2 * around + 1 frames around it (moved inside the file near its edges), each labelled and measured;
    with `music`, how far the cut lands from its nearest beat."""
    meta, video, rate, total = _facts(path, cache)
    count = 2 * around + 1
    if total < count:
        raise ToolError(f"The file has fewer than {count} frames.")
    rows = []
    for cut in cuts:
        _inside(cut, 1, total)
        rows.append({"cut": cut, "first_frame": min(max(0, cut - around), total - count), "frames": count})

    def build(base):
        out = base.with_suffix(".jpg")
        command, branches, small = [media._tool("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error", "-y"], [], []
        for index, row in enumerate(rows):
            command += [*_seek(row["first_frame"], rate, video), "-i", str(path)]
            branches.append(f"[{index}:v:0]{_frames(row['first_frame'], count, rate)},split[p{index}][q{index}];"
                            f"[p{index}]{media._width(tile_width)},{_number(row['first_frame'], 14)},tile={count}x1[r{index}];"
                            f"[q{index}]scale={CUT_SIZE[0]}:{CUT_SIZE[1]},format=rgb24[m{index}]")
            small.append(base.with_suffix(f".{index}.rgb"))
        stack = "" if len(rows) == 1 else ";" + "".join(f"[r{index}]" for index in range(len(rows))) + f"vstack=inputs={len(rows)}[sheet]"
        media._run([*command, "-filter_complex", ";".join(branches) + stack, "-map", "[sheet]" if stack else "[r0]",
                    "-frames:v", "1", "-q:v", "3", str(out),
                    *(part for index, raw in enumerate(small) for part in ("-map", f"[m{index}]", "-fps_mode", "passthrough", "-f", "rawvideo", str(raw)))],
                   300)
        measured = []
        for row, raw in zip(rows, small):
            data = raw.read_bytes()
            if len(data) != count * CUT_SIZE[0] * CUT_SIZE[1] * 3:
                raise ToolError(f"The row of cut {row['cut']} does not hold {count} frames; the file's timestamps are not regular enough.")
            measured.append({**row, **_cut_measures(data, row["cut"] - row["first_frame"])})
        w, h = media._size(out)
        return {"kind": "image", "path": str(out), "width": w, "height": h, "bytes": out.stat().st_size, "rows": measured,
                "rate": f"{rate.numerator}/{rate.denominator}", "order": "one row per cut, frames left to right, each labelled",
                "units": "luma: mean of each frame, 0-255; step: from the frame before the cut to the cut frame, the luma change and the mean "
                         "absolute RGB difference (0-255)"}
    # measures=1: the rows carry luma and step.
    result = media._cached(cache, media._key(path, "evidence_cuts", cuts=list(cuts), around=around, tile_width=tile_width, fit=2, measures=1), build)
    if music:   # the grid has its own cache entry
        try:
            grid = profiles._beats(path, cache, music, meta, *profiles.leads(meta))
        except media.BeatGridTooShort as error:
            grid = None, str(error)
        if len(grid) == 4:
            for row in result["rows"]:
                offset = profiles.beat_offset(row["cut"], rate, grid)
                if offset is not None:
                    row["beat_offset_ms"] = round(float(offset) * 1000, 1)
        else:
            result["beats_absent"] = grid[1]
    return result


def _reads_as(path, video):
    """(scale filter reading the file's YUV as RGB, how): with the file's own matrix tag, else the usual one for its size, since
    FFmpeg reads an untagged HD file as BT.601 and shifts its colours."""
    from .fx import _probe
    space = _probe(path)[0].get("color_space")
    if space:
        return "scale", {"value": space, "source": "file"}
    assumed = "bt709" if max(video["width"], video["height"]) >= 1280 else "smpte170m"
    return f"scale=in_color_matrix={assumed}", {"value": assumed, "source": "assumed"}


def _region(crop):
    return f"crop=iw*{crop['width']}:ih*{crop['height']}:iw*{crop['x']}:ih*{crop['y']}," if crop else ""


def scopes(path, cache, at, crop=None):
    """One row per frame: the picture, its luma waveform, its vectorscope and its RGB parade."""
    _, video, rate, total = _facts(path, cache)
    for frame in at:
        _inside(frame, 1, total)
    rgb, matrix = _reads_as(path, video)
    width, height = SCOPE_WIDTH, SCOPE_HEIGHT

    def build(base):
        out = base.with_suffix(".png")
        command, rows = [media._tool("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error", "-y"], []
        wave = "waveform=mode=column:intensity=0.12:graticule=green:flags=numbers+dots:opacity=0.6"
        for index, frame in enumerate(at):
            command += [*_seek(frame, rate, video), "-i", str(path)]
            rows.append(f"[{index}:v:0]{_frames(frame, 1, rate)},{_region(crop)}split=4[p{index}][w{index}][v{index}][r{index}];"
                        f"[p{index}]{media._fit(width, height)},{rgb},format=rgb24,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=0x181818,"
                        f"{_number(frame, 16)}[a{index}];"
                        # Luma and chroma are plotted as stored: no matrix applies to them.
                        f"[w{index}]scale={width}:{height},format=yuv444p,{wave}:display=overlay:components=1,format=rgb24,setsar=1[b{index}];"
                        f"[v{index}]scale={width}:{height},format=yuv444p,vectorscope=mode=color4:intensity=0.03:graticule=green:flags=name:opacity=0.8,"
                        f"scale=in_color_matrix=bt709,format=rgb24,setsar=1[c{index}];"
                        f"[r{index}]scale={width // 3}:{height},{rgb},format=gbrp,{wave}:display=parade:components=7,format=rgb24,setsar=1[d{index}];"
                        f"[a{index}][b{index}][c{index}][d{index}]hstack=inputs=4[s{index}]")
        stack = "" if len(at) == 1 else ";" + "".join(f"[s{index}]" for index in range(len(at))) + f"vstack=inputs={len(at)}[sheet]"
        media._run([*command, "-filter_complex", ";".join(rows) + stack, "-map", "[sheet]" if stack else "[s0]", "-frames:v", "1", str(out)], 300)
        w, h = media._size(out)
        return {"kind": "image", "path": str(out), "width": w, "height": h, "bytes": out.stat().st_size, "frames": list(at),
                "rate": f"{rate.numerator}/{rate.denominator}", "matrix": matrix,
                "layout": "one row per frame, left to right: the picture; luma waveform (stored values, 16 is black and 235 white in limited range); "
                          "vectorscope (boxes: the primaries at 75 and 100 %); red, green and blue parade (RGB, 0 to 255)"}
    return media._cached(cache, media._key(path, "evidence_scopes", at=list(at), crop=crop), build)


def difference(path, cache, frame, beside, width=480, crop=None):
    """One frame beside another, and a map of where they differ, with SSIM and PSNR over the whole picture."""
    from .fx import STAT
    _, video, rate, total = _facts(path, cache)
    _inside(frame, 1, total)
    other, first = Path(beside["path"]), beside["start_frame"]
    try:
        _, right, right_rate, right_total = _facts(other, cache)
        _inside(first, 1, right_total)
    except ToolError as error:
        raise ToolError(f"beside: {error}") from error
    (left_rgb, left_matrix), (right_rgb, right_matrix) = _reads_as(path, video), _reads_as(other, right)
    width -= width % 2
    height = _cell_height(video, width, crop)

    gain = f"'min(255,val*{HEAT_GAIN})'"

    def build(base):
        out = base.with_suffix(".png")
        stats = {name: base.with_suffix(f".{name}.txt") for name in ("ssim", "psnr")}
        fit = f"{media._fit(width, height)},pad={width}:{height}:(ow-iw)/2:(oh-ih)/2"
        size = max(12, width // 30)
        graph = (f"[0:v:0]{_frames(frame, 1, rate)},{_region(crop)}{fit},{left_rgb},format=gbrp,split=4[a][a1][a2][a3];"
                 f"[1:v:0]{_frames(first, 1, rate)},{_region(crop)}{fit},{right_rgb},format=gbrp,split=4[b][b1][b2][b3];"
                 # In RGB throughout: a grey or YUV step here bends the values the colours stand for (measured).
                 f"[a1][b1]blend=all_mode=difference,colorchannelmixer={LUMA_MIX},"
                 f"lutrgb=r={gain}:g={gain}:b={gain},pseudocolor=preset=turbo[h];"
                 # The statistics are written beside the picture under bare names: a Windows path would need escaping in a filter.
                 f"[a2][b2]ssim=stats_file={stats['ssim'].name},nullsink;[a3][b3]psnr=stats_file={stats['psnr'].name},nullsink;"
                 f"[a]{_number(frame, size)}[an];[b]{_number(first, size)}[bn];[an][bn][h]hstack=inputs=3[sheet]")
        media._run([media._tool("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error", "-y", *_seek(frame, rate, video), "-i", str(path),
                    *_seek(first, right_rate, right), "-i", str(other), "-filter_complex", graph, "-map", "[sheet]", "-frames:v", "1", str(out)],
                   300, cwd=cache)
        found = {name: STAT.findall(file.read_text("utf-8")) if file.is_file() else [] for name, file in stats.items()}
        if not all(found.values()):
            raise ToolError("The two frames could not be compared; check the frame numbers.")
        ssim, psnr = (float(found[name][0][1]) for name in ("ssim", "psnr"))
        w, h = media._size(out)
        return {"kind": "image", "path": str(out), "width": w, "height": h, "bytes": out.stat().st_size, "frame": frame, "matrix": left_matrix,
                "beside": {**beside, "matrix": right_matrix}, "ssim": round(ssim, 4), **({"psnr_db": round(psnr, 1)} if math.isfinite(psnr) else {}),
                "layout": "left to right: the frame, the frame beside it, their luma difference from dark blue (none) through green to dark red "
                          f"({255 // HEAT_GAIN} levels of 255 or more); the scale is fixed, so two maps compare",
                "units": "ssim: 1 for identical pictures; psnr_db is absent when they are identical"}
    return media._cached(cache, media._key(path, "evidence_diff", frame=frame, width=width, crop=crop,
                                           **({"crop_fit": 2} if crop else {}), beside=media._key(other, "beside", start=first)), build)


def _canvas(measured):
    """The tracks drawn in grey levels on one axis, the picture's own length (frames / rate): loudness bars at the bottom where
    the series has a value, a lighter band along the top where beats were measured and beat ticks inside it, cuts as
    full-height lines. Nothing is drawn past what was measured."""
    width, height = SCORE_WIDTH, TRACK_HEIGHT
    pixels = bytearray([24]) * (width * height)
    total, tracks = measured["frames"], measured["tracks"]
    seconds = total / float(Fraction(measured["rate"]))
    loudness = tracks.get("loudness", {}).get("momentary_lufs", [])
    first_end = tracks.get("loudness", {}).get("first_end_seconds", 0.5)
    for x in range(width):
        at = x / width * seconds   # value k covers the 400 ms ending at first_end + k * 0.5 s
        index = math.ceil((at - first_end) / 0.5)
        bar = round((loudness[index] + 70) / 70 * LOUDNESS_HEIGHT) if 0 <= index < len(loudness) else 0
        for y in range(height - bar, height):
            pixels[y * width + x] = 96
    grid = measured["measures"]["cut_to_beat"]
    if "bpm" in grid:
        beat, first = 60 / grid["bpm"], grid["first_beat"]
        low, high = max(0.0, grid["covered"][0]), min(seconds, grid["covered"][1])
        for x in range(round(low / seconds * (width - 1)), round(high / seconds * (width - 1)) + 1 if high > low else 0):
            for y in range(BEAT_HEIGHT):
                pixels[y * width + x] = 40
        at = first + math.ceil((low - first) / beat) * beat
        while at <= high:
            x = min(width - 1, round(at / seconds * (width - 1)))
            for y in range(BEAT_HEIGHT):
                pixels[y * width + x] = 160
            at += beat
    motion = tracks.get("picture", {}).get("motion", [])
    for x in range(width):
        index = int(x / width * seconds / 0.5)
        if index < len(motion) and motion[index] is not None:
            y = height - 2 - round(min(motion[index], MOTION_TOP) / MOTION_TOP * (LOUDNESS_HEIGHT - 2))
            pixels[y * width + x] = pixels[(y + 1) * width + x] = 208
    for cut in tracks["cuts"]:
        x = min(width - 1, round(cut / total * (width - 1)))
        for y in range(height):
            pixels[y * width + x] = 255
    return bytes(pixels)


def score(path, cache, threshold=None, music=None, picture=False):
    """The profile over time (cuts, beats, momentary loudness and, with `picture`, motion) above thumbnails of shots, each
    labelled with its frame."""
    meta, video, rate, total = _facts(path, cache)
    measured = profiles.profile(path, cache, threshold, music, picture=picture)
    cuts = measured["tracks"]["cuts"]
    bounds = [0, *cuts, measured["frames"]]
    shots = list(zip(bounds, bounds[1:]))
    picked = shots if len(shots) <= THUMBNAILS else [shots[round(k * (len(shots) - 1) / (THUMBNAILS - 1))] for k in range(THUMBNAILS)]
    middles = [(start + end - 1) // 2 for start, end in picked]
    tile_w, tile_h = THUMB_SIZE

    def build(base):
        out, canvas = base.with_suffix(".png"), base.with_suffix(".gray")
        canvas.write_bytes(_canvas(measured))
        command = [media._tool("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                   "-f", "rawvideo", "-pix_fmt", "gray", "-s", f"{SCORE_WIDTH}x{TRACK_HEIGHT}", "-i", str(canvas)]
        branches = []
        for index, middle in enumerate(middles, 1):
            command += [*_seek(middle, rate, video), "-i", str(path)]
            branches.append(f"[{index}:v:0]{_frames(middle, 1, rate)},{media._fit(tile_w, tile_h)},"
                            f"pad={tile_w}:{tile_h}:(ow-iw)/2:(oh-ih)/2,{_number(middle, 10)},format=rgb24[s{index}]")
        row = "".join(f"[s{index}]" for index in range(1, len(middles) + 1))
        joined = f"{row}hstack=inputs={len(middles)}," if len(middles) > 1 else f"{row}"
        # RGB, not 4:2:0: the 45-pixel row of thumbnails has an odd height.
        graph = ";".join(branches) + f";{joined}pad={SCORE_WIDTH}:{tile_h}:0:0:color=0x181818[thumbs];[0:v]format=rgb24[tracks];" \
                                     "[tracks][thumbs]vstack[score]"
        media._run([*command, "-filter_complex", graph, "-map", "[score]", "-frames:v", "1", str(out)], 300)
        w, h = media._size(out)
        return {"kind": "image", "path": str(out), "width": w, "height": h, "bytes": out.stat().st_size,
                "thumbnail_frames": middles, "rate": measured["rate"],
                "layout": "top: the picture's length from left to right; cuts as white lines over the whole height; along the top edge, a "
                          "lighter band where beats were measured and grey ticks for the beats inside it; momentary loudness as bars from "
                          "-70 LUFS (empty) to 0 LUFS where it was measured; "
                          + (f"motion as a light line over the bars, 0 to {MOTION_TOP} levels or more; " if picture else "")
                          + "bottom: the middle frame of shots, labelled with its frame number"}
    # shape=2: one time axis (the picture's frames), beats and loudness drawn only where measured. shape=3: decoded frames.
    # shape=4: the file's own beats read over the sound's interval (profiles shape=4).
    # shape=5: only draw beats over decoded audio (profiles shape=5).
    key = media._key(path, "evidence_score", threshold=threshold, music=profiles._music_key(music), width=SCORE_WIDTH, shape=5,
                     **({"picture": 1} if picture else {}))
    return media._cached(cache, key, build)


def call(cache, arguments):
    kind, path = arguments["kind"], Path(arguments["path"])
    if kind == "clip":
        return clip(path, cache, arguments["start_frame"], arguments["frames"], arguments.get("width", 480), arguments.get("audio", False),
                    arguments.get("crop"), arguments.get("fps"), arguments.get("beside"), arguments.get("speed", 1))
    if kind == "cuts":
        return cut_rows(path, cache, arguments["cuts"], arguments.get("around", 2), music=arguments.get("music"))
    if kind == "scopes":
        return scopes(path, cache, arguments["at"], arguments.get("crop"))
    if kind == "diff":
        return difference(path, cache, arguments["at"][0], arguments["beside"], arguments.get("width", 480), arguments.get("crop"))
    return score(path, cache, arguments.get("threshold"), arguments.get("music"), arguments.get("picture", False))
