"""Reframing (lot G, 1.5.0): moving crops for other output formats, one shot at a time, keyed for VEGAS Pan/Crop.

A stored picture is turned (rotation, clockwise) and scaled by its pixel aspect to the display. Regions and windows are kept in display
units; keys are written in stored pixels. A window is the largest one of the output's aspect, so no crop stretches: it slides along the
one free axis. Precedence of focus: user regions, then agent labels, then measures, then the centre. A hard region is never traded for
smoothness: a shot that cannot hold one is reported with the smallest conflicting set and its alternatives.
"""

import bisect
import copy
import itertools
import json
import math
import os
from fractions import Fraction as F
from pathlib import Path

from . import analysis, clocks, media
from .editorial import Action, IN_FILE
from .records import DOCUMENTS
from .records.common import BOOL, EXACT, ID, SECONDS, strings
from .records.reframe import FORMAT_NAMES, LIMITS, REGION
from .revision_compare import ssim
from .schemas import TEXT, ToolError, obj

FORMATS = {"16:9": (16, 9), "9:16": (9, 16), "1:1": (1, 1), "4:5": (4, 5), "2.39:1": (239, 100)}
IDENTITY = {"16:9": "landscape", "9:16": "portrait", "1:1": "square", "4:5": "social", "2.39:1": "cinema"}
ROTATIONS = (0, 90, 180, 270)
POSITIONS, MAX_SAMPLES, MAX_SHOTS, MAX_KEYS, MAX_TOTAL_SAMPLES, MAX_BYTES = 33, 40, 120, 16, 1200, 256 * 1024
CHUNKS, GRID = 4, (6, 4)                              # a shot's focus is measured in 4 parts of its time, each on a 6 x 4 grid
PATCH, PATCH_SAME, PIXEL_CHECKS = 32, 0.5, 40         # verify's pixel test: patch size, SSIM that counts as located (provisional), checks per render
FLAT = 8                                              # gray levels: a patch with less range has no structure for SSIM to match
LIMIT_NAMES = ("max_speed", "max_acceleration", "dead_zone", "hold_seconds")
DEFAULT_LIMITS = {"max_speed": 0.5, "max_acceleration": 4.0, "dead_zone": 0.02, "hold_seconds": 1.0}   # speeds are fractions of the slide per second
WEIGHT = {"user": 10.0, "agent": 5.0, "metadata": 5.0}   # a preferred region's pull; measures pull with weight 1 and yield to these
# safe: what a required region costs once it crosses the margin of the output that verify checks; aim: a crosshair's distance to the middle of the
# window. Both outweigh the measured focus (AUTHORIZED_SCALE while a region is declared) and yield to another required region.
LAMBDA = {"focus": 1.0, "distract": 0.5, "move": 0.2, "centre": 0.001, "safe": 1.0, "aim": 1.0}
AUTHORIZED_SCALE = 0.2                                # the measure's share while a user or agent region is active
TOLERANCE = 0.001                                     # largest key error, fraction of the slide axis
SAFE = 0.05                                           # margin of the output kept clear by verify
INF, EPS = float("inf"), 1e-9

DOC = {"type": "string", "pattern": "^[0-9a-f]{16}$"}
FORMAT_REQUEST = obj({"name": strings(*FORMAT_NAMES), "width": {"type": "integer", "minimum": 16, "maximum": 8192}}, ("name",))
LIMITS_REQUEST = obj(LIMITS["properties"])   # every limit is optional here: DEFAULT_LIMITS fills the rest
PROPOSE = obj({"path": IN_FILE, "format": FORMAT_REQUEST, "cuts": {"type": "array", "maxItems": MAX_SHOTS, "items": SECONDS},
               "regions": {"type": "array", "maxItems": 64, "items": REGION}, "limits": LIMITS_REQUEST,
               "rotation": {"type": "integer", "enum": list(ROTATIONS)}, "pixel_aspect": EXACT,
               "step": {"type": "number", "minimum": 0.1, "maximum": 10}, "background": BOOL}, ("path", "format"))
ALTERNATIVES = obj({"proposal": DOC, "shot": ID, "choose": {"type": "string", "minLength": 1, "maxLength": 64}, "reason": TEXT}, ("proposal", "shot", "choose"))
COMPILE = obj({"proposal": DOC, "plan": DOC, "items": {"type": "array", "minItems": 1, "maxItems": 64, "items": ID}}, ("proposal", "plan"))
FORMATS_REQUEST = obj({"plan": DOC, "formats": {"type": "array", "minItems": 1, "maxItems": 5, "items": FORMAT_REQUEST}}, ("plan", "formats"))
VERIFY = obj({"path": IN_FILE, "proposal": DOC, "plan": DOC}, ("path", "proposal"))
INSPECT = obj({"proposal": DOC, "shot": ID}, ("proposal",))
PLAN_FIELDS = tuple(DOCUMENTS["edit_plan"][0])
REFRAME_FIELDS = tuple(DOCUMENTS["reframe"][0])


# Geometry. Display units are square pixels with the origin top-left, kept as Fractions where exactness matters.

def geometry(width, height, rotation=0, pixel_aspect="1/1"):
    """The display size and the affine map of a stored picture; refuses sizes and shapes that cannot be shown."""
    if not all(isinstance(v, int) and not isinstance(v, bool) and 0 < v <= 32768 for v in (width, height)):
        raise ToolError(f"The picture size {width}x{height} is not valid: each side needs 1 to 32768 pixels.")
    if rotation not in ROTATIONS:
        raise ToolError(f"Rotation {rotation} is not 0, 90, 180 or 270 degrees clockwise.")
    try:
        sar = F(str(pixel_aspect))
    except (ValueError, ZeroDivisionError):
        raise ToolError(f"Pixel aspect {pixel_aspect!r} is not a ratio such as 1/1.") from None
    if sar <= 0:
        raise ToolError("The pixel aspect must be positive.")
    w, h = F(width) * sar, F(height)
    return {"width": width, "height": height, "rotation": rotation, "sar": sar, "display": (h, w) if rotation in (90, 270) else (w, h)}


def to_display(g, x, y):
    """A stored pixel (x, y) as a display point."""
    x, y = F(x) * g["sar"], F(y)
    w, h, r = F(g["width"]) * g["sar"], F(g["height"]), g["rotation"]
    return {0: (x, y), 90: (h - y, x), 180: (w - x, h - y), 270: (y, w - x)}[r]


def to_stored(g, X, Y):
    """A display point as stored pixels: the exact inverse of to_display."""
    X, Y = F(X), F(Y)
    w, h, r = F(g["width"]) * g["sar"], F(g["height"]), g["rotation"]
    x, y = {0: (X, Y), 90: (Y, h - X), 180: (w - X, h - Y), 270: (w - Y, X)}[r]
    return x / g["sar"], y


def stored_rect(g, x, y, w, h):
    """A display rectangle as stored pixels (x, y, width, height), origin top-left."""
    (ax, ay), (bx, by) = to_stored(g, x, y), to_stored(g, x + w, y + h)
    return min(ax, bx), min(ay, by), abs(bx - ax), abs(by - ay)


def output_size(name, width=None):
    """The output's pixels: the width (even, 16 to 8192) and the height that keeps the format's aspect, rounded to an even number."""
    if name not in FORMATS:
        raise ToolError(f"Format {name!r} is not one of {', '.join(FORMATS)}.")
    num, den = FORMATS[name]
    width = (1920 if num > den else 1080) if width is None else width
    if not isinstance(width, int) or width % 2 or not 16 <= width <= 8192:
        raise ToolError(f"The output width must be an even whole number from 16 to 8192 (got {width}).")
    height = 2 * round(F(width * den, num) / 2)
    if not 16 <= height <= 8192:
        raise ToolError(f"The output {name} at width {width} is {height} pixels high: the height must be from 16 to 8192. Pick another width.")
    return width, height


def frame_window(g, width, height):
    """The largest window of the output's aspect inside the display: its free axis (0 = x, 1 = y), its extent along the axis,
    the display's extent along it and the slack the window slides through."""
    dw, dh = g["display"]
    if dw * height >= dh * width:
        axis, win, length = 0, dh * width / height, dw
    else:
        axis, win, length = 1, dw * height / width, dh
    return {"axis": axis, "win": float(win), "length": float(length), "slack": float(length - win), "dw": float(dw), "dh": float(dh)}


# Regions. Source rectangles are display units; output rectangles and reserved zones are fractions of the output frame.

def _scaled(box, sx, sy, rid):
    x, y, w, h = box["x"], box["y"], box.get("width", 0), box.get("height", 0)
    if w < 0 or h < 0 or x + w > 1 + EPS or y + h > 1 + EPS:
        raise ToolError(f"Region {rid}: the box leaves its frame (x + width and y + height must be at most 1).")
    return (x * sx, y * sy, w * sx, h * sy)


