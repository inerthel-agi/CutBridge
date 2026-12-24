"""Exact time. Seconds are fractions, frames are integers at a rational rate, VEGAS ticks are 100 ns.

Four clocks stay apart: a source file's seconds, a music file's seconds, the project's frames and a render's frames. A value is
converted once, through seconds, and the rounding it cost is kept (Snap.residual). Ranges are half-open: [start, end).
"""

from fractions import Fraction
from typing import NamedTuple

TICKS = 10_000_000   # VEGAS ticks per second


def exact(value):
    """Seconds as a fraction. A float counts as the decimal it prints: 2.36 is 59/25, not the binary number next to it."""
    if isinstance(value, Fraction):
        return value
    if isinstance(value, bool):
        raise ValueError("a boolean is not a time")
    return Fraction(value) if isinstance(value, int) else Fraction(str(value))


def text(value):
    """The stored form of a fraction: "59/25", or "3"."""
    return str(exact(value))


def rate(value):
    """Frames per second as a fraction: "30000/1001", 29.97 and 29.97002997 are all 30000/1001; 30 is 30."""
    value = exact(value)
    if value <= 0:
        raise ValueError("a frame rate must be positive")
    whole = value.limit_denominator(1)
    for candidate in (whole, Fraction(whole.numerator * 1000, 1001)):
        if candidate > 0 and abs(value - candidate) <= Fraction(1, 200) * min(1, candidate / 24):
            return candidate
    return value.limit_denominator(1001)


class Snap(NamedTuple):
    frame: int
    time: Fraction       # the frame's own time
    residual: Fraction   # seconds from the wanted time to the frame: negative when the frame is early

    def told(self, fps):
        """The error in both units people read."""
        return {"frame": self.frame, "seconds": float(self.time), "residual_ms": round(float(self.residual * 1000), 4),
                "residual_frames": round(float(self.residual * rate(fps)), 4)}


def snap(seconds, fps):
    """The nearest frame to a time; exactly between two, the later one (as VEGAS rounds half a tick up)."""
    seconds, fps = exact(seconds), rate(fps)
    frame = (seconds * fps + Fraction(1, 2)).__floor__()
    at = Fraction(frame) / fps
    return Snap(frame, at, at - seconds)


def frame_time(frame, fps):
    return Fraction(frame) / rate(fps)


def ticks(seconds):
    """VEGAS ticks as Timecode.FromSeconds computes them: half a tick rounds up."""
    return (exact(seconds) * TICKS + Fraction(1, 2)).__floor__()


def from_ticks(value):
    return Fraction(int(value), TICKS)


def aligned_start(target, anchor, source_in=0, speed=1):
    """Where a clip starts on the timeline so that the source moment `anchor` plays at `target`, at a constant speed."""
    speed = exact(speed)
    if speed <= 0:
        raise ValueError("the speed must be positive")
    return exact(target) - (exact(anchor) - exact(source_in)) / speed


def source_at(time, start, source_in=0, speed=1):
    """The source second shown at a timeline second, at a constant speed."""
    return exact(source_in) + (exact(time) - exact(start)) * exact(speed)


# Spans: (start, end) pairs of any one unit.

def overlap(first, second):
    start, end = max(first[0], second[0]), min(first[1], second[1])
    return (start, end) if end > start else None


def merge(spans, gap=0):
    """Sorted spans with those that touch, or lie at most `gap` apart, joined."""
    joined = []
    for start, end in sorted(spans):
        if joined and start <= joined[-1][1] + gap:
            joined[-1] = (joined[-1][0], max(joined[-1][1], end))
        else:
            joined.append((start, end))
    return joined


def subtract(span, removed):
    """The parts of a span that no removed span covers."""
    left, at = [], span[0]
    for start, end in merge(removed):
        if end <= at or start >= span[1]:
            continue
        if start > at:
            left.append((at, start))
        at = max(at, end)
    if at < span[1]:
        left.append((at, span[1]))
    return left


def length(spans):
    """The time spans cover, each instant once."""
    return sum((end - start for start, end in merge(spans)), 0)


# How VEGAS 23 moves between two keyframes (pan/crop, measured on snapshots 2026-12-23: every reading within 0.6 % of these laws,
# docs/vegas-api-notes.md). t runs from 0 at the first key to 1 at the second; the key's own interpolation names the curve that leaves it.
EASE = {"linear": lambda t: t, "slow": lambda t: t * t, "fast": lambda t: 1 - (1 - t) ** 2, "smooth": lambda t: t * t * (3 - 2 * t),
        "sharp": lambda t: 4 * (t - 0.5) ** 3 + 0.5, "hold": lambda t: 0.0 if t < 1 else 1.0}
# The area under each curve from 0 to t: what a speed ramp has consumed of its source.
_AREA = {"linear": lambda t: t * t / 2, "slow": lambda t: t ** 3 / 3, "fast": lambda t: t * t - t ** 3 / 3, "smooth": lambda t: t ** 3 - t ** 4 / 2,
         "sharp": lambda t: (t - 0.5) ** 4 + t / 2 - 0.0625, "hold": lambda t: 0.0}


def eased(first, second, curve, t):
    """The value between two keys, `t` of the way from the first (0..1)."""
    return first + (second - first) * EASE[curve](t)


def consumed(points, time):
    """Source seconds a speed ramp has used `time` seconds after the event starts. points: (seconds, speed, curve) from 0, rising;
    after the last one its speed holds."""
    total = 0.0
    for index, (at, speed, curve) in enumerate(points):
        if time <= at:
            break
        if index + 1 == len(points):
            return total + speed * (time - at)
        after, target = points[index + 1][0], points[index + 1][1]
        span = after - at
        t = min(1.0, (time - at) / span)
        total += span * (speed * t + (target - speed) * _AREA[curve](t))
    return total
