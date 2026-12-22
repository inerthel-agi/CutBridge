"""Profile of an edit in time: cuts, shot durations, cut-to-beat offsets and momentary loudness (art direction, D1).

Measurements only: no field or word in a profile expresses a verdict. An off-beat cut or a regular rhythm can be a
choice. Frames are counted at the file's nominal rate from its first decoded frame (docs/art-direction.md, Time).
"""

from collections import Counter
import math
import re
from fractions import Fraction
from pathlib import Path
from statistics import median

from . import media
from .schemas import ToolError

MOMENTARY = re.compile(r"Parsed_ebur128_\d+ @ \w+\] t:\s*([\d.]+)\s+TARGET:\S+ LUFS\s+M:\s*(-?[\d.]+|-?inf|-?nan)", re.I)
STEP = Fraction(1, 2)       # seconds between loudness values
WINDOW = Fraction(2, 5)     # seconds of sound in one momentary value
FLOOR = -70.0               # LUFS: the absolute gate; quieter values are reported as this
MEASURES = {"cuts": {"version": 1, "method": "FFmpeg scdet scene changes"},
            # 2: the frame count says where it comes from (frames_source); 3: decoded frames, never packets.
            "shot_durations": {"version": 3},
            # 2: covered gives the seconds the grid was measured over; no beat is read outside it.
            "cut_to_beat": {"version": 2, "method": "signed offset to the nearest beat of a constant-tempo grid"},
            # 2: the series starts at the first full window of the sound, wherever the sound starts; absent when there is none.
            "loudness": {"version": 2, "method": "EBU R128 momentary (400 ms) every 0.5 s, first audio stream", "floor_lufs": FLOOR}}
# Track name -> FFmpeg signalstats value, averaged over the frames of each 0.5 s step.
PICTURE = {"motion": "YDIF", "luma": "YAVG", "luma_low": "YLOW", "luma_high": "YHIGH", "saturation": "SATAVG"}
PICTURE_MEASURE = {"version": 1, "method": "FFmpeg signalstats at 320 pixels wide, full-range values (0 to 255; saturation 0 to 181): motion is the mean "
                                           "luma difference from the previous frame, first frames of shots left out; luma_low and luma_high are the "
                                           "10th and 90th percentiles"}
PALETTE_SIZE, PALETTE_FRAMES, PALETTE_COLOURS = (32, 18), 1200, 6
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
    values = {}
    for at, level in MOMENTARY.findall(done.stderr.decode("utf-8", "replace")):
        tenth = round(float(at) * 10)     # ebur128 logs every 100 ms
        if tenth % 5 == 0 and tenth:
            number = float(level)
            values[tenth // 5 - 1] = FLOOR if number != number or number < FLOOR else round(number, 1)   # nan or below the gate
    first = max(min(values, default=0), math.ceil((sound_lead + WINDOW) / STEP) - 1)
    series = []
    while first + len(series) in values:
        series.append(values[first + len(series)])
    return first, series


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


def _picture(path, cache, rate, total, cuts, threshold):
    """{step_seconds, motion, luma, ...: one value per 0.5 s, palette}: one more decoding pass, cached apart from the profile."""
    from .evidence import _reads_as
    video = _video(media.info(path, cache))
    sampled = max(round(rate / 2), math.ceil(total / PALETTE_FRAMES), 1)   # about two pictures a second

    def build(base):
        stats, colours = base.with_suffix(".stats.txt"), base.with_suffix(".rgb")
        rgb = _reads_as(path, video)[0]
        graph = (f"[0:v:0]split[a][b];[a]scale=320:-2:out_range=pc,format=yuv420p,signalstats,metadata=mode=print:file={stats.name}[c];"
                 f"[b]select='not(mod(n,{sampled}))',scale={PALETTE_SIZE[0]}:{PALETTE_SIZE[1]},{rgb},format=rgb24[d]")
        media._run([media._tool("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(path), "-filter_complex", graph,
                    "-map", "[c]", "-fps_mode", "passthrough", "-f", "null", "-", "-map", "[d]", "-fps_mode", "passthrough", "-f", "rawvideo", str(colours)],
                   1800, cwd=cache)
        steps = [{name: [] for name in PICTURE} for _ in range(math.ceil(Fraction(total) / rate / STEP))]
        names, first_frames, frame, step = {f"lavfi.signalstats.{key}": name for name, key in PICTURE.items()}, {0, *cuts}, -1, -1
        with stats.open(encoding="ascii", errors="replace") as lines:
            for line in lines:
                if line.startswith("frame:"):
                    frame = int(line[6:].split()[0])
                    step = int(Fraction(frame) / rate / STEP)
                    continue
                key, _, value = line.partition("=")
                name = names.get(key)
                if name and 0 <= step < len(steps) and not (name == "motion" and frame in first_frames):
                    steps[step][name].append(float(value))
        if frame < 0:
            raise ToolError("FFmpeg measured no frame of this file.")
        # null: no frame of the step could be measured (for motion, a step holding only first frames of shots).
        series = {name: [round(sum(step[name]) / len(step[name]), 1) if step[name] else None for step in steps] for name in PICTURE}
        return {"kind": "profile_picture", "step_seconds": float(STEP), **series, "palette": _palette(colours.read_bytes())}

    found = media._cached(cache, media._key(path, "profile_picture", threshold=threshold), build)
    return {key: value for key, value in found.items() if key not in ("kind", "cached")}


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
            first, series = _momentary(path, audio_lead)
            if series:
                # ebur128 times count from the file's start too; value k ends at first_end + k * step from the first video frame.
                tracks["loudness"] = {"step_seconds": float(STEP), "first_end_seconds": float((first + 1) * STEP - video_lead),
                                      "momentary_lufs": series}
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
    key = media._key(path, "profile", threshold=threshold, music=_music_key(music), shape=5)
    result = {key: value for key, value in media._cached(cache, key, build).items() if key not in ("kind", "cached")}
    tracks = result["tracks"]
    offsets, loudness = tracks.get("cut_to_beat", []), tracks.get("loudness", {}).get("momentary_lufs", [])
    first_end = Fraction(str(tracks.get("loudness", {}).get("first_end_seconds", float(STEP))))
    seen = None
    if picture:
        seen = _picture(path, cache, rate, total, tracks["cuts"], threshold)
        palette = seen.pop("palette")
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