def regions_norm(items, g):
    """Regions in solver units. A hard region without a position stays flagged unknown: its shot needs review, never a guess."""
    dw, dh = float(g["display"][0]), float(g["display"][1])
    seen, out = set(), []
    for item in items:
        rid = item["id"]
        if rid in seen:
            raise ToolError(f"Two regions are named {rid}: region ids must be unique.")
        seen.add(rid)
        if "rect" in item and "points" in item:
            raise ToolError(f"Region {rid} has a rect and points: give a fixed rect or a moving path, not both.")
        sx, sy = (dw, dh) if item["domain"] == "source" else (1.0, 1.0)
        span = None
        if "span" in item:
            span = (float(clocks.exact(item["span"]["start"])), float(clocks.exact(item["span"]["end"])))
            if span[1] <= span[0]:
                raise ToolError(f"Region {rid}: the span must end after it starts.")
        points = [(float(clocks.exact(p["at"])), *_scaled(p, sx, sy, rid), bool(p.get("visible", True)))
                  for p in sorted(item.get("points", []), key=lambda p: clocks.exact(p["at"]))]
        if len({p[0] for p in points}) != len(points):
            raise ToolError(f"Region {rid}: two points share one time.")
        rect = _scaled(item["rect"], sx, sy, rid) if "rect" in item else None
        out.append({"id": rid, "kind": item["kind"], "domain": item["domain"], "hard": item["hard"], "origin": item["origin"], "span": span,
                    "rect": rect, "points": points, "times": [p[0] for p in points], "unknown": bool(item["hard"] and rect is None and not points)})
    return out


def region_at(region, t):
    """(rectangle, visible) of a region at source second t, linear between its points; None outside its span or without a position."""
    if region["span"] and not region["span"][0] <= t < region["span"][1]:
        return None
    if region["rect"] is not None:
        return region["rect"], True
    points = region["points"]
    if not points:
        return None
    k = bisect.bisect_right(region["times"], t)
    if k == 0:
        return points[0][1:5], points[0][5]
    if k == len(points):
        return points[-1][1:5], points[-1][5]
    a, b = points[k - 1], points[k]
    f = (t - a[0]) / (b[0] - a[0])
    return tuple(a[i] + (b[i] - a[i]) * f for i in range(1, 5)), a[5]


def requirements(regions, t, demoted=frozenset()):
    """What a frame at second t must keep: hard subjects (in the window), preferred ones with weights, reserved output zones."""
    req = {"hard": [], "soft": [], "zones": [], "aim": [], "occluded": False, "authorized": False}
    for region in regions:
        at = region_at(region, t)
        if at is None:
            continue
        rect, visible = at
        if region["domain"] == "output":
            if visible:
                req["zones"].append((region["id"], rect))
            continue
        if not visible:
            req["occluded"] = req["occluded"] or region["hard"]
            continue
        if region["origin"] in ("user", "agent"):
            req["authorized"] = True
        if region["hard"] and region["id"] not in demoted:
            req["hard"].append((region["id"], rect))
            if region["kind"] == "crosshair":   # where the player looks: kept at the edge of the frame it would be kept in name only
                req["aim"].append(rect)
        else:
            req["soft"].append((region["id"], rect, WEIGHT[region["origin"]]))
    return req


def covers(rect, offset, ctx):
    """Whether the window at offset holds the rectangle along the free axis."""
    x, y, w, h = rect
    a0, a1 = (x, x + w) if ctx["axis"] == 0 else (y, y + h)
    return a0 >= offset - EPS and a1 <= offset + ctx["win"] + EPS


def in_zone(rect, offset, ctx, zones):
    """Whether the rectangle, seen through the window at offset, lands on a reserved part of the output."""
    x, y, w, h = rect
    win, dw, dh = ctx["win"], ctx["dw"], ctx["dh"]
    box = ((x - offset) / win, y / dh, (x + w - offset) / win, (y + h) / dh) if ctx["axis"] == 0 else (x / dw, (y - offset) / win, (x + w) / dw, (y + h - offset) / win)
    return any(box[0] < zx + zw and box[2] > zx and box[1] < zy + zh and box[3] > zy for zx, zy, zw, zh in zones)


def off_safe(rect, offset, ctx):
    """How far a rectangle reaches into the margin (SAFE) of the window at offset, along the free axis: 0 clear of it, 1 or more at the edge."""
    x, y, w, h = rect
    a0, a1 = (x, x + w) if ctx["axis"] == 0 else (y, y + h)
    margin = SAFE * ctx["win"]
    return max(0.0, 1 - (a0 - offset) / margin) + max(0.0, 1 - (offset + ctx["win"] - a1) / margin)


def off_middle(rect, offset, ctx):
    """Distance from the middle of a rectangle to the middle of the window at offset, as a share of the window."""
    x, y, w, h = rect
    middle = x + w / 2 if ctx["axis"] == 0 else y + h / 2
    return abs(middle - offset - ctx["win"] / 2) / ctx["win"]


def fraction_covered(rect, offset, ctx):
    x, y, w, h = rect
    a0, a1 = (x, x + w) if ctx["axis"] == 0 else (y, y + h)
    if a1 <= a0:
        return 1.0 if offset - EPS <= a0 <= offset + ctx["win"] + EPS else 0.0
    return max(0.0, min(a1, offset + ctx["win"]) - max(a0, offset)) / (a1 - a0)


def coverable(rects, ctx):
    """Whether one window of the output can hold every rectangle at once (along the free axis)."""
    spans = [(r[0], r[0] + r[2]) if ctx["axis"] == 0 else (r[1], r[1] + r[3]) for r in rects]
    low = max(0.0, max(end for _, end in spans) - ctx["win"])
    return low <= min(ctx["slack"], min(start for start, _ in spans)) + EPS


def conflict_at(ctx, req):
    """The smallest set of hard regions (up to three) that no window can hold, or the zones that block them all."""
    hard = req["hard"]
    for size in range(1, min(3, len(hard)) + 1):
        for combo in itertools.combinations(hard, size):
            if not coverable([rect for _, rect in combo], ctx):
                return [rid for rid, _ in combo], "span"
    if len(hard) > 3:
        return [rid for rid, _ in hard], "span"
    return [rid for rid, _ in hard] + [rid for rid, _ in req["zones"]], "zone"


# Focus. Measures come from media.frame_stats on a grid; a cell that never changes through the shot is a distractor.

def _normal(matrix):
    total = sum(sum(row) for row in matrix)
    return [[v / total for v in row] for row in matrix] if total else [[0.0] * len(row) for row in matrix]


def focus_cells(grid):
    """(weights, distractors) per cell, each summing to one or to zero. Motion decides when it can be measured: a static cell is a
    distractor, not a subject, and a picture that never changes has no focus (the window stays at the centre)."""
    combined = grid["shares"]["combined"]
    rows, cols = len(combined), len(combined[0])
    motion, moving = grid.get("motion"), grid["shares"].get("motion")
    weights = [row[:] for row in combined] if motion is None else [[0.0] * cols for _ in range(rows)]
    distract = [[0.0] * cols for _ in range(rows)]
    if motion is not None:
        top = max(max(row) for row in motion)
        if top > 0:
            for r in range(rows):
                for c in range(cols):
                    if motion[r][c] > 0.05 * top:
                        weights[r][c] = moving[r][c]
                    else:
                        distract[r][c] = combined[r][c]
    return _normal(weights), _normal(distract)


def captured(cells, offset, ctx):
    """Share of a cell matrix inside the window: per column for a slide along x, per row for a slide along y."""
    weights = [sum(row[c] for row in cells) for c in range(len(cells[0]))] if ctx["axis"] == 0 else [sum(row) for row in cells]
    cell = ctx["length"] / len(weights)
    return sum(w * max(0.0, min(offset + ctx["win"], (i + 1) * cell) - max(offset, i * cell)) / cell for i, w in enumerate(weights) if w)


# The solver: one shot, positions quantized along the slide, dynamic programming over (position, last move).

def positions(ctx):
    """Offsets of the window along the free axis and the spacing between two of them (0 when the window fills the display)."""
    if ctx["slack"] <= EPS:
        return [0.0], 0.0
    return [ctx["slack"] * p / (POSITIONS - 1) for p in range(POSITIONS)], ctx["slack"] / (POSITIONS - 1)


def _key_tolerance(ctx):
    """How far a key line may leave the solved path: one position step (the solver cannot place a window finer), never less than TOLERANCE.
    Every required frame is still checked on every frame, so a hard region never leaves the window."""
    return max(TOLERANCE * ctx["length"], positions(ctx)[1])


def _kmax(dt, step, lim, count):
    if step == 0:
        return 0
    return count - 1 if lim is None else min(count - 1, int(lim["v"] * dt / step + 1e-9))


def _accel_ok(m_prev, prev_dt, m, dt, step, a):
    return abs(m * step / dt - m_prev * step / prev_dt) <= a * (dt + prev_dt) / 2 + 1e-12


def _move_cost(move, step, length, dead):
    return LAMBDA["move"] * max(0.0, abs(move) * step / length - dead)


