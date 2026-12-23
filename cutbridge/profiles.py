"""Profile of an edit in time: cuts, shot durations, cut-to-beat offsets and momentary loudness (art direction, D1).

Measurements only: no field or word in a profile expresses a verdict. An off-beat cut or a regular rhythm can be a
choice. Frames are counted at the file's nominal rate from its first decoded frame (docs/art-direction.md, Time).
"""

from collections import Counter
import math
import re
import uuid
from fractions import Fraction
from pathlib import Path
from statistics import median

from . import media
from .schemas import ToolError

MOMENTARY = re.compile(r"Parsed_ebur128_\d+ @ \w+\] t:\s*([\d.]+)\s+TARGET:\S+ LUFS\s+M:\s*(-?[\d.]+|-?inf|-?nan)", re.I)
INTEGRATED = re.compile(r"Summary:.*?\bI:\s+(-?[\d.]+|-inf) LUFS", re.S)   # the same pass's summary: the integrated loudness
STEP = Fraction(1, 2)       # seconds between loudness values
WINDOW = Fraction(2, 5)     # seconds of sound in one momentary value
FLOOR = -70.0               # LUFS: the absolute gate; quieter values are reported as this
MEASURES = {"cuts": {"version": 1, "method": "FFmpeg scdet scene changes"},
            # 2: the frame count says where it comes from (frames_source); 3: decoded frames, never packets.
            "shot_durations": {"version": 3},
            # 2: covered gives the seconds the grid was measured over; no beat is read outside it.
            "cut_to_beat": {"version": 2, "method": "signed offset to the nearest beat of a constant-tempo grid"},
            # 2: the series starts at the first full window of the sound, wherever the sound starts; absent when there is none.
            # 3: integrated_lufs, the summary of the same ebur128 pass (the direction compares it with a declared target).
            "loudness": {"version": 3, "method": "EBU R128 momentary (400 ms) every 0.5 s, first audio stream; integrated_lufs from "
                                                 "the same pass", "floor_lufs": FLOOR}}
# Track name -> FFmpeg signalstats value, averaged over the frames of each 0.5 s step.
PICTURE = {"motion": "YDIF", "luma": "YAVG", "luma_low": "YLOW", "luma_high": "YHIGH", "saturation": "SATAVG"}
PICTURE_MEASURE = {"version": 1, "method": "FFmpeg signalstats at 320 pixels wide, full-range values (0 to 255; saturation 0 to 181): motion is the mean "
                                           "luma difference from the previous frame, first frames of shots left out; luma_low and luma_high are the "
                                           "10th and 90th percentiles; palette: the colours of every half second's picture, or of every k-th one when "
                                           "more than 1200 remain (k the smallest that leaves at most 1200)"}
PALETTE_SIZE, PALETTE_FRAMES, PALETTE_COLOURS = (32, 18), 1200, 6
# shape=2: one pass with the scenes and the count; per-frame motion, cuts applied when read; palette thinned after the pass
# shape=3: per-frame luma and the box of the picture (luma_frames, box), for the quality check
PICTURE_SHAPE = 3
BOX = ("x1", "y1", "x2", "y2")   # cropdetect over the whole file: the edges of what is ever brighter than a black bar (line average above 2 of 255)
SAME_COLOUR = 48   # RGB distance under which two groups of pixels count as one colour of the palette


def nominal_rate(video):
    """The nominal rate as the effects engine computes it."""
    return Fraction(video.get("nominal_fps") or video["fps"]).limit_denominator(1001)


def leads(meta):
    """Seconds from the file's start (its earliest stream: where FFmpeg counts an input -ss and its log times from) to the
    first video frame and to the first audio sample. Measured: scdet and ebur128 times count from the file's start, the
    PCM beat_grid reads from the first audio sample."""
    starts = [stream["start_time"] for stream in meta["streams"] if stream.get("start_time") is not None]
    origin = min(starts, default=0.0)

    def lead(kind):
        start = next((stream["start_time"] for stream in meta["streams"] if stream["type"] == kind and stream.get("start_time") is not None), origin)
        return Fraction(str(round(start - origin, 6)))
    return lead("video"), lead("audio")


