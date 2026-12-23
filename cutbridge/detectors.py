"""What the frame and sound series of a render show that an editor may not have meant: pure functions over measured numbers.

Each returns plain spans. None knows an intention or gives a verdict: quality.py does. The thresholds were set on labelled
files (docs/quality-check.md, Detectors): x264 and NVENC, 29.97, 30 and 59.94 fps.
"""

from itertools import zip_longest
import math
import re

from . import media

STILL = 0.012            # mean luma difference (0 to 255, 320 px wide) under which two frames are the same: encoded holds read 0 to 0.011, a static shot with grain 0.02 and more
STILL_SECONDS = 0.5      # a shorter hold is not reported
REFRESH = 0.5            # a keyframe may redraw a hold by this much once in a while without ending it
REPEAT = 0.03            # a repeated frame between two moving ones (x264 at 59.94 fps reads up to 0.026)...
REPEAT_SHARE, REPEAT_MOST = 0.04, 0.1   # ...or this share of the motion on both sides, up to 0.1: mpeg4 still settles in a repeat (0.08 next to 2.4), and the peak of a fast fade (0.149) is none
MOVING = 0.5             # motion of a frame that clearly moved
CADENCE_SHARE = 0.15     # share of repeated frames in a second from which the material has a lower rate than the file
FLASH = 30.0             # jump of the mean luma (0 to 255) that comes back within FLASH_FRAMES
FLASH_BACK = 12.0
FLASH_FRAMES = 3
DARK_HIGH, BRIGHT_LOW = 40.0, 215.0   # 90th percentile of luma under, 10th percentile over: nearly nothing left to see
EXPOSURE_STEPS = 2       # half-second steps in a row
BORDER_PIXELS = 3        # of 320 across: about 1 % of the width
WINDOW = 0.02            # seconds of one sound window
CLICK = 0.1              # step between two samples, of full scale
CLICK_RATIO = 6          # times the largest step of the three windows before and after
LEVEL_JUMP = 12.0        # dB between the second before and the second after
AUDIBLE = -50.0          # dBFS RMS: quieter counts as silence, as silencedetect's default here
LOUD_END = -30.0         # dBFS RMS of the last 60 ms: the sound does not end, it is cut
SPEECH = -45.0           # dBFS RMS of a 0.4 s block that holds speech
MASKED = 6.0             # dB: music less than this under the speech is reported


def _runs(flags):
    """[first, last] of each run of true values."""
    runs = []
    for index, value in enumerate(flags):
        if value:
            if runs and runs[-1][1] == index - 1:
                runs[-1][1] = index
            else:
                runs.append([index, index])
    return runs


def _still(motion, rate):
    """Per frame: whether it repeats the one before it. A lone small redraw inside a long hold (a keyframe) still counts as one."""
    still = [index > 0 and value is not None and value < STILL for index, value in enumerate(motion)]
    around = max(3, round(0.2 * rate))
    for index in range(around + 1, len(motion) - around):
        if not still[index] and motion[index] is not None and motion[index] < REFRESH and all(still[index - around:index]) and all(still[index + 1:index + 1 + around]):
            still[index] = True
    return still


def holds(motion, rate):
    """[first frame, last frame] of each stretch of at least STILL_SECONDS where the picture does not change."""
    return [(first - 1, last) for first, last in _runs(_still(motion, rate)) if (last - first + 2) / rate >= STILL_SECONDS]