def mixes(t0, t1, times):
    """For each sample, the two focus parts around it and the share of the later one: focus moves linearly between part centres."""
    out = []
    for t in times:
        p = min(CHUNKS - 1, max(0.0, (t - t0) * CHUNKS / (t1 - t0) - 0.5))
        c0 = min(int(p), CHUNKS - 2) if CHUNKS > 1 else 0
        out.append((c0, min(c0 + 1, CHUNKS - 1), p - c0 if CHUNKS > 1 else 0.0))
    return out


def _costs(ctx, caps, mix, offsets, reqs, hold):
    """costs[i][p]: what sample i pays at position p; INF where a hard region or a reserved zone is hit. caps[c]: part c's focus per position."""
    count, table = len(offsets), []
    for i, req in enumerate(reqs):
        c0, c1, f = mix[i]
        cap_w = [(1 - f) * a + f * b for a, b in zip(caps[c0][0], caps[c1][0])]
        cap_d = [(1 - f) * a + f * b for a, b in zip(caps[c0][1], caps[c1][1])]
        scale = AUTHORIZED_SCALE if req["authorized"] else 1.0
        zones = [z for _, z in req["zones"]]
        row = []
        for p, o in enumerate(offsets):
            centre = LAMBDA["centre"] * abs((p / (count - 1) if count > 1 else 0.5) - 0.5)
            if hold[i]:
                row.append(centre)
            elif any(not covers(rect, o, ctx) or in_zone(rect, o, ctx, zones) for _, rect in req["hard"]):
                row.append(INF)
            else:
                row.append(centre - LAMBDA["focus"] * scale * cap_w[p] + LAMBDA["distract"] * cap_d[p]
                           + sum(weight * (1 - fraction_covered(rect, o, ctx)) for _, rect, weight in req["soft"])
                           + LAMBDA["safe"] * sum(off_safe(rect, o, ctx) for _, rect in req["hard"])
                           + LAMBDA["aim"] * sum(off_middle(rect, o, ctx) for rect in req["aim"]))
        table.append(row)
    return table


def search(costs, times, step, length, lim, hold, dead):
    """Cheapest admissible path by dynamic programming over (position, last move). lim None drops the speed and acceleration limits.
    Returns (path, cost), or (None, index of the first sample that no path reaches)."""
    n, count = len(costs), len(costs[0])
    dts = [0.0] + [times[i] - times[i - 1] for i in range(1, n)]
    layer = {(p, 0): costs[0][p] for p in range(count) if costs[0][p] < INF}
    if not layer:
        return None, 0
    links = [None]
    for i in range(1, n):
        dt, prev_dt = dts[i], (dts[i - 1] if i > 1 else dts[1])
        kmax = _kmax(dt, step, lim, count)
        reach, link = {}, {}
        for (p, m), value in layer.items():
            for move in ((0,) if hold[i] else range(-kmax, kmax + 1)):
                q = p + move
                if not 0 <= q < count or costs[i][q] >= INF:
                    continue
                if lim is not None and not _accel_ok(m, prev_dt, move, dt, step, lim["a"]):
                    continue
                total = value + costs[i][q] + _move_cost(move, step, length, dead)
                if total < reach.get((q, move), INF):
                    reach[(q, move)], link[(q, move)] = total, (p, m)
        if not reach:
            return None, i
        links.append(link)
        layer = reach
    state = min(layer, key=lambda key: (layer[key], key))
    cost, path = layer[state], [0] * n
    for i in range(n - 1, 0, -1):
        path[i] = state[0]
        state = links[i][state]
    path[0] = state[0]
    return path, cost


def path_cost(path, costs, times, step, length, lim, hold, dead):
    """The cost search minimizes for one path, or None when it breaks a limit, a hold or a hard region (tests compare with it)."""
    n, count, total = len(path), len(costs[0]), 0.0
    dts = [0.0] + [times[i] - times[i - 1] for i in range(1, n)]
    for i in range(n):
        if costs[i][path[i]] >= INF:
            return None
        total += costs[i][path[i]]
        if i == 0:
            continue
        move = path[i] - path[i - 1]
        dt, prev_dt = dts[i], (dts[i - 1] if i > 1 else dts[1])
        m = path[i - 1] - path[i - 2] if i > 1 else 0
        if abs(move) > _kmax(dt, step, lim, count) or (hold[i] and move):
            return None
        if lim is not None and not _accel_ok(m, prev_dt, move, dt, step, lim["a"]):
            return None
        total += _move_cost(move, step, length, dead)
    return total


def hold_flags(reqs, times, hold_seconds):
    """Samples inside an occlusion no longer than hold_seconds keep the window still."""
    flags, start = [], None
    for req, t in zip(reqs, times):
        start = (t if start is None else start) if req["occluded"] else None
        flags.append(bool(req["occluded"]) and t - start <= hold_seconds)
    return flags


def solve(ctx, chunks, mix, times, reqs, hold, limits):
    """Offsets per sample. relaxed: the speed or acceleration limit gave way to a hard region. fail: the first sample no path reaches."""
    offsets, step = positions(ctx)
    caps = [([captured(weights, o, ctx) for o in offsets], [captured(distract, o, ctx) for o in offsets]) for weights, distract in chunks]
    costs = _costs(ctx, caps, mix, offsets, reqs, hold)
    dead = limits["dead_zone"]
    lim = {"v": limits["max_speed"] * ctx["length"], "a": limits["max_acceleration"] * ctx["length"]}
    path, cost = search(costs, times, step, ctx["length"], lim, hold, dead)
    relaxed = False
    if path is None:
        path, cost = search(costs, times, step, ctx["length"], None, hold, dead)
        if path is None:
            return {"fail": cost, "costs": costs, "offsets": offsets}
        relaxed = True
    return {"values": [offsets[p] for p in path], "relaxed": relaxed, "costs": costs, "offsets": offsets}


def path_at(times, values, t):
    """Linear interpolation of values at time t, held before the first and after the last time."""
    k = bisect.bisect_right(times, t)
    if k == 0:
        return values[0]
    if k == len(times):
        return values[-1]
    a, b = k - 1, k
    return values[a] + (values[b] - values[a]) * (t - times[a]) / (times[b] - times[a])


def sample_times(start, end, step, pins):
    """Solver times in a shot: every `step` seconds (at most MAX_SAMPLES of them), and every user pin."""
    gap = max(step, (end - start) / MAX_SAMPLES)
    times = {round(start + k * gap, 6) for k in range(int(math.ceil((end - start) / gap)))}
    times |= {round(p, 6) for p in pins if start <= p < end}
    return sorted(times)


# Keys: the fewest keys whose linear interpolation stays within TOLERANCE of the path and of every required frame.

def _segment(values, ok, a, b, tolerance):
    worst = 0.0
    for k in range(a, b + 1):
        v = values[a] + (values[b] - values[a]) * (k - a) / (b - a)
        error = abs(v - values[k])
        if error > tolerance or not ok(k, v):
            return error, False
        worst = max(worst, error)
    return worst, True


def reduce_keys(values, mandatory, ok, tolerance):
    """Key frame indexes, greedy from the left: each segment reaches as far as it stays exact. Mandatory frames are keys and no
    segment crosses one. Returns (indexes, largest error)."""
    n = len(values)
    if n == 1:
        return [0], 0.0
    must = sorted(set(mandatory) | {0, n - 1})
    keys, worst, a = [0], 0.0, 0
    while a < n - 1:
        limit = next((m for m in must if m > a), n - 1)
        chosen = None
        for b in range(limit, a, -1):
            error, good = _segment(values, ok, a, b, tolerance)
            if good:
                chosen = (b, error)
                break
        if chosen is None:
            chosen = (a + 1, 0.0)            # neighbouring frames: the key is the frame itself
        keys.append(chosen[0])
        worst = max(worst, chosen[1])
        a = chosen[0]
    return keys, worst


def expand(keys, values, count):
    """Per-frame values of keys (values[j] belongs to keys[j]) interpolated as VEGAS does between them; held after the last key."""
    out = [values[-1]] * count
    for j in range(len(keys) - 1):
        a, b = keys[j], keys[j + 1]
        for k in range(a, b + 1):
            out[k] = values[j] + (values[j + 1] - values[j]) * (k - a) / (b - a)
    for k in range(keys[0], keys[-1] + 1):
        if k in keys:
            out[k] = values[keys.index(k)]
    return out


def _frames_ok(freqs, ctx):
    def ok(k, offset):
        req = freqs[k]
        zones = [z for _, z in req["zones"]]
        return all(covers(rect, offset, ctx) and not in_zone(rect, offset, ctx, zones) for _, rect in req["hard"])
    return ok


def missed_count(freqs, offsets, ctx):
    """Required frame-region pairs that the offsets (one per frame) do not hold: (required, missed)."""
    required = missed = 0
    for k, req in enumerate(freqs):
        zones = [z for _, z in req["zones"]]
        for _, rect in req["hard"]:
            required += 1
            if not covers(rect, offsets[k], ctx) or in_zone(rect, offsets[k], ctx, zones):
                missed += 1
    return required, missed


def window_rect(ctx, offset):
    """The display rectangle of a window at offset along the free axis."""
    return (offset, 0.0, ctx["win"], ctx["dh"]) if ctx["axis"] == 0 else (0.0, offset, ctx["dw"], ctx["win"])