def seek(first, rate, lead):
    """Input -ss landing on frame `first`: half a frame early (the first frame decoded after it is `first`), plus the picture's
    lead over the file's start, where FFmpeg counts an input -ss from (measured: adding the whole start_time showed frames 15
    later on a 30 fps file whose streams both start at 0.5 s). [] when that falls at or before the file's start."""
    at = (first - Fraction(1, 2)) / rate + lead
    return [] if at <= 0 else ["-ss", f"{float(at):.6f}"]


def sound_offset(first, rate, lead):
    """Seconds of sound to trim and shift by in a range from frame `first` whose picture is stamped from 0: the sample played with
    that frame lands at 0, and a sound that starts later keeps its delay. Half a frame after a seek (it lands half a frame early),
    else the picture's lead. asetpts=PTS-STARTPTS lost a later start (measured: 0.8 s became 0)."""
    at = (first - Fraction(1, 2)) / rate + lead
    return Fraction(first) / rate + lead - max(at, 0)


def sound_filter(shift):
    """-af options applying sound_offset; none when it is 0."""
    return ["-af", f"atrim=start={float(shift):.6f},asetpts=PTS-{float(shift):.6f}/TB"] if shift else []


def _video(meta):
    video = next((stream for stream in meta["streams"] if stream["type"] == "video"), None)
    if video is None or not (video.get("nominal_fps") or video.get("fps")) or not meta.get("duration"):
        raise ToolError("A profile needs a video stream with a known frame rate and duration.")
    if video.get("variable_rate"):
        raise ToolError("The file has a variable frame rate; a profile counts frames, so render it at a constant rate first.")
    return video