def repeats(motion, rate, held):
    """(cadence spans, single frames): frames that repeat the one before them while the picture moves around them.

    A cadence span is (first second, last second + 1, distinct pictures per second); a single frame is its number."""
    inside = [False] * len(motion)
    for first, last in held:
        inside[first:last + 1] = [True] * (last + 1 - first)
    known = [value or 0 for value in motion]
    same = [index > 0 and motion[index] is not None and not inside[index]
            and value < max(REPEAT, min(REPEAT_MOST, REPEAT_SHARE * min(max(known[max(0, index - 3):index]), max(known[index + 1:index + 4], default=MOVING))))
            for index, value in enumerate(known)]
    found = []
    for first, last in _runs(same):   # at most three in a row (24 pictures a second in a 60 fps file), between frames that moved
        if last - first < 3 and all(known[k] >= MOVING for k in (first - 1, last + 1) if 0 < k < len(known)):
            found += range(first, last + 1)
    seconds = [0] * (int(len(motion) / rate) + 1)
    for frame in found:
        seconds[int(frame / rate)] += 1
    frames_in = [min(len(motion), math.ceil((k + 1) * rate)) - math.ceil(k * rate) for k in range(len(seconds))]
    spans = []
    # A last second cut short (under half a second) says nothing of a rate: one repeat in it would be all of it.
    for first, last in _runs([frames >= rate / 2 and count / frames >= CADENCE_SHARE for count, frames in zip(seconds, frames_in)]):
        total, repeated = sum(frames_in[first:last + 1]), sum(seconds[first:last + 1])
        spans.append((first, last + 1, round((total - repeated) / total * rate)))
    return spans, [frame for frame in found if not any(a <= frame / rate < b for a, b, _ in spans)]


def flashes(luma):
    """(first frame, last frame, jump) of each change of the whole picture's light that comes back within FLASH_FRAMES frames."""
    found, index = [], 1
    while index < len(luma) - 1:
        before = luma[index - 1]
        jump = luma[index] - before if None not in (before, luma[index]) else 0
        # The light was steady before the jump: else it is the top of a fast fade. (A jump of at least FLASH means `before` is known.)
        if abs(jump) >= FLASH and (index < 2 or luma[index - 2] is None or abs(before - luma[index - 2]) < FLASH / 2):
            for after in range(index + 1, min(index + FLASH_FRAMES + 1, len(luma))):
                if luma[after] is None:
                    break
                away = luma[after] - before
                if abs(away) <= FLASH_BACK:
                    found.append((index, after - 1, round(jump, 1)))
                    index = after
                    break
                if away * jump > 0 and abs(away) < FLASH:   # neither away nor back: a fade. On the other side (a black frame after white ones) it is still a flash
                    break
        index += 1
    return found


def exposure(low, high):
    """(kind, first step, last step) of 0.5 s steps where almost the whole picture is nearly black, or nearly white."""
    dark = [value is not None and value < DARK_HIGH for value in high]
    bright = [value is not None and value > BRIGHT_LOW for value in low]
    return [(kind, first, last) for kind, flags in (("dark", dark), ("bright", bright)) for first, last in _runs(flags) if last - first + 1 >= EXPOSURE_STEPS]


def borders(box, width, height):
    """Share of the width or height, in percent, that stays black on each side for the whole file; {} when none does.
    box is measured on a picture 320 wide."""
    if not box or not width or not height:
        return {}
    scaled = round(320 * height / width / 2) * 2
    x1, y1, x2, y2 = box
    if x2 <= x1 or y2 <= y1:   # nothing ever brighter than black: black intervals say it
        return {}
    sides = {"left": (x1, 320), "right": (319 - x2, 320), "top": (y1, scaled), "bottom": (scaled - 1 - y2, scaled)}
    return {side: round(100 * size / whole, 1) for side, (size, whole) in sides.items() if size >= BORDER_PIXELS}


SOUND = re.compile(r"Overall\.(RMS_level|Max_difference)=(\S+)")