def _stored_key(g, ctx, offset):
    """The window at offset as stored pixels, rounded outward to 0.001 px so a key never drops a pixel the solver covered."""
    x, y, w, h = (float(v) for v in stored_rect(g, *window_rect(ctx, offset)))
    x0, y0 = math.floor(x * 1000) / 1000, math.floor(y * 1000) / 1000
    x1, y1 = math.ceil((x + w) * 1000) / 1000, math.ceil((y + h) * 1000) / 1000
    return [x0, y0, round(x1 - x0, 3), round(y1 - y0, 3)]


def _text(seconds):
    return clocks.text(clocks.exact(round(seconds, 6)))


def _flat(weights, distract):
    return {"weights": [round(v, 3) for row in weights for v in row], "distractors": [round(v, 3) for row in distract for v in row]}


def build_shot(ctx, g, shot, regions, chunks, step, limits, demoted=frozenset(), alternatives=True):
    """One shot solved and keyed (no VEGAS, no media): the record kept in the proposal and the measures that judge it."""
    sid, start, end = shot
    fps = ctx["fps"]
    count = int(math.ceil(float((end - start) * fps) - EPS))
    frame_t = [float(start + F(k) / fps) for k in range(count)]
    t0, t1 = float(start), float(end)
    pins = [p for r in regions if r["origin"] == "user" and r["hard"] and r["id"] not in demoted for p in r["times"]]
    review = [r["id"] for r in regions if r["unknown"] and r["id"] not in demoted and (r["span"] is None or (r["span"][0] < t1 and r["span"][1] > t0))]
    times = sample_times(t0, t1, step, pins + [t1 - 1 / float(fps)])     # the last frame is a sample: nothing after it is held blind
    reqs = [requirements(regions, t, demoted) for t in times]
    notes, conflict, alts, keys, measure, split_at = [], [], [], [], {}, []
    slack = ctx["slack"]
    solved = None
    if not any(sum(map(sum, weights)) for weights, _ in chunks) and not any(req["hard"] or req["soft"] for req in reqs):
        notes.append("no subject measured in this shot (still, too small or too low in contrast): the window stays at the centre, a fallback and not a follow")
    if review:
        status = "review"
        notes.insert(0, f"hard region(s) {', '.join(review)} have no position: review before this shot is keyed")   # the reason comes first
        offsets_path = [slack / 2] * len(times)
        measure = {"frames": count, "keys": 0, "reason": "a hard region has no position"}
    else:
        solved = solve(ctx, chunks, mixes(t0, t1, times), times, reqs, hold_flags(reqs, times, limits["hold_seconds"]), limits)
    if solved is not None and "fail" in solved:
        status = "infeasible"
        conflict, why = conflict_at(ctx, reqs[solved["fail"]])
        notes.append(f"no window holds {', '.join(conflict) or 'the required regions'} ({why})")
        offsets_path = [slack / 2] * len(times)
        if alternatives:
            alts = [{"choice": "fit_bars", "matte": True, "note": "the whole picture, letterboxed in the output; not a Pan/Crop"},
                    {"choice": "wider_fit", "matte": True, "note": "the window widens to the span of the required regions, letterboxed; not a Pan/Crop"}]
            for rid in conflict:
                sub = build_shot(ctx, g, shot, regions, chunks, step, limits, frozenset(demoted | {rid}), alternatives=False)
                alts.append({"choice": f"drop:{rid}", "status": sub["status"], "missed": sub["measure"].get("missed"), "keys": len(sub["keys"]),
                             "note": f"{rid} becomes a preference and may leave the frame"})
            alts += [{"choice": "split_layout", "computed": False, "note": "two windows stacked in one output: not computed here"},
                     {"choice": "replacement_shot", "computed": False, "note": "another take of this moment: outside this tool"}]
    elif solved is not None:
        status = "relaxed" if solved["relaxed"] else "solved"
        offsets_path = solved["values"]
        if solved["relaxed"]:
            notes.append("the speed or acceleration limit gave way to a hard region: the path is faster than the limit there")
    if solved is not None and "fail" not in solved:
        values = [path_at(times, offsets_path, t) for t in frame_t]
        freqs = [requirements(regions, t, demoted) for t in frame_t]
        mandatory = {0, count - 1} | {min(count - 1, max(0, round((p - t0) * float(fps)))) for p in pins}
        indexes, worst = reduce_keys(values, mandatory, _frames_ok(freqs, ctx), _key_tolerance(ctx))
        if len(indexes) > MAX_KEYS:
            status = "split"
            # Each piece between two cut times keeps 15 key intervals, so its 16 keys (with its last frame) fit one event.
            # Six decimals name the frame exactly (a frame is 1/60 s or longer, and the proposal snaps each cut to its nearest frame).
            split_at = [f"{float(start + F(indexes[k]) / fps):.6f}" for k in range(MAX_KEYS - 1, len(indexes) - 1, MAX_KEYS - 1)]
            notes.append(f"{len(indexes)} keys are needed, {MAX_KEYS} at most per event: cut at {', '.join(split_at)} and propose again")
        else:
            keys = [{"t": clocks.text(start + F(k) / fps), **dict(zip(("x", "y", "width", "height"), _stored_key(g, ctx, values[k])))} for k in indexes]
        kept = expand(indexes, [values[k] for k in indexes], count)
        required, missed = missed_count(freqs, kept, ctx)
        # a split shot delivers no keys: its frames count as missed, the solver's own miss is kept apart
        measure = {"frames": count, "required": required, "missed": required if status == "split" else missed, "solver_missed": missed, "keys": len(keys),
                   "keys_needed": len(indexes), "error": round(worst / ctx["length"], 6)}
        dead = limits["dead_zone"] * ctx["length"]
        vs = offsets_path
        measure["samples"] = len(times)
        measure["jitter"] = round(sum(abs(vs[i + 1] - 2 * vs[i] + vs[i - 1]) for i in range(1, len(vs) - 1)) / (len(vs) - 2) / ctx["length"], 5) if len(vs) > 2 else 0.0
        ideal = [solved["offsets"][min(range(len(row)), key=row.__getitem__)] for row in solved["costs"]]
        measure["overshoot"] = round(max(max(0.0, abs(vs[i] - ideal[i]) - dead) for i in range(len(vs))) / ctx["length"], 5)
        measure["max_move"] = round(max((abs(vs[i] - vs[i - 1]) / (times[i] - times[i - 1]) for i in range(1, len(vs))), default=0.0) / ctx["length"], 5)
        if split_at:
            measure["split_at"] = split_at
    if solved is not None and "fail" in solved or status == "infeasible":
        freqs = [requirements(regions, t, demoted) for t in frame_t]
        required, missed = missed_count(freqs, [slack / 2] * count, ctx)
        measure = {"frames": count, "required": required, "missed": missed, "keys": 0}
    if status not in ("review", "matte"):
        freqs = [requirements(regions, t, demoted) for t in frame_t]
        measure["centre_missed"] = missed_count(freqs, [slack / 2] * count, ctx)[1]
        measure["fixed_missed"] = min(missed_count(freqs, [o] * count, ctx)[1] for o in positions(ctx)[0])
    samples = [{"t": _text(t), "u": round(min(1.0, max(0.0, o / slack)), 4) if slack > EPS else 0.0} for t, o in zip(times, offsets_path)]
    return {"id": sid, "start": clocks.text(start), "end": clocks.text(end), "status": status, "matte": False, "samples": samples, "keys": keys,
            "focus": {"chunks": [_flat(weights, distract) for weights, distract in chunks]},
            "conflict": conflict, "alternatives": alts, "measure": measure, "notes": notes}


def totals(shots):
    """Proposal metrics and baselines summed over shots; a missing measure stays null with its reason."""
    rows = [s["measure"] for s in shots if "required" in s["measure"]]
    required, missed = sum(m["required"] for m in rows), sum(m["missed"] for m in rows)
    moved = [m for m in rows if "max_move" in m]
    samples = sum(m["samples"] for m in moved)
    metrics = {"required_frames": required, "missed_frames": missed, "coverage": round(1 - missed / required, 4) if required else None,
               "keys": sum(s["measure"].get("keys_needed", len(s["keys"])) for s in shots), "unsolved_shots": sum(1 for s in shots if s["status"] in ("infeasible", "review", "split")),
               "relaxed_shots": sum(1 for s in shots if s["status"] == "relaxed"), "matte_shots": sum(1 for s in shots if s["matte"] or s["status"] == "matte"),
               "max_movement": max((m["max_move"] for m in moved), default=None),
               "jitter": round(sum(m["jitter"] * m["samples"] for m in moved) / samples, 5) if samples else None,
               "overshoot": max((m["overshoot"] for m in moved), default=None), "max_error": max((m["error"] for m in rows if "error" in m), default=None)}
    baselines = {"centre_missed": sum(m.get("centre_missed", 0) for m in rows), "fixed_missed": sum(m.get("fixed_missed", 0) for m in rows), "required_frames": required}
    baselines["coverage_centre"] = round(1 - baselines["centre_missed"] / required, 4) if required else None
    baselines["coverage_fixed"] = round(1 - baselines["fixed_missed"] / required, 4) if required else None
    return metrics, baselines