def _momentary(path, sound_lead):
    """(first, series): momentary loudness every 0.5 s, value k being the 400 ms ending at (first + k + 1) * 0.5 s from the file's
    start. It starts at the first step whose window lies wholly after the first audio sample: ebur128 times count from the file's
    start, and a window not yet full reads -120.7 (measured), which is no silence. It stops at the first step the log lacks, so
    no later value moves to the wrong time."""
    done = media._run([media._tool("ffmpeg"), "-nostdin", "-hide_banner", "-nostats", "-i", str(path), "-map", "0:a:0",
                       "-af", "ebur128=framelog=info", "-f", "null", "-"], 1800)
    log = done.stderr.decode("utf-8", "replace")
    integrated = INTEGRATED.search(log)
    values = {}
    for at, level in MOMENTARY.findall(log):
        tenth = round(float(at) * 10)     # ebur128 logs every 100 ms
        if tenth % 5 == 0 and tenth:
            number = float(level)
            values[tenth // 5 - 1] = FLOOR if number != number or number < FLOOR else round(number, 1)   # nan or below the gate
    first = max(min(values, default=0), math.ceil((sound_lead + WINDOW) / STEP) - 1)
    series = []
    while first + len(series) in values:
        series.append(values[first + len(series)])
    # The summary's integrated loudness of the whole first audio stream (the same pass, no second decode); absent at -inf.
    value = float(integrated.group(1)) if integrated and integrated.group(1) != "-inf" else None
    return first, series, (round(value, 1) if value is not None and value > FLOOR else None)


def _sound(meta, lead):
    """Seconds of sound from its first sample, `lead` seconds into the file: the stream's own length when ffprobe gives it,
    never past the file's end."""
    audio = next((stream for stream in meta["streams"] if stream["type"] == "audio"), None)
    return min(meta["duration"] - float(lead), audio.get("duration") or meta["duration"]) if audio else 0


def _grid(path, cache, lead, sound):
    """beat_grid over the sound where it lies. Its start and end are file times, as an input -ss counts them, so a sound that
    starts late is neither cut short nor read before it exists; its beats come back in file time."""
    start = float(lead)
    return media.beat_grid(path, cache, start=start, end=start + min(sound, media.MAX_BEAT_SECONDS))


def _beats(path, cache, music, meta, video_lead, audio_lead):
    """(first beat, beat length, covered span, source) in seconds from the first video frame, or (None, reason). A grid needs
    10 s of sound and analyses at most media.MAX_BEAT_SECONDS; a music without sound or unreadable stays an error."""
    if music:
        music_path = Path(music["path"])
        music_meta = media.info(music_path, cache)
        media._need_audio(music_meta)
        lead = leads(music_meta)[1]
        sound = _sound(music_meta, lead)
        if sound < 10:
            return None, f"the music lasts {sound:.1f} s; a beat grid needs at least 10 s"
        grid = _grid(music_path, cache, lead, sound)
        shift = Fraction(music.get("start", 0))   # when the music's 0 s plays in this file
        return (shift + Fraction(grid["first_beat"]), Fraction(grid["beat_seconds"]),
                (shift + lead, shift + Fraction(grid["end"])), "music")
    sound = _sound(meta, audio_lead)
    if sound < 10:
        return None, "no music given and the file has no sound or under 10 s of it"
    if video_lead:
        # A profile with a late picture does not map its own audio grid to video time.
        return None, f"the picture starts {float(video_lead)} s after the sound, so the file's own beats are not placed exactly; pass music"
    grid = _grid(path, cache, audio_lead, sound)   # with the picture first, file time is picture time
    return (Fraction(grid["first_beat"]), Fraction(grid["beat_seconds"]), (audio_lead, Fraction(grid["end"])), "file")


def beat_offset(frame, rate, grid):
    """Seconds from the nearest beat of a grid (_beats) to a frame of the file, positive after the beat; None outside its span."""
    first, beat, (low, high), _ = grid
    at = Fraction(frame) / rate
    return at - (first + round((at - first) / beat) * beat) if low <= at <= high else None


def _spread(values):
    return {"min": min(values), "median": median(values), "max": max(values)} if values else {}


def _palette(pixels):
    """The most common colours of rgb24 pixels, each with its share: groups of 16 levels a channel, near groups joined to the
    largest one. Shares need not add up to 1: rarer colours are left out."""
    groups = {}
    for (red, green, blue), count in Counter(zip(pixels[0::3], pixels[1::3], pixels[2::3])).items():
        group = groups.setdefault((red >> 4, green >> 4, blue >> 4), [0, 0, 0, 0])
        for index, value in enumerate((1, red, green, blue)):
            group[index] += value * count
    left, found = sorted(groups.values(), reverse=True), []
    mean = lambda group: [total / group[0] for total in group[1:]]
    while left and len(found) < PALETTE_COLOURS:
        seed = mean(left[0])
        near, rest = [], []
        for group in left:
            (near if math.dist(seed, mean(group)) <= SAME_COLOUR else rest).append(group)
        left = rest
        total = [sum(column) for column in zip(*near)]
        found.append({"color": "#" + "".join(f"{round(value):02x}" for value in mean(total)), "share": round(total[0] * 3 / len(pixels), 3)})
    return sorted(found, key=lambda item: -item["share"])


def _picture_key(path):
    return media._key(path, "profile_picture", shape=PICTURE_SHAPE)


def _decode(path, base, rate, scenes_duration=None, threshold=None, rgb="scale", fps=0):
    """One decoding pass of the file: the picture measures of every frame, the palette's pictures and, when
    scenes_duration is given, scdet over the file as media.detect runs it. base names this pass's temporary files.
    Returns {picture, scenes, frames}; the caller stores them under their own keys."""
    stats, colours = base.with_suffix(".stats.txt"), base.with_suffix(".rgb")
    sample = max(1, round(rate / 2))   # about two pictures a second; the palette thins them after the pass
    if scenes_duration is None:
        graph = "[0:v:0]split[a][b];"
        loglevel = ["-loglevel", "error"]
    else:
        graph = "[0:v:0]split=3[s][a][b];[s]trim=end=" + f"{float(scenes_duration):.6f}" + f",scdet=threshold={10 if threshold is None else threshold}[sc];"
        loglevel = ["-loglevel", "level+info", "-nostats"]   # scdet reports at info level
    graph += (f"[a]scale=320:-2:out_range=pc,format=yuv420p,signalstats,cropdetect=limit=2:round=2:reset=0,metadata=mode=print:file={stats.name}[c];"
              f"[b]select='not(mod(n,{sample}))',scale={PALETTE_SIZE[0]}:{PALETTE_SIZE[1]},{rgb},format=rgb24[d]")
    command = [media._tool("ffmpeg"), "-nostdin", "-hide_banner", *loglevel, "-y", "-i", str(path), "-filter_complex", graph,
               "-map", "[c]", "-fps_mode", "passthrough", "-f", "null", "-"]
    if scenes_duration is not None:
        command += ["-map", "[sc]", "-f", "null", "-"]
    command += ["-map", "[d]", "-fps_mode", "passthrough", "-f", "rawvideo", colours.name]
    done = media._run(command, 1800, cwd=base.parent)
    names = {f"lavfi.signalstats.{key}": name for name, key in PICTURE.items()}
    motion, light, box, per_step, frame, step = {}, {}, {}, {name: {} for name in PICTURE if name != "motion"}, -1, 0
    with stats.open(encoding="ascii", errors="replace") as lines:
        for line in lines:
            if line.startswith("frame:"):
                frame = int(line[6:].split()[0])
                step = int(Fraction(frame) / rate / STEP)
                continue
            key, _, value = line.partition("=")
            name = names.get(key)
            if name and frame >= 0:
                if name == "motion":
                    motion[frame] = float(value)
                else:
                    per_step[name].setdefault(step, []).append(float(value))
                    if name == "luma":
                        light[frame] = float(value)
            elif key.startswith("lavfi.cropdetect."):
                box[key[17:]] = value   # reset=0 only ever widens the box: the last value is the whole file's
    if frame < 0:
        raise ToolError("FFmpeg measured no frame of this file.")
    frames = frame + 1
    steps = math.ceil(Fraction(frames) / rate / STEP)
    # null: no frame of the step could be measured. Motion is kept per frame: the first frames of shots leave it out when read.
    series = {name: [round(sum(values) / len(values), 1) if (values := per_step[name].get(k)) else None for k in range(steps)]
              for name in per_step}
    series = {"motion_frames": [motion.get(k) for k in range(frames)], "luma_frames": [light.get(k) for k in range(frames)],
              "box": [int(float(box[key])) for key in BOX] if all(key in box for key in BOX) else None, **series}
    data = colours.read_bytes()
    count = len(data) // (PALETTE_SIZE[0] * PALETTE_SIZE[1] * 3)
    keep = 1
    while -(-count // keep) > PALETTE_FRAMES:   # the smallest step that leaves at most PALETTE_FRAMES pictures
        keep += 1
    size = PALETTE_SIZE[0] * PALETTE_SIZE[1] * 3
    palette = _palette(b"".join(data[k * size:(k + 1) * size] for k in range(0, count, keep))) if count else []
    scenes = None
    if scenes_duration is not None:   # the same result media.detect gives for this file (its fps is the first video stream's)
        scenes = media.scenes_result(path, done.stderr.decode("utf-8", "replace"), 0.0, float(scenes_duration),
                                     10 if threshold is None else threshold, fps)
    return {"picture": {"step_seconds": float(STEP), **series, "palette": palette}, "scenes": scenes, "frames": frames}


def _seed(path, cache, meta, video, rate, threshold):
    """One decoding pass for a cold picture profile: the scene changes, the picture and, when the container holds no frame
    count, the count. Each goes under the key the normal reads use, so they find it; a part that is cached already is not
    measured again. Nothing is seeded when the picture is cached, or when the scenes and the count are cached (then the
    picture alone is one pass, as before)."""
    scenes_key, count_key = media.scenes_key(path, meta, threshold), media.frames_key(path)
    counted = bool(video.get("frames")) or media.is_cached(cache, count_key)
    if media.is_cached(cache, _picture_key(path)) or (media.is_cached(cache, scenes_key) and counted):
        return
    scenes = not media.is_cached(cache, scenes_key)
    from .evidence import _reads_as
    base = cache / f".{_picture_key(path)}-{uuid.uuid4().hex}"   # a staging name of the cache: what a crash leaves is pruned
    try:
        found = _decode(path, base, rate, meta["duration"] if scenes else None, threshold, _reads_as(path, video)[0],
                        video.get("fps") or 0)
    finally:
        for leftover in cache.glob(base.name + ".*"):
            leftover.unlink(missing_ok=True)
    media._cached(cache, _picture_key(path), lambda _: {"kind": "profile_picture", **found["picture"]})
    if scenes:
        media._cached(cache, scenes_key, lambda _: found["scenes"])
    if not counted:
        media._cached(cache, count_key, lambda _: {"kind": "video_frames", "frames": found["frames"]})


def picture_frames(path, cache):
    """What the picture pass keeps, cached apart from the profile: per frame the motion and the luma, per 0.5 s the other measures."""
    from .evidence import _reads_as
    video = _video(media.info(path, cache))
    return media._cached(cache, _picture_key(path), lambda base: {"kind": "profile_picture", **_decode(
        path, base, nominal_rate(video), rgb=_reads_as(path, video)[0])["picture"]})


def _picture(path, cache, rate, total, cuts):
    """({step_seconds, motion, luma, ...: one value per 0.5 s}, palette). The motion of a step leaves out the first frames of shots
    (cuts), which is why the per-frame motion is kept and the cuts are applied here."""
    found = picture_frames(path, cache)
    steps = math.ceil(Fraction(total) / rate / STEP)
    first_frames, sums, counts = {0, *cuts}, [0.0] * steps, [0] * steps
    for frame, value in enumerate(found["motion_frames"]):
        index = int(Fraction(frame) / rate / STEP)
        if value is not None and frame not in first_frames and index < steps:
            sums[index] += value
            counts[index] += 1
    series = {"motion": [round(sums[k] / counts[k], 1) if counts[k] else None for k in range(steps)]}
    for name in PICTURE:
        if name != "motion":
            series[name] = (found[name] + [None] * steps)[:steps]
    return {"step_seconds": float(STEP), **series}, found["palette"]


def _summary(start, end, rate, cuts, beat_offsets, loudness, first_end, picture=None):
    """Counts and spreads over frames [start, end). Shots are cut at the range's edges. Loudness value k ends at
    first_end + k * STEP seconds from the first video frame; a picture value covers its STEP, counted from that frame."""
    inside = [cut for cut in cuts if start < cut < end]
    bounds = [start, *inside, end]
    seconds = Fraction(end - start) / rate
    result = {"frames": end - start, "cuts": len(inside), "shots": len(bounds) - 1,
              "cuts_per_minute": round(float(len(inside) * 60 / seconds), 2) if seconds else 0}
    spreads = {"shot_frames": _spread([b - a for a, b in zip(bounds, bounds[1:])]),
               "cut_to_beat_abs_ms": _spread([abs(item["ms"]) for item in beat_offsets if start < item["cut"] < end]),
               "momentary_lufs": _spread([value for k, value in enumerate(loudness)
                                          if start / rate <= first_end + k * STEP <= end / rate])}
    if picture:
        result["average_shot_seconds"] = round(float(seconds / result["shots"]), 2)
        start_s, end_s = start / rate, end / rate
        for name in ("motion", "luma", "saturation"):
            spreads[name] = _spread([value for k, value in enumerate(picture[name])
                                     if value is not None and (k + 1) * STEP > start_s and k * STEP < end_s])
    return {**result, **{key: value for key, value in spreads.items() if value}}


def profile(path, cache, threshold=None, music=None, sequences=(), picture=False):
    """The profile's measured fields: rate, tracks, summaries, measures. sequences are {id, start, end} in this file's frames.
    `picture` adds the look over time (motion, luma, saturation) and the palette."""
    meta = media.info(path, cache)
    video = _video(meta)
    rate = nominal_rate(video)
    if picture:
        _seed(path, cache, meta, video, rate, threshold)   # a cold picture is one decoding pass with the scenes and the count
    total, frames_source = media.video_frames(path, cache, video)
    has_audio = any(stream["type"] == "audio" for stream in meta["streams"])
    video_lead, audio_lead = leads(meta)

    def build(_):
        scenes = media.detect(path, cache, "scenes", threshold=threshold)
        if scenes["truncated"]:
            raise ToolError(f"More than {media.MAX_DETECTED} scene changes: raise threshold, or profile a shorter render of the edit.")
        # scdet times count from the file's start: the first video frame is video_lead seconds later.
        cuts = sorted({round((Fraction(change["time"]) - video_lead) * rate) for change in scenes["changes"]} - {0})
        cuts = [cut for cut in cuts if 0 < cut < total]
        bounds = [0, *cuts, total]
        tracks = {"cuts": cuts, "shot_durations": [b - a for a, b in zip(bounds, bounds[1:])]}
        try:
            grid = _beats(path, cache, music, meta, video_lead, audio_lead)
        except media.BeatGridTooShort as error:
            grid = None, str(error)
        measures = {key: dict(value) for key, value in MEASURES.items()}
        if len(grid) == 4:
            first, beat, (low, high), source = grid
            offsets = []
            for cut in cuts:
                offset = beat_offset(cut, rate, grid)
                if offset is not None:
                    offsets.append({"cut": cut, "ms": round(float(offset) * 1000, 1), "frames": round(float(offset * rate), 2)})
            tracks["cut_to_beat"] = offsets
            measures["cut_to_beat"].update(beats=source, bpm=round(float(60 / beat), 3), first_beat=round(float(first), 3),
                                           covered=[round(float(low), 3), round(float(high), 3)])
        else:
            measures["cut_to_beat"]["absent"] = grid[1]
        if has_audio:
            first, series, integrated = _momentary(path, audio_lead)
            if series:
                # ebur128 times count from the file's start too; value k ends at first_end + k * step from the first video frame.
                tracks["loudness"] = {"step_seconds": float(STEP), "first_end_seconds": float((first + 1) * STEP - video_lead),
                                      "momentary_lufs": series}
                if integrated is not None:
                    tracks["loudness"]["integrated_lufs"] = integrated
            else:
                measures["loudness"]["absent"] = "no 400 ms window of the sound was measured"
        else:
            measures["loudness"]["absent"] = "the file has no sound"
        measures["cuts"]["threshold"] = scenes["threshold"]
        measures["shot_durations"]["frames_source"] = frames_source
        return {"kind": "profile", "rate": f"{rate.numerator}/{rate.denominator}", "frames": total, "frames_source": frames_source,
                "tracks": tracks, "measures": measures}

    # shape=2: frames counted, never estimated from the duration (frames_source), and the beat grid's covered span.
    # shape=3: decoded frames, not packets. shape=4: the file's own beats read over the sound's interval.
    # shape=5: beat coverage ends with the decoded audio even when stream duration is unknown.
    # shape=6: tracks.loudness.integrated_lufs, from the ebur128 pass that already runs.
    key = media._key(path, "profile", threshold=threshold, music=_music_key(music), shape=6)
    result = {key: value for key, value in media._cached(cache, key, build).items() if key not in ("kind", "cached")}
    tracks = result["tracks"]
    offsets, loudness = tracks.get("cut_to_beat", []), tracks.get("loudness", {}).get("momentary_lufs", [])
    first_end = Fraction(str(tracks.get("loudness", {}).get("first_end_seconds", float(STEP))))
    seen = None
    if picture:
        seen, palette = _picture(path, cache, rate, total, tracks["cuts"])
        tracks["picture"] = seen
        result["measures"]["picture"] = dict(PICTURE_MEASURE)
    summaries = {"whole": _summary(0, result["frames"], rate, tracks["cuts"], offsets, loudness, first_end, seen)}
    if picture:
        summaries["whole"]["palette"] = palette
    spans = [(item["id"], max(0, item["start"]), min(result["frames"], item["end"])) for item in sequences]
    if spans:   # sequences outside the file are left out; those crossing its edges are cut there
        summaries["sequences"] = [{"id": name, "start": start, "end": end,
                                   **_summary(start, end, rate, tracks["cuts"], offsets, loudness, first_end, seen)}
                                  for name, start, end in spans if end > start]
    return {**result, "summaries": summaries}


def job_seconds(meta, video, music, picture=False):
    """Seconds a background profile may run: the time limits of the passes it runs (scenes 1800, loudness 1800 and beats 600 when
    there is sound or music, the picture 1800 when asked, a decoded frame count when the container holds none), plus a minute."""
    sound = any(stream["type"] == "audio" for stream in meta["streams"])
    return (60 + 1800 + (1800 if sound else 0) + (600 if sound or music else 0) + (1800 if picture else 0)
            + (0 if video.get("frames") else media.FRAME_COUNT_SECONDS))


def _music_key(music):
    if not music:
        return None
    metadata = Path(music["path"]).stat()
    return [music["path"], metadata.st_size, metadata.st_mtime_ns, music.get("start", 0)]


def sequences_in_file(intention, timeline, rate, region_start):
    """Intention sequences (timeline frames) as {id, start, end} in this file's frames. Converted through seconds and snapped
    once, never by frame index: a 60 fps file of a 59.94 timeline keeps time, not index."""
    timeline_rate = Fraction(timeline["rate"])
    return [{"id": item["id"], **{key: round((Fraction(item["range"][key]) / timeline_rate - Fraction(region_start)) * rate)
                                  for key in ("start", "end")}}
            for item in intention.get("sequences", [])]