def sound_windows(path, cache):
    """Per 20 ms of the first audio stream: dBFS RMS (null for digital silence) and the largest step between two samples."""
    def build(_):
        samples = round(48000 * WINDOW)
        chain = (f"aresample=48000,aformat=sample_fmts=fltp,asetnsamples=n={samples}:p=0,astats=metadata=1:reset=1:measure_perchannel=none:"
                 "measure_overall=RMS_level+Max_difference,ametadata=print:file=-")
        done = media._run([media._tool("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error", "-i", str(path), "-map", "0:a:0", "-af", chain,
                           "-f", "null", "-"], 1800)
        series = {"RMS_level": [], "Max_difference": []}
        for name, value in SOUND.findall(done.stdout.decode("ascii", "replace")):
            number = float(value)
            series[name].append(round(number, 4) if math.isfinite(number) else None)
        return {"kind": "sound_windows", "window": WINDOW, "rms_db": series["RMS_level"], "step": series["Max_difference"]}
    return media._cached(cache, media._key(path, "sound_windows", shape=1), build)


def clicks(step):
    """Windows holding one jump far larger than anything just before and after: a sound cut or butted without a fade, or a tick."""
    found = []
    for index in range(3, len(step) - 3):
        value = step[index]
        if value is not None and value >= CLICK:
            around = max(item or 0 for item in (*step[index - 3:index], *step[index + 1:index + 4]))
            if value >= CLICK_RATIO * around:
                found.append(index)
    return found


def _power(values):
    return [10 ** (value / 10) if value is not None else 0.0 for value in values]


def _db(power):
    return 10 * math.log10(power) if power > 1e-12 else -120.0


def _means(values, width):
    """Mean level (dB) of every stretch of `width` values, by its first index."""
    total, sums = 0.0, [0.0]
    for value in _power(values):
        total += value
        sums.append(total)
    return [_db((sums[k + width] - sums[k]) / width) for k in range(len(values) - width + 1)]


def level_jumps(rms):
    """(window, dB) where the second after is at least LEVEL_JUMP louder or quieter than the second before, both audible, and
    the change happens within 0.1 s: the strongest of each second."""
    width, edge = round(1 / WINDOW), round(0.1 / WINDOW)
    mean, near = _means(rms, width), _means(rms, edge)
    heard = [0]
    for value in rms:
        heard.append(heard[-1] + (value is not None and value >= AUDIBLE))
    points = []
    for index in range(width, len(mean)):
        before, after = mean[index - width], mean[index]
        # Four fifths of both seconds hold sound: a sound that starts or stops is no jump of level.
        if abs(after - before) >= LEVEL_JUMP and min(heard[index] - heard[index - width], heard[index + width] - heard[index]) >= 0.8 * width:
            sharp = near[index] - near[index - edge]
            if abs(sharp) >= LEVEL_JUMP / 2 and sharp * (after - before) > 0:
                points.append((abs(after - before), index, after - before))
    kept = []
    for _, index, change in sorted(points, reverse=True):
        if all(abs(index - other) >= width for other, _ in kept):
            kept.append((index, round(change, 1)))
    return sorted(kept)


def cut_at_end(rms):
    """dBFS of the last 60 ms when the file ends on a sound, else None. The very last window may be padding of the codec: left out."""
    if len(rms) < 10:
        return None
    level = _db(sum(_power(rms[-4:-1])) / 3)
    return round(level, 1) if level >= LOUD_END else None


def mix(series):
    """The level of several stems of one role heard together, by window."""
    return [_db(sum(powers)) for powers in zip_longest(*map(_power, series), fillvalue=0.0)]


def balance(speech, music):
    """{speech_seconds, median_gap_db, masked: [(first s, last s, smallest gap)]} over 0.4 s blocks that hold speech; None without any."""
    block = round(0.4 / WINDOW)
    levels = [[_db(sum(_power(series[k:k + block])) / block) for k in range(0, len(series) - block + 1, block)] for series in (speech, music)]
    gaps = [(voice - under if voice >= SPEECH else None) for voice, under in zip(*levels)]
    known = sorted(gap for gap in gaps if gap is not None)
    if not known:
        return None
    masked = [(round(first * 0.4, 1), round((last + 1) * 0.4, 1), round(min(gaps[first:last + 1]), 1))
              for first, last in _runs([gap is not None and gap < MASKED for gap in gaps]) if last > first]   # 0.8 s and more
    return {"speech_seconds": round(len(known) * 0.4, 1), "median_gap_db": round(known[len(known) // 2], 1), "masked": masked}