# Actions

def _source_identity(path):
    stat = Path(path).stat()
    return {"path": str(path), "bytes": stat.st_size, "modified_ns": str(stat.st_mtime_ns)}


def _context(doc):
    """The geometry, window, regions and fps a stored proposal was made with."""
    geo, fmt = doc["geometry"], doc["format"]
    g = geometry(geo["width"], geo["height"], geo["rotation"], geo["pixel_aspect"])
    ctx = frame_window(g, fmt["width"], fmt["height"])
    ctx["fps"] = clocks.rate(geo["rate"])
    return g, ctx, regions_norm(doc["regions"], g)


def _focus(path, cache, start, end, fps):
    """The focus of each part of a shot: one grid per part, measured on the part's middle frame (motion needs its neighbour)."""
    span = float(end) - float(start)
    parts = max(1, min(CHUNKS, int(math.ceil(span * float(fps)))))
    cells = []
    for k in range(parts):
        at = min(float(start) + (k + 0.5) * span / parts, float(end) - 1 / float(fps))
        cells.append(focus_cells(media.frame_stats(path, cache, [round(max(float(start), at), 6)], grid=GRID)["grid"]))
    return cells + [cells[-1]] * (CHUNKS - parts)


def _proposal(call, request, progress, cancelled):
    path = request["path"]
    cache = call.cache
    clock = analysis.clock(path, cache)
    video = clock["video"]
    if video is None or clock["duration"] is None or not video["width"] or not video["height"]:
        raise ToolError("The file has no video stream, picture size or known duration: reframe needs all three.")
    if video["rate"] is None:
        raise ToolError("The video has no frame rate; reframe keys are placed on frames and need one.")
    fps = clocks.rate(video["rate"])
    notes = []
    if video["variable"]:
        notes.append("variable frame rate: the proposal is kept for review, but compile refuses it until the source has a constant rate")
    file_rotation, file_pixel_aspect = video["rotation"], video["par"]
    rotation, pixel_aspect = request.get("rotation", file_rotation), request.get("pixel_aspect", file_pixel_aspect)
    if rotation != file_rotation:
        notes.append(f"rotation {rotation} comes from the request; the file's own display matrix says {file_rotation}")
    if str(pixel_aspect) != file_pixel_aspect:
        notes.append(f"pixel aspect {pixel_aspect} comes from the request; the file says {file_pixel_aspect}")
    g = geometry(video["width"], video["height"], rotation, pixel_aspect)
    name = request["format"]["name"]
    ow, oh = output_size(name, request["format"].get("width"))
    ctx = frame_window(g, ow, oh)
    ctx["fps"] = fps
    duration = clocks.exact(clock["duration"])
    if "cuts" in request:
        cuts = [clocks.exact(c) for c in request["cuts"]]
    else:
        found = media.detect(path, cache, "scenes")
        if found["truncated"]:
            raise ToolError(f"Scene detection stopped at its cap ({found['count']} changes): give the cuts in cuts.")
        cuts = [clocks.exact(c["time"]) for c in found["changes"]]
    snapped = [(c, round(c * fps) / fps) for c in cuts]   # a shot starts on a frame: its keys sit on frames
    notes += [f"cut {clocks.text(c)} moved to frame {clocks.text(s)}" for c, s in snapped if abs(c - s) > F(1, 2000)]
    cuts = [s for _, s in snapped]
    points = sorted({F(0), duration} | {c for c in cuts if 0 < c < duration})
    shots = [(f"s{k + 1:03d}", a, b) for k, (a, b) in enumerate(zip(points, points[1:]))]
    if len(shots) > MAX_SHOTS:
        raise ToolError(f"{len(shots)} shots: one proposal takes {MAX_SHOTS} at most; give fewer cuts or split the source.")
    regions = regions_norm(request.get("regions", []), g)
    limits = {**DEFAULT_LIMITS, **request.get("limits", {})}
    step = request.get("step", 0.5)
    records = []
    for index, shot in enumerate(shots):
        if cancelled():
            raise ToolError("Cancelled before the proposal was stored: nothing was written.")
        progress("shots", index, len(shots))
        records.append(build_shot(ctx, g, shot, regions, _focus(path, cache, shot[1], shot[2], fps), step, limits))
    if sum(len(r["samples"]) for r in records) > MAX_TOTAL_SAMPLES:
        raise ToolError("Too many solver samples for one proposal: give fewer or longer shots, or a larger step.")
    metrics, baselines = totals(records)
    centred = [r["id"] for r in records if any(note.startswith("no subject measured") for note in r["notes"])]
    if centred:
        notes.append(f"shots with no subject measured (window at the centre, not a follow): {', '.join(centred)}")
    unknown = [r["id"] for r in regions if r["unknown"]]
    if unknown:
        notes.append(f"regions without a position: {', '.join(unknown)}")
    fields = {"source": _source_identity(path), "geometry": {"width": video["width"], "height": video["height"], "rotation": rotation,
                                                             "pixel_aspect": str(pixel_aspect), "rate": f"{fps.numerator}/{fps.denominator}",
                                                             "display_width": clocks.text(g["display"][0]), "display_height": clocks.text(g["display"][1]),
                                                             "variable_rate": bool(video["variable"])},
              "format": {"name": name, "identity": IDENTITY[name], "width": ow, "height": oh}, "limits": {key: limits[key] for key in LIMIT_NAMES},
              "step": step, "grid": {"columns": GRID[0], "rows": GRID[1]}, "regions": request.get("regions", []), "shots": records,
              "metrics": metrics, "baselines": baselines, "review": notes, "choices": []}
    if len(json.dumps(fields, separators=(",", ":"))) > MAX_BYTES:
        raise ToolError("The proposal would exceed 256 KiB: give fewer shots, fewer regions or a larger step.")
    return fields


def _store_proposal(call, request, progress, cancelled):
    fields = _proposal(call, request, progress, cancelled)
    written = call.put("reframe", fields)
    unsolved = [{"shot": s["id"], "status": s["status"], "conflict": s["conflict"], "alternatives": [a["choice"] for a in s["alternatives"]],
                 "split_at": s["measure"].get("split_at", [])} for s in fields["shots"] if s["status"] in ("infeasible", "review", "split")]
    return {"proposal": written["id"], "format": fields["format"],
            "shots": {"total": len(fields["shots"]), "solved": sum(1 for s in fields["shots"] if s["status"] in ("solved", "relaxed"))},
            "unsolved": unsolved[:20], "unsolved_count": len(unsolved), "metrics": fields["metrics"], "baselines": fields["baselines"], "review": fields["review"][:10],
            "next": "inspect {proposal} lists every unsolved shot; a split shot needs the cuts in split_at, then propose again; alternatives {proposal, shot, choose} for an unsolved shot; compile {proposal, plan} for an edit plan"}


def run_propose(call, request):
    if request.get("background"):
        return call.job("reframe proposal", lambda progress, cancelled: _store_proposal(call, request, progress, cancelled), 3600)
    return _store_proposal(call, request, lambda *_: None, lambda: False)


def _matrices(part, rows, cols):
    """A stored focus part back as (weights, distractors) matrices."""
    return ([part["weights"][r * cols:(r + 1) * cols] for r in range(rows)], [part["distractors"][r * cols:(r + 1) * cols] for r in range(rows)])


def _picture_share(ctx, shown_w, shown_h):
    """The share of the output frame a letterboxed picture of this size covers: it fits, so its area over the frame's."""
    frame = ctx["win"] / ctx["dh"] if ctx["axis"] == 0 else ctx["dw"] / ctx["win"]   # the output's width over its height
    shown = shown_w / shown_h
    return round(min(frame / shown, shown / frame), 4)


def _matte_shot(ctx, shot, regions, chunks, choice):
    """A shot shown with bars: the whole picture (fit_bars) or the span of its required regions (wider_fit). Never compiled. The shown
    extent holds every required source region, so coverage is counted against it; a matte has no path, so its movement is zero."""
    sid, start, end = shot
    count = int(math.ceil(float((end - start) * ctx["fps"]) - EPS))
    note = "the whole picture, letterboxed" if choice == "fit_bars" else "the window is the span of the required regions, letterboxed"
    lo, hi = 0.0, ctx["length"]
    if choice == "wider_fit":
        boxes = []
        for r in regions:
            if r["hard"] and r["domain"] == "source" and not r["unknown"]:
                boxes += [r["rect"]] if r["rect"] else [p[1:5] for p in r["points"]]
        if boxes:
            spans = [(b[0], b[0] + b[2]) if ctx["axis"] == 0 else (b[1], b[1] + b[3]) for b in boxes]
            lo, hi = min(s for s, _ in spans), max(e for _, e in spans)
            note += f" ({round((hi - lo) / ctx['length'], 4)} of the slide axis)"
    shown = (hi - lo, ctx["dh"]) if ctx["axis"] == 0 else (ctx["dw"], hi - lo)
    frame_t = [float(start + F(k) / ctx["fps"]) for k in range(count)]
    freqs = [requirements(regions, t) for t in frame_t]
    required = missed = 0
    for req in freqs:
        for _, rect in req["hard"]:
            required += 1
            a0, a1 = (rect[0], rect[0] + rect[2]) if ctx["axis"] == 0 else (rect[1], rect[1] + rect[3])
            missed += a0 < lo - EPS or a1 > hi + EPS
    centre = missed_count(freqs, [ctx["slack"] / 2] * count, ctx)[1]
    fixed = min(missed_count(freqs, [o] * count, ctx)[1] for o in positions(ctx)[0])
    measure = {"frames": count, "required": required, "missed": missed, "coverage": round(1 - missed / required, 4) if required else None,
               "keys": 0, "picture_share": _picture_share(ctx, *shown), "samples": count, "jitter": 0.0, "max_move": 0.0, "overshoot": 0.0,
               "centre_missed": centre, "fixed_missed": fixed,
               "not_measured": "letterboxed: reserved output zones (captions, titles) are not checked against the picture"}
    return {"id": sid, "start": clocks.text(start), "end": clocks.text(end), "status": "matte", "matte": True, "samples": [], "keys": [],
            "focus": {"chunks": [_flat(weights, distract) for weights, distract in chunks]},
            "conflict": [], "alternatives": [], "measure": measure, "notes": [note]}


def run_alternatives(call, request):
    doc, info = call.document(request["proposal"], "reframe")
    if info.get("superseded_by"):
        raise ToolError(f"Proposal {request['proposal']} is superseded by {info['superseded_by']}: choose in the newer one.")
    shot = next((s for s in doc["shots"] if s["id"] == request["shot"]), None)
    if shot is None:
        raise ToolError(f"Proposal {request['proposal']} has no shot {request['shot']}.")
    offered = [a["choice"] for a in shot["alternatives"] if a.get("computed", True)] if shot["status"] == "infeasible" else []
    choose = request["choose"]
    if choose not in offered:
        raise ToolError(f"{choose} is not an alternative of shot {shot['id']} (status {shot['status']}); offered: {', '.join(offered) or 'none'}.")
    g, ctx, regions = _context(doc)
    cols, rows = doc["grid"]["columns"], doc["grid"]["rows"]
    chunks = [_matrices(part, rows, cols) for part in shot["focus"]["chunks"]]
    shot_tuple = (shot["id"], clocks.exact(shot["start"]), clocks.exact(shot["end"]))
    if choose.startswith("drop:"):
        new = build_shot(ctx, g, shot_tuple, regions, chunks, doc["step"], doc["limits"], frozenset({choose[5:]}), alternatives=False)
    else:
        new = _matte_shot(ctx, shot_tuple, regions, chunks, choose)
    shots = [new if s["id"] == shot["id"] else s for s in doc["shots"]]
    metrics, baselines = totals(shots)
    choices = doc["choices"] + [{"shot": shot["id"], "choice": choose, **({"reason": request["reason"]} if "reason" in request else {})}]
    fields = {key: doc[key] for key in REFRAME_FIELDS}
    fields.update({"shots": shots, "choices": choices, "metrics": metrics, "baselines": baselines})
    written = call.put("reframe", fields, supersedes=request["proposal"])
    return {"proposal": written["id"], "supersedes": request["proposal"], "shot": shot["id"], "choice": choose, "status": new["status"],
            "keys": len(new["keys"]), "measure": new["measure"], "metrics": metrics}


def _plan_fields(plan, **changes):
    """A copy of an edit plan's fields (stored header and bookkeeping left out), with changes."""
    fields = {key: copy.deepcopy(plan[key]) for key in PLAN_FIELDS if key in plan}
    fields.update(changes)
    return fields


def _plan_document(call, plan_id):
    plan, info = call.document(plan_id, "edit_plan")
    if info.get("superseded_by"):
        raise ToolError(f"Plan {plan_id} is superseded by {info['superseded_by']}: use the newer plan.")
    return plan


def _same_media(source, identity):
    return os.path.normcase(str(Path(source["path"]))) == os.path.normcase(identity["path"]) and str(source.get("bytes")) == str(identity["bytes"])


def _item_keys(item, plan_rate, g, ctx, regions, shots, samples):
    """Crop keys of one plan item (frame offsets from its start) and their report, or (None, reason). Every frame is checked after reduction."""
    frames = item["frames"]
    step_src = clocks.exact(item.get("speed", 1)) / plan_rate
    t_in = clocks.exact(item.get("in", "0"))
    times = [t_in + k * step_src for k in range(frames)]
    starts = [clocks.exact(s["start"]) for s in shots]
    ends = [clocks.exact(s["end"]) for s in shots]
    shot_of = []
    for t in times:
        k = bisect.bisect_right(starts, t) - 1
        if k < 0 or t >= ends[k]:
            return None, f"source time {clocks.text(t)} is not covered by the proposal"
        shot_of.append(k)
    for k in sorted(set(shot_of)):
        if shots[k]["status"] not in ("solved", "relaxed"):
            return None, f"shot {shots[k]['id']} is {shots[k]['status']}"
    values = [path_at(samples[k][0], samples[k][1], float(t)) for t, k in zip(times, shot_of)]
    freqs = [requirements(regions, float(t)) for t in times]
    ok = _frames_ok(freqs, ctx)
    pins = [p for r in regions if r["origin"] == "user" and r["hard"] for p in r["times"] if float(times[0]) <= p <= float(times[-1])]
    mandatory = {0, frames - 1} | {min(frames - 1, max(0, round((p - float(t_in)) / float(step_src)))) for p in pins}
    mandatory |= {f for f in range(1, frames) if shot_of[f] != shot_of[f - 1]} | {f - 1 for f in range(1, frames) if shot_of[f] != shot_of[f - 1]}
    tolerance = _key_tolerance(ctx)
    indexes, worst = reduce_keys(values, mandatory, ok, tolerance)
    if len(indexes) > MAX_KEYS:
        return None, f"needs {len(indexes)} keys, {MAX_KEYS} at most: split the item"
    expanded = expand(indexes, [values[k] for k in indexes], frames)
    for k in range(frames):
        if abs(expanded[k] - values[k]) > tolerance or not ok(k, expanded[k]):
            return None, f"frame {k} fails the check after reduction"
    keys = [{"frame": k, **dict(zip(("x", "y", "width", "height"), _stored_key(g, ctx, values[k]))), "interpolation": "linear"} for k in indexes]
    return keys, {"frames": frames, "keys": len(keys), "max_error": round(worst / ctx["length"], 6)}


def run_compile(call, request):
    doc, info = call.document(request["proposal"], "reframe")
    if info.get("superseded_by"):
        raise ToolError(f"Proposal {request['proposal']} is superseded by {info['superseded_by']}: compile the newer one.")
    plan = _plan_document(call, request["plan"])
    current = _source_identity(doc["source"]["path"])
    if current["bytes"] != doc["source"]["bytes"] or current["modified_ns"] != doc["source"]["modified_ns"]:
        raise ToolError("The media changed since the proposal was made: propose again before compiling.")
    fmt = doc["format"]
    if doc["geometry"].get("variable_rate"):
        raise ToolError("The source has a variable frame rate: keys cannot sit on exact frames. Transcode the source to a constant rate, then propose again.")
    if (plan["timeline"]["width"], plan["timeline"]["height"]) != (fmt["width"], fmt["height"]):
        raise ToolError(f"The plan is {plan['timeline']['width']}x{plan['timeline']['height']}; this proposal is {fmt['name']} {fmt['width']}x{fmt['height']}. "
                        "Fork the plan with formats first.")
    g, ctx, regions = _context(doc)
    plan_rate = clocks.rate(plan["timeline"]["rate"])
    samples = [([float(clocks.exact(p["t"])) for p in s["samples"]], [p["u"] * ctx["slack"] for p in s["samples"]]) for s in doc["shots"]]
    sources = {s["key"]: s for s in plan["sources"]}
    wanted = request.get("items")
    known = {item["id"] for item in plan["items"]}
    missing = [i for i in wanted or [] if i not in known]
    if missing:
        raise ToolError(f"The plan has no item {', '.join(missing)}.")
    items = copy.deepcopy(plan["items"])
    heard = {track["key"] for track in plan["tracks"] if track["type"] == "audio"}
    compiled, skipped, refused = [], [], []
    for item in items:
        if wanted is not None and item["id"] not in wanted:
            continue
        source = sources.get(item.get("source"))
        if item["kind"] != "clip":
            skipped.append({"item": item["id"], "why": f"kind {item['kind']} takes no crop"})
        elif item["track"] in heard:
            if wanted is not None:
                skipped.append({"item": item["id"], "why": "a sound clip takes no crop"})
        elif source is None or not _same_media(source, doc["source"]):
            skipped.append({"item": item["id"], "why": "its source is not the proposal's media"})
        elif "ramp" in item:
            skipped.append({"item": item["id"], "why": "a speed ramp has no linear source time: not compiled"})
        elif item.get("crop") and not item.get("crop_replaces"):
            refused.append(f"{item['id']} already has crop keys: set crop_replaces to replace them")
        else:
            keys, detail = _item_keys(item, plan_rate, g, ctx, regions, doc["shots"], samples)
            if keys is None and detail.startswith("needs"):
                refused.append(f"{item['id']} {detail}")
            elif keys is None:
                skipped.append({"item": item["id"], "why": detail})
            else:
                item["crop"] = keys
                compiled.append({"item": item["id"], **detail})
    if refused:
        raise ToolError("Nothing was written: " + "; ".join(refused))
    if not compiled:
        raise ToolError(f"Nothing to compile: {json.dumps(skipped)}")
    history = plan.get("history", [])
    if len(history) >= 200:
        raise ToolError("The plan's history is full (200 entries): start a new plan from this one.")
    fields = _plan_fields(plan, items=items, inputs={**plan["inputs"], "parent": request["plan"], "reframe": request["proposal"]},
                          history=history + [{"what": "reframe keys", "why": f"{len(compiled)} item(s) for {fmt['name']} {fmt['width']}x{fmt['height']}", "from": request["plan"]}])
    written = call.put("edit_plan", fields)
    return {"plan": written["id"], "parent": request["plan"], "compiled": compiled, "skipped": skipped,
            "next": "verify {path, proposal} on a render of this plan"}


def run_formats(call, request):
    plan = _plan_document(call, request["plan"])
    names = [f["name"] for f in request["formats"]]
    if len(set(names)) != len(names):
        raise ToolError("Each format may appear once.")
    forks = []
    for entry in request["formats"]:
        ow, oh = output_size(entry["name"], entry.get("width"))
        identity = IDENTITY[entry["name"]]
        # crop keys were solved for the parent's frame: a fork drops them, and compile solves them again at its own size
        items = copy.deepcopy(plan["items"])
        stripped = [item["id"] for item in items if "crop" in item]
        for item in items:
            item.pop("crop", None)
            item.pop("crop_replaces", None)
        written = call.put("edit_plan", _plan_fields(
            plan, title=f"{plan['title']} - {identity}"[:4096], purpose="format", timeline={**plan["timeline"], "width": ow, "height": oh},
            items=items, inputs={**plan["inputs"], "parent": request["plan"], "variant": identity},
            history=plan.get("history", []) + [{"what": "format fork", "why": f"{entry['name']} {ow}x{oh}; Pan/Crop scales the crop to the timeline size", "from": request["plan"]}]))
        forks.append({"format": entry["name"], "plan": written["id"], "width": ow, "height": oh, "stripped_crop": stripped})
    return {"parent": request["plan"], "forks": forks, "next": "propose per format, then compile {proposal, plan: fork}",
            "render": "template choice checked by vegas_preflight (renderer and template): ask for each fork's width x height; nothing here checks the template"}


def _patch(path, at, rect):
    """A gray PATCH x PATCH picture of a rectangle (pixels) in the frame at `at` seconds; None when no frame decodes there."""
    x, y, w, h = (round(v) for v in rect)
    if w < 2 or h < 2:
        return None
    command = [media._tool("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error", "-ss", f"{max(0.0, at):.6f}", "-i", str(path), "-frames:v", "1",
               "-vf", f"crop={w}:{h}:{x}:{y},scale={PATCH}:{PATCH},format=gray", "-f", "rawvideo", "-"]
    try:
        done = media._run(command, 60)
    except ToolError:
        return None
    return done.stdout if len(done.stdout) == PATCH * PATCH else None


def _window_at(shot, t):
    """The stored crop (x, y, width, height) that a shot's keys give at source second t, linear between keys as VEGAS interpolates them."""
    keys = shot["keys"]
    times = [float(clocks.exact(k["t"])) for k in keys]
    return [path_at(times, [k[name] for k in keys], t) for name in ("x", "y", "width", "height")]


def _pixel_checks(doc, plan, g, regions, render, size, problems):
    """Each declared hard subject in the render against the same region of the source, at every shot cut of the plan's clips and at
    sampled frames. The region's place in the render comes from the shot's keys; the two patches must look alike. A subject that is not
    there is a problem; a check that cannot decode is named, never counted as located."""
    rate, native = clocks.rate(plan["timeline"]["rate"]), clocks.rate(doc["geometry"]["rate"])
    sources = {s["key"]: s for s in plan["sources"]}
    source_path = doc["source"]["path"]
    heard = {track["key"] for track in plan["tracks"] if track["type"] == "audio"}
    rows, unmapped, over = [], 0, 0
    for item in plan["items"]:
        source = sources.get(item.get("source"))
        if item["kind"] != "clip" or item["track"] in heard or source is None or not _same_media(source, doc["source"]):
            continue
        frames, step, t_in = item["frames"], clocks.exact(item.get("speed", 1)) / rate, clocks.exact(item.get("in", "0"))
        picks = {0, frames // 2, frames - 1}
        for shot in doc["shots"]:
            for edge in (clocks.exact(shot["start"]), clocks.exact(shot["end"])):
                cut = math.ceil((edge - t_in) / step)
                picks |= {cut - 1, cut}
        for f in sorted(p for p in picks if 0 <= p < frames):
            ts = t_in + f * step
            shot = next((s for s in doc["shots"] if s["status"] in ("solved", "relaxed") and s["keys"]
                         and clocks.exact(s["start"]) <= ts < clocks.exact(s["end"])), None)
            if shot is None:
                unmapped += 1
                continue
            render_t = F(item["start"] + f) / rate
            wx, wy, ww, wh = _window_at(shot, float(ts))
            for region in regions:
                at = region_at(region, float(ts)) if region["domain"] == "source" and region["hard"] else None
                if at is None or not at[1]:
                    continue
                if len(rows) >= PIXEL_CHECKS:
                    over += 1
                    continue
                sx, sy, sw, sh = stored_rect(g, *at[0])
                px, py, pw, ph = (sx - wx) / ww * size[0], (sy - wy) / wh * size[1], sw / ww * size[0], sh / wh * size[1]
                row = {"shot": shot["id"], "t": clocks.text(render_t), "source_t": clocks.text(ts), "region": region["id"]}
                if px < -0.5 or py < -0.5 or px + pw > size[0] + 0.5 or py + ph > size[1] + 0.5:
                    rows.append({**row, "located": False, "why": "the window does not hold the region at this frame"})
                    problems.append({**row, "axis": "subject_pixels", "message": "the declared subject is outside the window at this frame"})
                    continue
                # FFmpeg returns the first frame that starts at or after the time it is given: half a frame early names one frame, also at a cut.
                shown = (math.floor(ts * native) - F(1, 2)) / native
                left, right = _patch(source_path, float(shown), (sx, sy, sw, sh)), _patch(render, float(render_t - F(1, 2) / rate), (px, py, pw, ph))
                if left is None or right is None:
                    rows.append({**row, "located": None, "why": "no frame decoded at this time"})
                    continue
                if _blank(left) and _alike_beside(source_path, float(shown), (sx, sy, sw, sh), left, doc["geometry"]["width"]):
                    rows.append({**row, "located": None, "flat": True, "why": "blank in the source and alike its surround (or none to compare): no subject to match"})
                    continue
                score = round(ssim(left, right, PATCH, PATCH), 4)
                rows.append({**row, "ssim": score, "located": score >= PATCH_SAME})
                if score < PATCH_SAME:
                    problems.append({**row, "axis": "subject_pixels", "message": f"the declared subject is not where the window puts it in the render (SSIM {score})"})
    return {"checked": sum(1 for r in rows if r["located"] is not None), "located": sum(1 for r in rows if r["located"] is True),
            "not_located": [r for r in rows if r["located"] is False][:20], "undecoded": sum(1 for r in rows if r["located"] is None and not r.get("flat")),
            "no_structure": sum(1 for r in rows if r.get("flat")), "unmapped_frames": unmapped, "not_checked_over_limit": over, "threshold_ssim": PATCH_SAME,
            "not_sampled": "uncertain tracking spans (relaxed shots) are sampled only at their cuts",
            "measure": f"SSIM of {PATCH}x{PATCH} gray patches; the threshold is provisional, not calibrated on footage"}


def _blank(patch):
    return max(patch) - min(patch) < FLAT


def _alike_beside(path, at, rect, patch, width):
    """True when a blank source patch has the level of the patch beside it (or none beside it decodes): a flat region on a flat
    background is no evidence, while a solid subject differs from its surround."""
    x, y, w, h = rect
    beside = x - w if x - w >= 0 else x + w
    other = _patch(path, at, (beside, y, w, h)) if beside + w <= width else None
    return other is None or abs(sum(patch) - sum(other)) < FLAT * len(patch)


def run_verify(call, request):
    doc, info = call.document(request["proposal"], "reframe")
    if info.get("superseded_by"):
        raise ToolError(f"Proposal {request['proposal']} is superseded by {info['superseded_by']}.")
    cache = call.cache
    render = media.info(request["path"], cache)
    video = next((s for s in render["streams"] if s["type"] == "video"), None)
    if video is None or not video.get("width"):
        raise ToolError("The render has no video stream.")
    fmt = doc["format"]
    width, height = video["width"], video["height"]
    problems = []
    if (width, height) != (fmt["width"], fmt["height"]):
        problems.append({"axis": "geometry", "message": f"render is {width}x{height}, the proposal declares {fmt['width']}x{fmt['height']}: a template resize changes the crop"})
    g, ctx, regions = _context(doc)
    checked = outside = 0
    for shot in doc["shots"]:
        if shot["status"] not in ("solved", "relaxed") or not shot["keys"]:
            continue
        key_t = [float(clocks.exact(k["t"])) for k in shot["keys"]]
        boxes = []
        for k in shot["keys"]:
            (x0, y0), (x1, y1) = to_display(g, k["x"], k["y"]), to_display(g, k["x"] + k["width"], k["y"] + k["height"])
            boxes.append((float(min(x0, x1)), float(min(y0, y1)), float(max(x0, x1)), float(max(y0, y1))))
        for t in sorted({key_t[0] + (key_t[-1] - key_t[0]) * f / 8 for f in range(9)}):
            wx0, wy0, wx1, wy1 = (path_at(key_t, [b[i] for b in boxes], t) for i in range(4))
            when = clocks.text(clocks.exact(round(t, 6)))
            if wx0 < -EPS or wy0 < -EPS or wx1 > ctx["dw"] + EPS or wy1 > ctx["dh"] + EPS:
                problems.append({"shot": shot["id"], "t": when, "axis": "picture", "message": "the window leaves the display"})
            for r in regions:
                at = region_at(r, t) if r["domain"] == "source" and r["hard"] else None
                if at is None or not at[1]:
                    continue
                x, y, w, h = at[0]
                checked += 1
                px = [(x - wx0) / (wx1 - wx0) * width, (y - wy0) / (wy1 - wy0) * height, (x + w - wx0) / (wx1 - wx0) * width, (y + h - wy0) / (wy1 - wy0) * height]
                if px[0] < SAFE * width or px[2] > (1 - SAFE) * width or px[1] < SAFE * height or px[3] > (1 - SAFE) * height:
                    outside += 1
                    problems.append({"shot": shot["id"], "t": when, "axis": "subject", "region": r["id"], "message": "subject leaves the safe area of the output"})
    for r in regions:
        if r["domain"] == "output" and r["rect"] is not None:
            x, y, w, h = r["rect"]
            if x < SAFE or y < SAFE or x + w > 1 - SAFE or y + h > 1 - SAFE:
                problems.append({"region": r["id"], "axis": "title", "message": f"{r['kind']} extends past the safe area of the output"})
    pixels = {"checked": 0, "reason": "give plan: a render time is matched to a source time only through the plan's clips"}
    plan = _plan_document(call, request["plan"]) if request.get("plan") else None
    if plan is not None:
        pixels = _pixel_checks(doc, plan, g, regions, request["path"], (width, height), problems)
    times = [float(render["duration"]) * f for f in (0.25, 0.5, 0.75)] if render.get("duration") else []
    black = [round(f["black_percent"], 2) for f in media.frame_stats(request["path"], cache, times)["frames"]] if times else []
    basis = ("declared geometry and the render's pixels (see pixels)" if plan is not None else
             "declared geometry: subject checks come from the proposal's keys, not the render's pixels; give plan to check pixels")
    counts, declared = {"problem_count": len(problems), "subject_checks": checked, "subject_outside_safe": outside}, {}
    if plan is None:   # declared keys, not the render's pixels: these counts sit under declared_geometry, not as render checks
        counts, declared = dict.fromkeys(counts), {"declared_geometry": {"problem_count": len(problems), "subject_checks": checked, "subject_outside_safe": outside}}
    result = {"basis": basis, "render": {"width": width, "height": height}, "expected": {"width": fmt["width"], "height": fmt["height"]},
              "geometry_ok": not any(p["axis"] == "geometry" for p in problems), "problems": problems[:20], **counts, **declared, "pixels": pixels,
              "measured": {"black_percent": black, "sample_times_s": [round(t, 3) for t in times]},
              "readability": {"measured": None, "human_review": True, "reason": "legibility of captions and titles needs a person on the render"}}
    if plan is not None:
        result["plan"] = {"width": plan["timeline"]["width"], "height": plan["timeline"]["height"],
                          "matches_format": (plan["timeline"]["width"], plan["timeline"]["height"]) == (fmt["width"], fmt["height"])}
    return result


def _shot_row(shot):
    m = shot["measure"]
    required, missed = m.get("required"), m.get("missed")
    return {"shot": shot["id"], "start": shot["start"], "end": shot["end"], "status": shot["status"], "solved": shot["status"] in ("solved", "relaxed"),
            "reason": shot["notes"][0] if shot["notes"] else None, "conflict": shot["conflict"], "coverage_loss": round(missed / required, 4) if required else None,
            "missed": missed, "required": required, "keys": m.get("keys_needed", len(shot["keys"])), "max_move": m.get("max_move"),
            "alternatives": [a["choice"] for a in shot["alternatives"]]}


def run_inspect(call, request):
    doc, info = call.document(request["proposal"], "reframe")
    head = {"proposal": request["proposal"], **({"superseded_by": info["superseded_by"]} if "superseded_by" in info else {})}
    if "shot" in request:
        shot = next((s for s in doc["shots"] if s["id"] == request["shot"]), None)
        if shot is None:
            raise ToolError(f"Proposal {request['proposal']} has no shot {request['shot']}.")
        return {**head, "shot": {**_shot_row(shot), "samples": shot["samples"], "keys": shot["keys"], "notes": shot["notes"], "measure": shot["measure"]}}
    rows = [_shot_row(s) for s in doc["shots"]]
    unsolved = [{"shot": r["shot"], "status": r["status"], "reason": r["reason"]} for r in rows if not r["solved"]]
    return {**head, "format": doc["format"], "metrics": doc["metrics"], "baselines": doc["baselines"], "unsolved": unsolved,
            **call.page("rows", rows, request["proposal"]),
            "next": "alternatives {proposal, shot, choose} for an unsolved shot; compile {proposal, plan} to apply the keys"}


ACTIONS = {
    "inspect": Action(run_inspect, INSPECT, "Read a proposal: each shot's status, reason, coverage loss, movement and key count; one shot in full with shot.",
                      access="read", example={"proposal": "0123456789abcdef", "shot": "s001"}, pages="rows",
                      conditions=("Every shot that is not solved or relaxed is listed in unsolved; matte shots are not Pan/Crop.",)),
    "propose": Action(run_propose, PROPOSE, "Crop path per shot for one output format, with keys inside VEGAS limits; stores a reframe proposal.",
                      access="index", example={"path": "D:\\Media\\gameplay.mp4", "format": {"name": "9:16"},
                                               "regions": [{"id": "crosshair", "kind": "crosshair", "domain": "source", "hard": True, "origin": "user",
                                                            "certainty": "high", "rect": {"x": 0.49, "y": 0.49, "width": 0.02, "height": 0.02}}]},
                      conditions=("Hard regions are never cut: a shot that cannot hold one is unsolved, with its conflict and alternatives.",
                                  "A hard region with no position makes its shot review; nothing is guessed.", "Keys stay within 16 per event; more is split.",
                                  "first use: nothing reaches VEGAS; next inspect, then alternatives for an unsolved shot, then compile into a plan.")),
    "alternatives": Action(run_alternatives, ALTERNATIVES, "Choose one offered alternative for one unsolved shot; supersedes the proposal.",
                           access="store", example={"proposal": "0123456789abcdef", "shot": "s001", "choose": "fit_bars"},
                           conditions=("Only the named shot changes; the choice is recorded with the proposal.",)),
    "compile": Action(run_compile, COMPILE, "Write crop keys into a forked edit plan for its clip items; the plan is never overwritten.",
                      access="store", example={"proposal": "0123456789abcdef", "plan": "fedcba9876543210"},
                      conditions=("Refuses existing crop keys unless crop_replaces; refuses a plan whose size differs from the format.",
                                  "Speed ramps, matte shots and foreign sources are skipped and listed.")),
    "formats": Action(run_formats, FORMATS_REQUEST, "Fork an edit plan per delivery format with its own size; the parent is untouched.",
                      access="store", example={"plan": "fedcba9876543210", "formats": [{"name": "9:16"}, {"name": "1:1"}]}),
    "verify": Action(run_verify, VERIFY, "Project the proposal's windows onto a render: size, safe area and subject bounds; with plan, the declared "
                     "subjects' pixels at cuts and sampled frames. Readability stays for a person.",
                     access="index", example={"path": "D:\\Media\\render_portrait.mp4", "proposal": "0123456789abcdef", "plan": "fedcba9876543210"},
                     conditions=("Measured bounds and human readability are reported apart.",
                                 "Pixels are compared only through a plan (a render time maps to a source time through its clips); a check that cannot decode is named, never located.")),
}
