"""Musical maps (lot F): pulse segments, gaps, accents and provisional sections of one music file, in that file's own seconds.

analyze measures one audio stream in overlapping windows and stores a music_map document. get, beats, pin and label read or
change it (a pin or a label stores a new version); assign, align, ramp and mix turn it into placements; measure checks an export.
The pure helpers (nearest, beats_of, align, ramp_points, speech_to_timeline, fit) take plain values so other lots can use them.
"""

import bisect
import hashlib
import math
import operator
from fractions import Fraction
from pathlib import Path

from . import clocks, media
from .editorial import Action, BACKGROUND, IN_FILE
from .records.common import BOOL, ID, SECONDS, strings
from .records.music import PIN, SECTION_LABELS
from .schemas import TEXT, ToolError, obj

STEP = media.BEAT_HOP / media.BEAT_RATE                       # seconds per envelope step (5 ms)
SHIFT = (media.BEAT_WINDOW - media.BEAT_HOP) / media.BEAT_RATE   # an attack enters its window at the far end (media.beat_grid)
DEC = 4                                                       # envelope steps per coarse sample (20 ms)
DSTEP = STEP * DEC
WIN, HOP, COVER = 400, 200, 0.6                               # coarse samples: 8 s windows every 4 s; share of teeth on a peak
FINE_WIN, FINE_HOP, FINE_COVER, FINE_MIN = 175, 25, 0.85, 2.0  # second pass over unstable spans: 3.5 s windows every 0.5 s
LIFT, TOOTH = 2.5, 0.25                                       # comb lift over the mean; peak height of the envelope
COVER_TOOTH = 0.10                                            # a tooth of a half-level accent dips below TOOTH; a noise floor stays below it
GAP_COST, SWITCH_COST = 0.9, 0.35                             # path costs: a window without a pulse, a change of state
SILENT_DB = -50.0
BLOCK = 4000                                                  # samples of one level: 0.5 s at 8 kHz
MAX_SECONDS, MIN_SECONDS = 1800, 10
MIN_RUN = 4.0                                                 # a pulse shorter than this is reported as a gap
NEAR = 0.04                                                   # seconds between an onset and a beat that still counts as explained
PREFERRED = 110.0                                             # tie rule: between a tempo and its half or double, the one nearest this wins
TIE = 0.05
MAX_ACCENTS, MAX_SEGMENTS, MAX_PINS = 1200, 400, 200
RECIPE = {"name": "music@1", "window_s": WIN * DSTEP, "hop_s": HOP * DSTEP, "cover": COVER, "lift": LIFT, "tooth_peak": TOOTH,
          "silent_db": SILENT_DB, "min_run_s": MIN_RUN, "second_pass": {"window_s": FINE_WIN * DSTEP, "hop_s": FINE_HOP * DSTEP,
                                                                       "cover": FINE_COVER, "min_run_s": FINE_MIN},
          "preferred_bpm": PREFERRED, "step_s": STEP, "cover_tooth": COVER_TOOTH,
          "note": "tempo from onset autocorrelation, refined by a comb per window; continuity by Viterbi; segments refined on 5 ms onsets"}
SERVER = ("cutbridge_doc", "id", "workspace", "created_utc", "author", "media_transfer", "supersedes")
RANK = {"section": 4, "key_cut": 3, "peak": 2, "effect": 1, "fine": 0}
CURVES = ("constant", "slow_in", "anticipation", "recovery")

# ---- schemas of the requests -------------------------------------------------------------------------------------------------

BPM = {"type": "number", "minimum": 20, "maximum": 400}
RATE = {"type": "string", "pattern": "^[1-9][0-9]{0,6}(/[1-9][0-9]{0,6})?$"}
POSITIVE = {"type": "number", "exclusiveMinimum": 0, "maximum": 3600}
ANALYZE = obj({"path": IN_FILE, "stream": {"type": "integer", "minimum": 0, "maximum": 63}, "start": SECONDS, "end": SECONDS,
               "bpm_min": BPM, "bpm_max": BPM, "background": BACKGROUND}, ("path",))
GET = obj({"map": ID, "view": strings("sections", "segments", "pins")}, ("map",))
BEATS = obj({"map": ID, "start": SECONDS, "end": SECONDS}, ("map", "start", "end"))
PIN_REQUEST = obj({"map": ID, "pin": PIN}, ("map", "pin"))
LABEL = obj({"map": ID, "start": SECONDS, "end": SECONDS, "label": strings(*SECTION_LABELS), "by": strings("user", "agent"), "text": TEXT,
             "id": ID}, ("map", "start", "end", "label", "by"))
CUE = obj({"id": ID, "kind": strings("section", "key_cut", "peak", "effect", "fine"), "time": SECONDS,
           "priority": {"type": "integer", "minimum": 0, "maximum": 10}, "off_beat": BOOL}, ("id", "kind", "time"))
ASSIGN = obj({"map": ID, "music_start": SECONDS, "cues": {"type": "array", "minItems": 1, "maxItems": 200, "items": CUE}}, ("map", "cues"))
ALIGN = obj({"anchor": SECONDS, "source_in": SECONDS, "speed": {"type": "number", "minimum": 0.05, "maximum": 10}, "target": SECONDS,
             "rate": RATE, "source_duration": SECONDS, "frames": {"type": "integer", "minimum": 1, "maximum": 1000000},
             "handles": obj({"before": SECONDS, "after": SECONDS}, ("before", "after"))}, ("anchor", "target", "rate"))
RAMP = obj({"duration": POSITIVE, "speed": {"type": "number", "minimum": 0.1, "maximum": 4}, "curve": strings(*CURVES), "anchor": POSITIVE,
            "source_in": SECONDS, "source_duration": SECONDS, "rate": RATE, "audio": strings("muted", "separate_audio"), "grouped": BOOL,
            "protected": BOOL}, ("duration", "curve", "anchor", "rate", "audio"))
MIX = obj({"rate": RATE, "track": ID, "length": POSITIVE,
           "speech": {"type": "array", "maxItems": 500, "items": obj({"id": ID, "start": SECONDS, "end": SECONDS}, ("id", "start", "end"))},
           "kept": {"type": "array", "minItems": 1, "maxItems": 200,
                    "items": obj({"source_start": SECONDS, "source_end": SECONDS, "timeline_start": SECONDS}, ("source_start", "source_end", "timeline_start"))},
           "shift": {"type": "number", "minimum": -60, "maximum": 60}, "depth_db": {"type": "number", "minimum": -60, "maximum": -1},
           "attack": {"type": "number", "minimum": 0, "maximum": 5}, "hold": {"type": "number", "minimum": 0, "maximum": 10},
           "release": {"type": "number", "minimum": 0, "maximum": 10}, "stems": BOOL, "existing_automation": BOOL}, ("rate", "speech", "kept"))
MEASURE = obj({"path": IN_FILE, "anchors": {"type": "array", "minItems": 1, "maxItems": 500, "items": obj({"id": ID, "time": SECONDS}, ("id", "time"))},
               "window": {"type": "number", "minimum": 0.01, "maximum": 2}, "picture": BOOL}, ("path", "anchors"))


# ---- signal: comb, candidates, path (pure) ----------------------------------------------------------------------------------

def _levels(samples):
    """dBFS RMS of each 0.5 s block (silence is floored at -120 dB)."""
    out = []
    for k in range(0, len(samples) - BLOCK + 1, BLOCK):
        block = samples[k:k + BLOCK]
        out.append(10 * math.log10(max(sum(map(operator.mul, block, block)) / BLOCK / 32768 ** 2, 1e-12)))
    return out


def _to_seconds(x):
    """Coarse sample index (fractional) -> seconds from the region's first sample: the peak of its envelope steps, shifted as beat_grid."""
    return x * DSTEP + 1.5 * STEP + SHIFT


def _beat_distance(time, first, period):
    d = (time - first) % period
    return min(d, period - d)


def _fold4(seg, period):
    """media._fold with four phase bins per coarse sample: best phase and the mean of the envelope on it (finer tempo resolution)."""
    bins = max(1, int(round(4 * period)))
    sums, counts = [0.0] * bins, [0] * bins
    for n, value in enumerate(seg):
        slot = int((n % period) / period * bins) % bins
        sums[slot] += value
        counts[slot] += 1
    best = max(range(bins), key=lambda k: sums[k] / counts[k] if counts[k] else 0.0)
    return (best + 0.5) * period / bins, (sums[best] / counts[best] if counts[best] else 0.0)


def _coverage(seg, period, phase, quiet):
    """Share of the comb's teeth (from phase, every period coarse samples) on a peak. Teeth in silence do not count against a pulse:
    a pulse that stops is a gap, not a weak pulse. Fewer than 4 counted teeth is no evidence."""
    hits = total = 0
    t = phase
    while t < len(seg) - 1:
        i = int(round(t))
        if not quiet[i]:
            total += 1
            hits += max(seg[max(0, i - 1):i + 2]) >= COVER_TOOTH
        t += period
    return hits / total if total >= 4 else 0.0


def _settle(seg, bpm, phase, quiet):
    """The grid through the peaks that the comb's teeth hit (least squares): a tempo finer than the comb's own steps, so that two windows of
    one pulse agree. The comb is kept when fewer than four teeth hit, or when the line leaves it."""
    period, hits, k = 60 / bpm / DSTEP, [], 0
    while phase + k * period < len(seg) - 1:
        i = int(round(phase + k * period))
        at = max(range(max(0, i - 1), min(len(seg), i + 2)), key=lambda j: seg[j])
        if not quiet[at] and seg[at] >= COVER_TOOTH:
            hits.append((k, at))
        k += 1
    if len(hits) < 4:
        return bpm, phase
    mk, mx = sum(k for k, _ in hits) / len(hits), sum(x for _, x in hits) / len(hits)
    slope = sum((k - mk) * (x - mx) for k, x in hits) / sum((k - mk) ** 2 for k, _ in hits)
    first = mx - slope * mk
    if abs(slope / period - 1) > 0.015 or first < -1 or _coverage(seg, slope, max(0.0, first), quiet) < _coverage(seg, period, phase, quiet):
        return bpm, phase
    return 60 / slope / DSTEP, max(0.0, first)


def _precise(seg, period, phase, quiet):
    """Whether at least 80 % of the peaks lie on a tooth: dense irregular hits cover many teeth by chance, but are not a pulse."""
    onsets = [i for i in range(1, len(seg) - 1) if not quiet[i] and seg[i] >= TOOTH and seg[i] >= seg[i - 1] and seg[i] > seg[i + 1]]
    explained = sum(1 for i in onsets if min((i - phase) % period, period - (i - phase) % period) <= 1.5)
    return bool(onsets) and explained >= 0.8 * len(onsets)


def _options(seg, start, bpm_min, bpm_max, quiet, cover):
    """Tempo candidates of one window that pass the comb test: [{bpm, phase (s), coverage, lift}]. start is the window's first coarse
    sample in the whole region. Candidates are the autocorrelation peaks, their halves and doubles; each is refined in two steps
    (+-2 % in 0.5 %, then +-0.5 % in 0.1 %) by the comb's mean on its best phase."""
    n = len(seg)
    active = [v for v, q in zip(seg, quiet) if not q]
    mean = sum(active) / len(active) if len(active) >= 8 else 0.0
    if mean <= 0 or n < 8:
        return []
    centred = [v - mean for v in seg]
    lo = max(2, int(60 / bpm_max / DSTEP))
    hi = min(n // 2 - 2, int(60 / bpm_min / DSTEP) + 2)
    if hi <= lo + 1:
        return []
    corr = {lag: sum(map(operator.mul, centred[:n - lag], centred[lag:])) / (n - lag) for lag in range(lo - 1, hi + 2)}
    peaks = sorted((lag for lag in range(lo, hi + 1) if corr[lag] > 0 and corr[lag] >= corr[lag - 1] and corr[lag] > corr[lag + 1]),
                   key=lambda lag: -corr[lag])[:3]
    bpms = []
    for lag in peaks:
        a, b, c = corr[lag - 1], corr[lag], corr[lag + 1]
        bend = 0.5 * (a - c) / (a - 2 * b + c) if a - 2 * b + c < 0 else 0.0   # parabolic lag between samples
        base = 60 / ((lag + bend) * DSTEP)
        for bpm in (base, base / 2, base * 2):
            if bpm_min * 0.99 <= bpm <= bpm_max * 1.01 and all(abs(bpm / other - 1) > 0.01 for other in bpms):
                bpms.append(bpm)
    found = []
    for bpm in bpms:
        best = None
        for span, step in ((4, 0.005), (5, 0.001)):
            centre = best[0] if best else bpm
            for k in range(-span, span + 1):
                v = centre * (1 + step * k)
                if bpm_min * 0.99 <= v <= bpm_max * 1.01:
                    phase, on = _fold4(seg, 60 / v / DSTEP)
                    on *= _coverage(seg, 60 / v / DSTEP, phase, quiet)   # the mean of one bin alone is best a little off the tempo, on the strong beats only
                    if best is None or on > best[2]:
                        best = (v, phase, on)
        if best is None:
            continue
        v, phase = _settle(seg, best[0], best[1], quiet)
        cov, lift = _coverage(seg, 60 / v / DSTEP, phase, quiet), best[2] / mean
        if lift >= LIFT and cov >= cover:
            found.append({"bpm": v, "phase": _to_seconds(start + phase), "coverage": cov, "lift": lift,
                          "precise": _precise(seg, 60 / v / DSTEP, phase, quiet)})
    # A tempo is a pulse when its peaks sit on its teeth; its half is kept as an alternative when the faster grid covers it.
    precise = [o for o in found if o["precise"]]
    options = [{k: v for k, v in o.items() if k != "precise"} for o in found
               if o["precise"] or any(abs(p["bpm"] / (2 * o["bpm"]) - 1) < 0.01 for p in precise)]
    return options


def _choose(options):
    """The primary candidate and the alternatives. Among candidates within TIE of the best coverage, the one nearest PREFERRED wins,
    so 60 against 120 at equal coverage gives 120, with 60 kept as a half alternative."""
    top = max(o["coverage"] for o in options)
    primary = min((o for o in options if o["coverage"] >= top - TIE), key=lambda o: abs(math.log(o["bpm"] / PREFERRED)))
    alts = []
    for o in options:
        if o is not primary:
            r = o["bpm"] / primary["bpm"]
            alts.append({**o, "relation": "half" if abs(r - 0.5) < 0.02 else "double" if abs(r - 2) < 0.04 else "other"})
    return primary, alts


def _states(options, silent):
    if silent or not options:
        return [{"kind": "gap", "silent": silent, "cost": 0.0 if silent else GAP_COST}]
    primary, alts = _choose(options)
    states = [{"kind": "pulse", "bpm": primary["bpm"], "phase": primary["phase"], "coverage": primary["coverage"],
               "cost": 1 - primary["coverage"], "relation": None}]
    states += [{"kind": "pulse", "bpm": o["bpm"], "phase": o["phase"], "coverage": o["coverage"], "cost": 1 - o["coverage"] + 0.1,
                "relation": o["relation"]} for o in alts]
    return states + [{"kind": "gap", "silent": False, "cost": GAP_COST}]


def _transition(a, b):
    """Cost of moving from one window's state to the next: a tempo change (per 3 %) and a phase jump (share of a beat)."""
    if a["kind"] == "gap" or b["kind"] == "gap":
        return 0.0 if a["kind"] == b["kind"] else SWITCH_COST
    tempo = 0.5 * min(1.0, abs(math.log(b["bpm"] / a["bpm"])) / 0.03)
    period = 60 / b["bpm"]
    d = (b["phase"] - a["phase"]) % period / period
    return tempo + 0.5 * min(d, 1 - d)


def _path(states):
    """Viterbi over the windows: the cheapest sequence of states, one per window."""
    cost = [s["cost"] for s in states[0]]
    back = []
    for w in range(1, len(states)):
        new, pointers = [], []
        for t in states[w]:
            best = min(range(len(states[w - 1])), key=lambda i: cost[i] + _transition(states[w - 1][i], t))
            new.append(cost[best] + _transition(states[w - 1][best], t) + t["cost"])
            pointers.append(best)
        cost = new
        back.append(pointers)
    k = min(range(len(cost)), key=cost.__getitem__)
    chosen = [k]
    for pointers in reversed(back):
        k = pointers[k]
        chosen.append(k)
    chosen.reverse()
    return [states[w][i] for w, i in enumerate(chosen)]


def _same(a, b):
    if a["kind"] != b["kind"]:
        return False
    if a["kind"] == "gap":
        return a["silent"] == b["silent"]
    return abs(math.log(a["bpm"] / b["bpm"])) < 0.005 and _beat_distance(a["phase"], b["phase"], 60 / a["bpm"]) < 0.1 * 60 / a["bpm"]


def _near(x, state):
    return _beat_distance(x, state["phase"], 60 / state["bpm"]) <= NEAR


def _refine(times, a, b, lo, hi, default):
    """The change between two grids: the instant that explains the most onsets (before it on a, after it on b). Only onsets that one
    grid explains and the other does not decide: where the grids coincide the instant is not visible."""
    inside = [x for x in times[bisect.bisect_left(times, lo - NEAR):bisect.bisect_right(times, hi + NEAR)] if _near(x, a) != _near(x, b)]
    best = None
    t = lo
    while t <= hi + 1e-9:
        score = sum(1 for x in inside if (x < t and _near(x, a)) or (x >= t and _near(x, b)))
        key = (score, -abs(t - default))
        if best is None or key > best[0]:
            best = (key, t)
        t += 0.1
    return best[1]


def _refine_edge(times, state, pulse_left, lo, hi, default, other=None):
    """Edge of one pulse: explained onsets count for the pulse side and against the other side (+1 before/-1 after for the pulse
    on the left, the reverse on the right). An onset that the neighbouring pulse explains too (other) is not evidence for either.
    Ties keep the instant nearest the default, or the onset side as described below."""
    inside = times[bisect.bisect_left(times, lo - NEAR):bisect.bisect_right(times, hi + NEAR)]
    explained = [x for x in inside if _near(x, state) and not (other and _near(x, other))]
    best = None
    t = lo
    while t <= hi + 1e-9:
        score = sum((1 if x < t else -1) * (1 if pulse_left else -1) for x in explained)
        # Ties: a pulse that stops ends just after its last explained onset; one that starts begins just before its first.
        key = (score, -t if pulse_left else t)
        if best is None or key > best[0]:
            best = (key, t)
        t += 0.05
    return best[1]


def _track(dec, quiet, block_quiet, bpm_min, bpm_max, origin, win, hop, cover):
    """Windows of `win` coarse samples every `hop`, each with its tempo states, and the cheapest path through them cut into runs.
    origin is dec[0]'s index in the region. Returns {runs [{state, first, last}], bounds (s), path, states, silent, starts}."""
    m = len(dec)
    W = min(win, m)
    starts = list(range(0, m - W + 1, hop))
    if starts[-1] != m - W:
        starts.append(m - W)
    states, silent = [], []
    for s in starts:
        share = sum(quiet[s:s + W]) / W
        mute = share >= 0.9
        silent.append(share >= 0.8)
        states.append(_states([] if mute else _options(dec[s:s + W], origin + s, bpm_min, bpm_max, quiet[s:s + W], cover), mute))
    path = _path(states)

    def edge(x):
        return (origin + x) * DSTEP
    edges = [edge(0)] + [edge((starts[w - 1] + W + starts[w]) / 2) for w in range(1, len(starts))] + [edge(m)]
    runs = []
    for w, st in enumerate(path):
        if runs and _same(runs[-1]["state"], st):
            runs[-1]["last"] = w
        else:
            runs.append({"state": st, "first": w, "last": w})
    onsets = [x for x in range(1, m - 1) if dec[x] >= TOOTH and dec[x] >= dec[x - 1] and dec[x] > dec[x + 1]]
    times = [_to_seconds(origin + x) for x in onsets]
    bounds = [edges[0]] + [edges[r["first"]] for r in runs[1:]] + [edges[-1]]
    for i in range(1, len(runs)):
        a, b, w = runs[i - 1]["state"], runs[i]["state"], runs[i]["first"]
        lo, hi = _to_seconds(origin + starts[w]), _to_seconds(origin + starts[w - 1] + W)
        if a["kind"] == "pulse" and b["kind"] == "pulse":
            bounds[i] = _refine(times, a, b, lo, hi, bounds[i])
        elif a.get("silent") or b.get("silent"):
            # A silence edge sits on a 0.5 s level block: move it to the nearest block change within two seconds.
            found = [k * 0.5 for k in range(1, len(block_quiet)) if block_quiet[k] != block_quiet[k - 1] and abs(k * 0.5 - bounds[i]) <= 2.0]
            if found:
                bounds[i] = min(found, key=lambda t: abs(t - bounds[i]))
        elif a["kind"] == "pulse" or b["kind"] == "pulse":
            # A pulse that stops (or starts) at an onset: the instant that best separates its explained onsets from the rest.
            pulse_left = a["kind"] == "pulse"
            state = a if pulse_left else b
            # The pulse beyond the gap: its onsets that coincide with this pulse's are no evidence about the edge.
            beyond = runs[i + 1]["state"] if pulse_left and i + 1 < len(runs) else runs[i - 2]["state"] if not pulse_left and i >= 2 else None
            beyond = beyond if beyond and beyond["kind"] == "pulse" else None
            wide_lo, wide_hi = _to_seconds(origin + starts[w - 1]), _to_seconds(origin + starts[w] + W)
            bounds[i] = _refine_edge(times, state, pulse_left, wide_lo, wide_hi, bounds[i], beyond)
    for i in range(1, len(bounds)):   # refined edges of neighbours may cross: keep the runs in order
        bounds[i] = max(bounds[i], bounds[i - 1])
    for i in range(len(bounds) - 2, -1, -1):
        bounds[i] = min(bounds[i], bounds[i + 1])
    return {"runs": runs, "bounds": bounds, "path": path, "states": states, "silent": silent, "starts": starts, "window": W}


def _fine(env, a, b, bpm):
    """Tempo and first beat of [a, b) from the 5 ms envelope: the comb with the most energy over +-1.5 % (0.1 % steps), phase on it.
    The window-level tempo is a coarse estimate (20 ms samples); the full-resolution comb of the whole run is the tempo."""
    ia, ib = max(0, round(a / STEP)), min(len(env), round(b / STEP))
    best = None
    for k in range(-15, 16):
        v = bpm * (1 + 0.001 * k)
        phase, on = media._fold(env, 60 / v / STEP, ia, ib)
        if best is None or on > best[2]:
            best = (v, phase, on)
    v, phase, _ = best
    return v, a + ((phase * STEP + SHIFT - a) % (60 / v))


def _bars(values):
    """(beats per bar, downbeat index or None, reason) from the accent strengths of consecutive beats: 3 or 4 beats; the bar start is
    the beat class with the clearest accent, and none is claimed when two classes are about equally accented."""
    overall = sum(values) / len(values) if values else 0.0
    if overall <= 0:
        return 4, None, "no accent"
    contrast, beats, means = _metre(values)
    if contrast < 0.1:
        return 4, None, "no accent pattern"
    order = sorted(range(len(means)), key=lambda j: -means[j])
    if len(order) > 1 and means[order[1]] >= 0.85 * means[order[0]]:
        return 4, None, "downbeat ambiguous: two beat positions are about equally accented"   # no bar is claimed, so no grouping is either
    return beats, order[0], None


def _metre(values):
    """(contrast, beats, class means) of the grouping (3 or 4 beats) whose beat positions differ most from the overall mean."""
    overall = sum(values) / len(values)
    best = None
    for beats in (3, 4):
        means = [sum(values[j::beats]) / len(values[j::beats]) for j in range(beats) if values[j::beats]]
        contrast = (max(means) - overall) / overall
        if best is None or contrast > best[0]:
            best = (contrast, beats, means)
    return best


def _filled(values):
    """Beats with no measure (strength 0: a beat before the first decodable step) take the mean of the measured beats."""
    seen = [v for v in values if v > 0]
    mean = sum(seen) / len(seen) if seen else 0.0
    return [v if v > 0 else mean for v in values]


def _set_bars(seg, strengths):
    """Bars of a segment from its beat strengths: the measured downbeat, or bars_unknown with the reason (beats_per_bar is then a default)."""
    seg["beats_per_bar"], downbeat, why = _bars(strengths)
    for key in ("downbeat", "bars_unknown"):
        seg.pop(key, None)
    seg.update({"bars_unknown": why} if downbeat is None else {"downbeat": downbeat})


def _metre_split(strengths):
    """Beat index that starts a new metre (3 beats to 4 or back) inside one run of beats, or None. Each side needs 12 beats (a multiple
    of 3 and 4, so neither grouping is favoured by the window) with a clear downbeat; the cut is where both sides fit best, moved to the
    first downbeat of the new side."""
    best = None
    for k in range(12, len(strengths) - 11):
        left, right = _filled(strengths[k - 12:k]), _filled(strengths[k:k + 12])
        if sum(left) <= 0 or sum(right) <= 0:
            continue
        cl, bl, _ = _metre(left)
        cr, br, mr = _metre(right)
        if bl == br or min(cl, cr) < 0.1:
            continue
        order = sorted(range(len(mr)), key=lambda j: -mr[j])
        if mr[order[1]] >= 0.85 * mr[order[0]]:
            continue
        if best is None or min(cl, cr) > best[0]:
            best = (min(cl, cr), k + order[0])
    return None if best is None else best[1]


def _rises(raw):
    """Total rise of the envelope around each step (35 ms), scaled to a peak of 1. One attack falls on one envelope step or is shared by two: a
    single step gives the same click any strength from 0.4 to 1, the sum gives it one."""
    total, out = 0.0, []
    for i in range(-3, len(raw)):
        total += raw[i + 3] if i + 3 < len(raw) else 0.0
        total -= raw[i - 4] if i >= 4 else 0.0
        if i >= 0:
            out.append(total)
    peak = max(out, default=0.0) or 1.0
    return [max(0.0, value) / peak for value in out]


def _strength(rises, time):
    """Onset strength at a beat time: the largest rise within a step of it. A beat before the first step is not measured: 0."""
    j = round((time - SHIFT) / STEP)
    lo, hi = max(0, j - 1), min(len(rises), j + 2)
    return max(rises[lo:hi]) if hi > lo else 0.0


def _beat_times(seg):
    """Beat times of a segment on its own grid, inside [start, end)."""
    period, times, t = 60 / seg["bpm"], [], seg["first_beat"]
    while t < seg["end"] - 1e-9:
        if t >= seg["start"] - 1e-9:
            times.append(t)
        t += period
    return times


def _metre_pieces(seg, rises):
    """The segment, cut where its beat grouping changes (3/4 to 4/4 or back) at the bar that starts the new grouping. A cut piece keeps
    the grid and gets its own beats_per_bar and downbeat; an unsplit segment is returned as it is."""
    times = _beat_times(seg)
    at = _metre_split([_strength(rises, x) for x in times])
    if at is None:
        return [seg]
    pieces = _metre_pieces(_cut(seg, seg["start"], times[at]), rises) + _metre_pieces(_cut(seg, times[at], seg["end"]), rises)
    out = []
    for piece in pieces:
        strengths = [_strength(rises, x) for x in _beat_times(piece)]
        _set_bars(piece, _filled(strengths))
        out.append(piece)
    return out


def _silent_share(silent, run):
    """Whether most of a run's windows are silent: such a run is a silence gap, not an unstable pulse."""
    cores = silent[run["first"]:run["last"] + 1]
    return sum(cores) >= 0.8 * len(cores)


def _last_explained(raw, first, period, a, b):
    """Time of the last beat of [a, b) with a peak of the 5 ms envelope on it, before the grid turns sparse (at most one of the next
    four beats has a peak). Chance hits on a grid are sparse, so an irregular passage ends the pulse. None when no beat has a peak."""
    peaks = [i * STEP + SHIFT for i in range(max(1, round((a - SHIFT) / STEP)), min(len(raw) - 1, round((b - SHIFT) / STEP)))
             if raw[i] >= TOOTH and raw[i] >= raw[i - 1] and raw[i] > raw[i + 1]]
    beats = []
    k = max(0, math.ceil((a - first) / period - 1e-9))
    while first + k * period < b - 1e-9:
        beats.append(first + k * period)
        k += 1
    flags = []
    for beat in beats:
        j = bisect.bisect_left(peaks, beat - NEAR)
        flags.append(j < len(peaks) and peaks[j] <= beat + NEAR)
    last = None
    for j, flag in enumerate(flags):
        if flag:
            last = beats[j]
        elif sum(flags[j:j + 4]) < 2:
            break
    return last


def _segment(env, raw, rises, low, full, track, run, a, b, cap=None):
    """A pulse segment of [a, b) with its alternatives, confidence and accents, closed half a beat after its last explained beat.
    Returns (segment or None when no beat is explained, accents, end). cap='low' marks a second-pass (short window) segment."""
    st = run["state"]
    bpm, first = _fine(env, a, b, st["bpm"])
    last = _last_explained(raw, first, 60 / bpm, a, b)
    if last is None:
        return None, [], a
    b = min(b, last + 0.5 * 60 / bpm)
    covers = [track["path"][w]["coverage"] for w in range(run["first"], run["last"] + 1)]
    cov = sum(covers) / len(covers)
    alts = {}
    for w in range(run["first"], run["last"] + 1):
        for alt in track["states"][w][1:-1]:
            if alt["coverage"] >= COVER and abs(alt["bpm"] / bpm - 1) > 0.01:
                r = alt["bpm"] / bpm
                rel = "half" if abs(r - 0.5) < 0.02 else "double" if abs(r - 2) < 0.04 else "other"
                same = [key for key, item in alts.items() if abs(item["bpm"] / alt["bpm"] - 1) < 0.01]
                if not same or alt["coverage"] > alts[same[0]]["score"]:
                    for key in same:
                        alts.pop(key)
                    alts[round(alt["bpm"], 1)] = {"bpm": round(alt["bpm"], 3), "first_beat": round(a + ((alt["phase"] - a) % (60 / alt["bpm"])), 4),
                                                  "score": round(alt["coverage"], 3), "relation": rel}
    alternatives = sorted(alts.values(), key=lambda item: -item["score"])[:4]
    tie = any(item["score"] >= cov - TIE for item in alternatives)
    confidence = "high" if cov >= 0.85 and not tie else "medium" if cov >= COVER else "low"
    if b - a >= 4.0:
        # A tempo that drifts inside the segment (a ramp) is not one constant: its halves must agree to 1 %.
        mid = (a + b) / 2
        if abs(_fine(env, a, mid, bpm)[0] / _fine(env, mid, b, bpm)[0] - 1) > 0.01:
            confidence = "low"
    if cap:
        confidence = cap
    period = 60 / bpm
    strengths, accents = [], []
    t = first
    while t < b:
        j = round((t - SHIFT) / STEP)
        lo_i = min(max(0, j - 2), len(raw) - 1)   # a beat in the first SHIFT seconds has j < 0: its window is the first step
        hi_i = min(len(raw), max(j + 3, lo_i + 1))
        strength = _strength(rises, t)
        lw, fu = max(low[lo_i:hi_i]), max(full[lo_i:hi_i])
        band = "low" if lw >= 0.6 and lw >= 0.8 * fu else "high" if fu >= 0.6 and lw < 0.3 else "full"
        strengths.append(strength)
        if strength >= 0.5:
            accents.append({"time": round(t, 4), "strength": round(min(1.0, strength), 3), "band": band})
        t += period
    seg = {"id": "", "start": round(a, 4), "end": round(b, 4), "bpm": round(bpm, 3), "first_beat": round(first, 4),
           "score": round(cov, 3), "confidence": confidence, "origin": "measured", "alternatives": alternatives}
    _set_bars(seg, _filled(strengths))   # an unmeasured beat (before the first envelope step) must not read as silence
    return seg, accents, b


def _silences(a, b, block_quiet):
    """Silent spans of at least 1 s inside [a, b), on the 0.5 s level blocks."""
    spans, start = [], None
    end_k = min(len(block_quiet), math.ceil(b / 0.5))
    for k in range(max(0, int(a / 0.5)), end_k):
        if block_quiet[k] and start is None:
            start = k
        elif not block_quiet[k] and start is not None:
            spans.append((start, k))
            start = None
    if start is not None:
        spans.append((start, end_k))
    out = [(max(a, s * 0.5), min(b, e * 0.5)) for s, e in spans]
    return [(lo, hi) for lo, hi in out if hi - lo >= 1.0]


def _items(track, env, raw, rises, low, full, minimum, block_quiet, cap=None, span=None):
    """Segments and gaps of one track: [(kind, item)], not yet in time order. A pulse never spans a silence of 1 s or more (that part is
    a gap), and a pulse piece shorter than `minimum` seconds is a gap (too_short). span clips the track to the gap it replaces."""
    out = []
    for i, run in enumerate(track["runs"]):
        a, b, st = track["bounds"][i], track["bounds"][i + 1], run["state"]
        if span:
            a, b = max(a, span[0]), min(b, span[1])
            if b <= a:
                continue
        if st["kind"] != "pulse":
            reason = "silence" if st["silent"] or _silent_share(track["silent"], run) else "no_stable_pulse"
            out.append(("gap", {"start": round(a, 4), "end": round(b, 4), "reason": reason}))
            continue
        silences = _silences(a, b, block_quiet)
        for lo, hi in silences:
            out.append(("gap", {"start": round(lo, 4), "end": round(hi, 4), "reason": "silence"}))
        for lo, hi in clocks.subtract((a, b), silences):
            if hi - lo < minimum:
                out.append(("gap", {"start": round(lo, 4), "end": round(hi, 4), "reason": "too_short"}))
                continue
            seg, accents, end = _segment(env, raw, rises, low, full, track, run, lo, hi, cap)
            if seg is None or end - lo < minimum:
                out.append(("gap", {"start": round(lo, 4), "end": round(hi, 4), "reason": "no_stable_pulse" if seg is None else "too_short"}))
                continue
            out.append(("segment", (seg, accents)))
            if hi - end >= 0.05:
                out.append(("gap", {"start": round(end, 4), "end": round(hi, 4), "reason": "no_stable_pulse"}))
    return out


# ---- per-beat tracker for unstable spans ------------------------------------------------------------------------------------

TRACK_LAMBDA, TRACK_SKIP, TRACK_FLOOR = 20.0, 1.0, 0.15   # tempo penalty per squared log-ratio; cost of a missing beat; candidate floor
TRACK_MIN, TRACK_MAX, TRACK_RESID = 6, 16, 0.012    # beats of one piece (least, most); straight-grid residual allowed (s)
UNSTABLE = ("no_stable_pulse", "too_short")


def _candidates(raw, lo, hi):
    """Beat candidates of raw[lo:hi]: local maxima of the onset envelope above a floor, as (time s, strength)."""
    return [(i * STEP + SHIFT, raw[i]) for i in range(max(1, lo), min(len(raw) - 1, hi))
            if raw[i] >= TRACK_FLOOR and raw[i] >= raw[i - 1] and raw[i] > raw[i + 1]]


def _period(raw, lo, hi, bpm_min, bpm_max):
    """Beat period (s) from the autocorrelation of at most 40 s of the envelope; among near-equal peaks the tempo nearest PREFERRED
    wins. None for silence."""
    seg = raw[lo:min(hi, lo + 8000)]
    n = len(seg)
    mean = sum(seg) / n if n else 0.0
    c = [v - mean for v in seg]
    lags = range(max(2, int(60 / bpm_max / STEP)), min(n // 2, int(60 / bpm_min / STEP) + 2))
    corr = {lag: sum(map(operator.mul, c[:n - lag], c[lag:])) / (n - lag) for lag in lags}
    if not corr or max(corr.values()) <= 0:
        return None
    top = max(corr.values())
    near = [lag for lag in lags if corr[lag] >= 0.95 * top]
    return min(near, key=lambda lag: abs(math.log(60 / (lag * STEP) / PREFERRED))) * STEP


def _chains(cands, period_at):
    """Beat chains by dynamic programming. A beat scores its onset strength. It links to an earlier beat one interval away (at most
    1.25 periods) for TRACK_LAMBDA * log(interval / period)^2, or two intervals away (a missing beat, at least 1.75 periods) for
    TRACK_SKIP plus the same penalty against twice the period. Chains are read best first; a chain stops where it meets a beat
    already used, so silence and irregular hits cut it."""
    times = [t for t, _ in cands]
    n = len(times)
    score, back = [0.0] * n, [-1] * n
    for i, t in enumerate(times):
        period = period_at(t)
        best, arg = 0.0, -1
        j = bisect.bisect_left(times, t - 2.25 * period)
        while j < i and times[j] <= t - 0.75 * period:
            ratio = (t - times[j]) / period
            if ratio <= 1.25:
                value = score[j] - TRACK_LAMBDA * math.log(ratio) ** 2
            elif ratio >= 1.75:
                value = score[j] - TRACK_SKIP - TRACK_LAMBDA * math.log(ratio / 2) ** 2
            else:
                value = -math.inf
            if value > best:
                best, arg = value, j
            j += 1
        score[i], back[i] = cands[i][1] + best, arg
    used, chains = [False] * n, []
    for i in sorted(range(n), key=lambda k: -score[k]):
        chain, k = [], i
        while k >= 0 and not used[k]:
            used[k] = True
            chain.append(cands[k])
            k = back[k]
        if len(chain) >= TRACK_MIN:
            chains.append(chain[::-1])
    return chains


WIN_SPAN, WIN_HOP = 1600, 800   # start tempo: 8 s windows every 4 s (steps of 5 ms)


def _windows(raw, lo, hi, bpm_min, bpm_max):
    """Start tempo as (time, period) knots: the period of each window of the span, at the window's centre. Silent windows give none."""
    out = []
    for w in range(lo, max(lo, hi - WIN_SPAN) + 1, WIN_HOP):
        period = _period(raw, w, min(hi, w + WIN_SPAN), bpm_min, bpm_max)
        if period:
            out.append(((w + WIN_SPAN / 2) * STEP + SHIFT, period))
    return out


def _knots_fn(knots):
    """Period as a function of time from (time, period) knots: the median of the knots within 1.5 s, else the nearest knot."""
    xs = [x for x, _ in knots]

    def period_at(t):
        i, j = bisect.bisect_left(xs, t - 1.5), bisect.bisect_right(xs, t + 1.5)
        if j == i:
            return knots[min(max(bisect.bisect_left(xs, t), 0), len(xs) - 1)][1]
        vals = sorted(d for _, d in knots[i:j])
        return vals[len(vals) // 2]
    return period_at


def _chain_knots(chains, period_at):
    """Local beat period from the chains read so far: each interval, divided by the number of periods it holds (a missing beat)."""
    return sorted(((a[0] + b[0]) / 2, (b[0] - a[0]) / max(1, round((b[0] - a[0]) / period_at((a[0] + b[0]) / 2))))
                  for chain in chains for a, b in zip(chain, chain[1:]))


def _follow(cands, knots):
    """Chains whose period follows them: three rounds, each re-reading the chains with the period the last round found. The first
    round uses the window tempi, so a tempo change the windows see is not read as a missing beat."""
    period_at = _knots_fn(knots)
    chains = _chains(cands, period_at)
    for _ in range(3):
        period_at = _knots_fn(_chain_knots(chains, period_at) or knots)
        chains = _chains(cands, period_at)
    return chains


def _line(ts):
    """Straight grid through beat times ts: (time of index 0, seconds per beat, largest residual). Indices come from the median interval."""
    diffs = sorted(b - a for a, b in zip(ts, ts[1:]))
    period = diffs[len(diffs) // 2]
    ks = [round((t - ts[0]) / period) for t in ts]
    n = len(ts)
    mk, mt = sum(ks) / n, sum(ts) / n
    sxx = sum((k - mk) ** 2 for k in ks)
    if sxx == 0:
        return None
    slope = sum((k - mk) * (t - mt) for k, t in zip(ks, ts)) / sxx
    first = mt - slope * mk
    return first, slope, max(abs(t - (first + slope * k)) for k, t in zip(ks, ts))


def _fits(ts):
    fit = _line(ts)
    return fit is not None and fit[2] <= TRACK_RESID


def _pieces(ts):
    """Runs of beat times that one straight grid explains within TRACK_RESID, as lists of times (greedy, contiguous, not overlapping).
    A tail shorter than TRACK_MIN joins the last run when the same grid still explains it."""
    spans, i, n = [], 0, len(ts)
    while i + TRACK_MIN <= n:
        if not _fits(ts[i:i + TRACK_MIN]):
            i += 1
            continue
        k = i + TRACK_MIN
        while k < min(n, i + TRACK_MAX) and _fits(ts[i:k + 1]):
            k += 1
        spans.append([i, k])
        i = k
    if spans and spans[-1][1] < n and _fits(ts[spans[-1][0]:n]):
        spans[-1][1] = n
    return [ts[a:b] for a, b in spans]


def _tracked_segment(raw, rises, low, full, first, period, start, end):
    """One segment of a tracked piece: its grid from first over [start, end), accents from the envelope on its beats, bars only when
    the accents support them. Confidence is always low: the grid follows the onsets of a stretch that no constant pulse explained."""
    beats = []
    t = first + math.ceil((start - first) / period - 1e-9) * period if first < start else first
    while t < end - 1e-9:
        beats.append(t)
        t += period
    strengths, accents = [], []
    for t in beats:
        i = min(len(raw) - 1, max(0, round((t - SHIFT) / STEP)))
        strength = _strength(rises, t)
        strengths.append(strength)
        if strength >= 0.5:
            lw, fu = low[i], full[i]
            band = "low" if lw >= 0.6 and lw >= 0.8 * fu else "high" if fu >= 0.6 and lw < 0.3 else "full"
            accents.append({"time": round(t, 4), "strength": round(min(1.0, strength), 3), "band": band})
    # Onsets half a period off the grid: when they are as present as the grid, the double tempo is an equal reading (subdivisions).
    halves = [t + period / 2 for t in beats]
    half_share = sum(raw[min(len(raw) - 1, max(0, round((t - SHIFT) / STEP)))] >= TOOTH for t in halves) / len(halves) if halves else 0.0
    alternatives = [{"bpm": round(120 / period, 3), "first_beat": round(halves[0], 4), "score": round(half_share, 3), "relation": "double"}] \
        if halves and half_share >= 0.6 else []
    seg = {"id": "", "start": round(start, 4), "end": round(end, 4), "bpm": round(60 / period, 3), "first_beat": round(beats[0] if beats else first, 4),
           "score": round(sum(s >= TOOTH for s in strengths) / len(strengths), 3) if strengths else 0.0,
           "confidence": "low", "origin": "measured", "alternatives": alternatives}
    _set_bars(seg, strengths)
    return seg, accents


def _tracked(items, raw, rises, low, full, bpm_min, bpm_max):
    """Spans of unstable pulse (gaps no_stable_pulse or too_short, touching ones joined) read again by the per-beat tracker with 1 s of
    context. A span keeps the tracker's pieces (segments, low confidence) and the gaps the pieces leave; a span shorter than 2 s or
    without a tempo keeps its gaps."""
    unstable = [item for kind, item in items if kind == "gap" and item["reason"] in UNSTABLE]
    if not unstable:
        return items
    out = [(kind, item) for kind, item in items if not (kind == "gap" and item["reason"] in UNSTABLE)]
    for a, b in clocks.merge([(item["start"], item["end"]) for item in unstable]):
        kept = [("gap", item) for item in unstable if a <= item["start"] < b]
        lo, hi = max(0, round((a - 1.0 - SHIFT) / STEP)), min(len(raw), round((b + 1.0 - SHIFT) / STEP) + 1)
        knots = _windows(raw, lo, hi, bpm_min, bpm_max) if b - a >= 2.0 else []
        cands = _candidates(raw, lo, hi) if knots else []
        if not cands:
            out += kept
            continue
        chains = _follow(cands, knots)
        pieces = []
        for chain in chains:
            pieces += _pieces([t for t, _ in chain if a <= t < b])
        pieces.sort(key=lambda p: p[0])
        if not pieces:
            out += kept
            continue
        cursor = a
        for q, ts in enumerate(pieces):
            first, slope = _line(ts)[:2]
            left = max(cursor, (pieces[q - 1][-1] + ts[0]) / 2 if q else a, ts[0] - 0.5 * slope)
            right = min(b, (ts[-1] + pieces[q + 1][0]) / 2 if q + 1 < len(pieces) else b, ts[-1] + 0.5 * slope)
            if right <= left:
                continue
            if left - cursor >= 0.01:
                out.append(("gap", {"start": round(cursor, 4), "end": round(left, 4), "reason": "no_stable_pulse"}))
            if first < left:
                first += math.ceil((left - first) / slope - 1e-9) * slope
            out.append(("segment", _tracked_segment(raw, rises, low, full, first, slope, left, right)))
            cursor = right
        if b - cursor >= 0.01:
            out.append(("gap", {"start": round(cursor, 4), "end": round(b, 4), "reason": "no_stable_pulse"}))
    return out


def _sections(levels, low_levels, total, onsets=()):
    """Provisional sections from level changes of at least 3 dB over 4 s on each side, with balance and repetition as evidence.
    The label is always 'section': a level jump alone never names a chorus or a drop; candidates say what it might be. A repeat
    needs the same level shape and the same balance and onset density (onsets: sorted times, s): a verse at the chorus's level differs."""
    m, W = len(levels), 8
    if m < 2 * W:
        return [{"id": "sec001", "start": 0.0, "end": round(total, 4), "label": "section", "confidence": "low", "origin": "inferred",
                 "candidates": [], "level_db": round(sum(levels) / m, 1) if m else None}]

    def mean(x):
        return sum(x) / len(x)
    delta = {i: mean(levels[i:i + W]) - mean(levels[i - W:i]) for i in range(W, m - W + 1)}
    cuts = []
    for i in sorted(delta):
        near = [abs(delta[j]) for j in range(max(W, i - W), min(m - W, i + W) + 1) if j in delta]
        if abs(delta[i]) >= 3.0 and abs(delta[i]) >= max(near) and (not cuts or i - cuts[-1] >= W):
            cuts.append(i)
    edges = [0] + cuts + [m]
    out = []
    for index, (a, b) in enumerate(zip(edges, edges[1:])):
        jump = delta.get(a, 0.0) if a else 0.0
        if jump >= 3.0:   # no chorus here: a chorus needs a repeat with the same content (below), never a level rise alone
            cands = [("drop", "level rises %.1f dB here: a sudden rise, one reading only" % jump), ("build_up", "a rise after a quieter passage")]
        elif jump <= -3.0:
            cands = [("break", "level falls %.1f dB here; a fall alone does not identify a break" % -jump),
                     ("outro", "a fall that may end the piece"), ("verse", "a quieter passage")]
        else:
            cands = []
        out.append({"id": "sec%03d" % (index + 1), "start": round(a * 0.5, 4), "end": round(b * 0.5, 4), "label": "section", "confidence": "low",
                    "origin": "inferred", "candidates": [{"label": label, "why": why} for label, why in cands],
                    "level_db": round(mean(levels[a:b]), 1) if b > a else None,
                    "balance_db": round(mean([lo - hi for lo, hi in zip(low_levels[a:b], levels[a:b])]), 1) if b > a else None})

    def shape(section):
        a, b = int(section["start"] / 0.5), int(section["end"] / 0.5)
        return [levels[min(b - 1, a + int((q + 0.5) * (b - a) / 16))] for q in range(16)]
    def density(section):
        a, b = bisect.bisect_left(onsets, section["start"]), bisect.bisect_left(onsets, section["end"])
        return (b - a) / (section["end"] - section["start"])
    groups = 0
    for i, first in enumerate(out):
        for j in range(i):
            if out[j].get("group") or first["end"] - first["start"] < 2 or out[j]["end"] - out[j]["start"] < 2:
                continue
            x, y = shape(first), shape(out[j])
            mx, my = mean(x), mean(y)
            sx = math.sqrt(sum((v - mx) ** 2 for v in x))
            sy = math.sqrt(sum((v - my) ** 2 for v in y))
            r = sum((p - mx) * (q - my) for p, q in zip(x, y)) / (sx * sy) if sx and sy else 0.0
            dx, dy = density(first), density(out[j])
            same_content = abs(first["balance_db"] - out[j]["balance_db"]) <= 2.0 and abs(dx - dy) <= 0.25 * max(dx, dy, 1e-9)
            if r >= 0.9 and same_content:
                groups += 1
                first["group"] = out[j]["group"] = "g%d" % groups
                first["candidates"].append({"label": "chorus", "why": "repeats %s (r=%.2f) with the same balance and onset density, as a chorus would"
                                            % (out[j]["id"], r)})
                first["confidence"] = out[j]["confidence"] = "medium"
                break
    return out[:200]


def _one_grid(a, b):
    """Whether two pulses are one: tempo within 0.5 %, beats within a tenth of a beat, and bars that start on the same beats when both know them
    (a metre change stays a cut)."""
    period = 60 / a["bpm"]
    if abs(b["bpm"] / a["bpm"] - 1) >= 0.005 or _beat_distance(b["first_beat"], a["first_beat"], period) >= 0.1 * period:
        return False
    if "downbeat" not in a or "downbeat" not in b:
        return True
    bars = [seg["first_beat"] + seg["downbeat"] * 60 / seg["bpm"] for seg in (a, b)]
    return a["beats_per_bar"] == b["beats_per_bar"] and _beat_distance(bars[1], bars[0], a["beats_per_bar"] * period) < 0.5 * period


def _keep_bars(prev, seg):
    """The bars of a joined pulse: those of the piece that measured them, counted from the first beat of the whole."""
    if "downbeat" not in prev and "downbeat" in seg:
        beats = round((seg["first_beat"] + seg["downbeat"] * 60 / seg["bpm"] - prev["first_beat"]) * prev["bpm"] / 60)
        prev.update(beats_per_bar=seg["beats_per_bar"], downbeat=beats % seg["beats_per_bar"])
        prev.pop("bars_unknown", None)


def _join(segments, gaps):
    """Two pulses on one grid (_one_grid) that touch, or that lie one no-pulse gap of at most two beats apart with neither of low confidence, are
    one pulse: the coarse tracker can split a steady grid where its tempo is a little off. Ids are numbered again."""
    out, dropped = [], set()
    for seg in segments:
        prev = out[-1] if out else None
        bridge = [g for g in gaps if prev and abs(g["start"] - prev["end"]) < 1e-3 and abs(g["end"] - seg["start"]) < 1e-3
                  and g["reason"] == "no_stable_pulse" and g["end"] - g["start"] <= 2 * 60 / prev["bpm"]]
        same = bool(prev) and _one_grid(prev, seg)
        if same and abs(seg["start"] - prev["end"]) < 1e-3:   # touching pieces of one grid are one pulse, whatever their confidence
            prev["end"] = seg["end"]
            prev["confidence"] = min(prev["confidence"], seg["confidence"], key=("low", "medium", "high").index)
            _keep_bars(prev, seg)
            continue
        if same and bridge and prev["confidence"] != "low" and seg["confidence"] != "low":
            prev["end"] = seg["end"]
            dropped.add(id(bridge[0]))
            _keep_bars(prev, seg)
            continue
        out.append(seg)
    for i, seg in enumerate(out):
        seg["id"] = "s%03d" % (i + 1)
    return out, [g for g in gaps if id(g) not in dropped]


def _edge_caps(segments):
    """A segment next to a tempo change (half or double) or a metre change is at most medium: the reading may switch at that edge, so
    a high confidence there would hide the alternative."""
    for a, b in zip(segments, segments[1:]):
        if abs(a["end"] - b["start"]) > 1e-3:
            continue
        ratio = b["bpm"] / a["bpm"]
        if abs(ratio - 2) < 0.04 or abs(ratio - 0.5) < 0.02 or a["beats_per_bar"] != b["beats_per_bar"]:
            for seg in (a, b):
                if seg["confidence"] == "high":
                    seg["confidence"] = "medium"


def score_boundaries(found, truth, tolerance=1.0):
    """Hits, misses and extra boundaries of found edges (seconds) against labelled ones, each within tolerance. Each edge matches once."""
    free = sorted(found)
    hits, misses = [], []
    for t in truth:
        near = [e for e in free if abs(e - t) <= tolerance]
        if near:
            hits.append(t)
            free.remove(min(near, key=lambda e: abs(e - t)))
        else:
            misses.append(t)
    return {"hits": hits, "misses": misses, "extra": free}


def _core(env, raw, low, full, levels, low_levels, bpm_min, bpm_max):
    """Pulse segments, gaps, accents and sections of one region. Times are seconds from the region's first sample. Windows of 8 s
    find the stable pulses; each unstable span is read again with 3.5 s windows (its segments say confidence low)."""
    n, rises = len(env), _rises(raw)
    dec = [max(env[k:k + DEC]) for k in range(0, n, DEC)]
    block_quiet = [level < SILENT_DB for level in levels]
    quiet = [block_quiet[min(len(block_quiet) - 1, int(x * DSTEP / 0.5))] if block_quiet else False for x in range(len(dec))]
    track = _track(dec, quiet, block_quiet, bpm_min, bpm_max, 0, WIN, HOP, COVER)
    items = []
    for kind, item in _items(track, env, raw, rises, low, full, MIN_RUN, block_quiet):
        if kind == "gap" and item["reason"] in ("no_stable_pulse", "too_short") and item["end"] - item["start"] >= FINE_MIN + 1:
            # Half a window of context on each side (the items are clipped back to the gap): a tempo that starts at the gap's edge is seen.
            ia = max(0, round((item["start"] - FINE_WIN * DSTEP / 2) / DSTEP))
            ib = min(len(dec), round((item["end"] + FINE_WIN * DSTEP / 2) / DSTEP))
            fine = _track(dec[ia:ib], quiet[ia:ib], block_quiet, bpm_min, bpm_max, ia, FINE_WIN, FINE_HOP, FINE_COVER)
            items += _items(fine, env, raw, rises, low, full, FINE_MIN, block_quiet, cap="low", span=(item["start"], item["end"]))
        else:
            items.append((kind, item))
    items = _tracked(items, raw, rises, low, full, bpm_min, bpm_max)
    segments, gaps, accents = [], [], []
    for kind, item in sorted(items, key=lambda pair: pair[1][0]["start"] if pair[0] == "segment" else pair[1]["start"]):
        if kind == "segment":
            seg, found = item
            segments += _metre_pieces(seg, rises)
            accents += found
        elif item["end"] - item["start"] >= 0.01:
            gaps.append(item)
    segments, gaps = _join(segments, gaps)
    _edge_caps(segments)
    accents.sort(key=lambda item: item["time"])
    onsets = [t for t, strength in _candidates(raw, 0, n) if strength >= TOOTH]
    return {"segments": segments, "gaps": gaps, "accents": accents, "sections": _sections(levels, low_levels, n * STEP, onsets),
            "truncated": {"accents": max(0, len(accents) - MAX_ACCENTS)}}


def _analysis(low_pcm, full_pcm, bpm_min, bpm_max):
    low_env, full_env = media._onsets(low_pcm), media._onsets(full_pcm)
    raw = [0.6 * a + 0.4 * b for a, b in zip(low_env, full_env)]
    n = len(raw)
    env = [(raw[max(0, i - 1)] + raw[i] + raw[min(n - 1, i + 1)]) / 3 for i in range(n)]
    return _core(env, raw, low_env, full_env, _levels(full_pcm), _levels(low_pcm), bpm_min, bpm_max)


def _decode(path, cache, stream, start, end):
    """Two mono 8 kHz PCM streams of one audio stream: 40-160 Hz (low) and 40-4000 Hz (full). Index 0 is file second `start`."""
    graph = (f"[0:a:{stream}]aresample={media.BEAT_RATE},aformat=channel_layouts=mono,asplit=2[a][b];[a]highpass=f=40,lowpass=f=160[low];"
             f"[b]highpass=f=40,lowpass=f=4000[full];[low][full]amerge=inputs=2[both]")
    seek = ["-ss", f"{start:.6f}"] if start else []
    done = media._run([media._tool("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error", *seek, "-t", f"{end - start:.6f}",
                       "-i", str(path), "-filter_complex", graph, "-map", "[both]", "-f", "s16le", "-acodec", "pcm_s16le", "-"], 600)
    pcm = memoryview(done.stdout).cast("h")
    return pcm[0::2], pcm[1::2]


def _shift(core, start):
    """Region times to file seconds."""
    for seg in core["segments"]:
        seg.update(start=round(seg["start"] + start, 4), end=round(seg["end"] + start, 4), first_beat=round(seg["first_beat"] + start, 4))
        for alt in seg["alternatives"]:
            alt["first_beat"] = round(alt["first_beat"] + start, 4)
    for key in ("gaps", "accents", "sections"):
        for item in core[key]:
            for field in ("start", "end", "time"):
                if field in item:
                    item[field] = round(item[field] + start, 4)
    return core


def _analyze(call, request):
    path, stream = Path(request["path"]), request.get("stream", 0)
    bpm_min, bpm_max = request.get("bpm_min", 60), request.get("bpm_max", 200)
    if bpm_max <= bpm_min:
        raise ToolError("bpm_max must be greater than bpm_min.")
    meta = media.info(path, call.cache)
    audio = media._need_audio(meta)
    count = sum(1 for item in meta["streams"] if item["type"] == "audio")
    if stream >= count:
        raise ToolError(f"stream {stream} does not exist: the file has {count} audio stream(s), numbered 0 to {count - 1}.")
    from .profiles import leads
    _video, audio_lead = leads(meta)
    start = float(request.get("start", 0.0))
    end = media._span(meta, start, request.get("end"))
    start = max(start, float(audio_lead))
    if audio.get("duration") is not None:
        end = min(end, float(audio_lead) + audio["duration"])
    if end - start > MAX_SECONDS:
        raise ToolError(f"analyze measures at most {MAX_SECONDS // 60} min at a time; pass start and end (ranges are separate maps).")
    if end - start < MIN_SECONDS:
        raise ToolError("analyze needs at least 10 s of sound in the range.")

    def work(progress, cancelled):
        low, full = _decode(path, call.cache, stream, start, end)
        if cancelled():
            raise ToolError("analyze was cancelled before the map was stored.")
        core = _analysis(low, full, bpm_min, bpm_max)
        if cancelled():
            raise ToolError("analyze was cancelled before the map was stored.")
        core = _shift(core, start)
        if len(core["segments"]) > MAX_SEGMENTS or len(core["gaps"]) > MAX_SEGMENTS:
            raise ToolError(f"the range has more than {MAX_SEGMENTS} pulse segments; analyze a shorter range.")
        stat = path.stat()
        covered = start + len(low) / media.BEAT_RATE
        fields = {"target": {"path": str(path), "bytes": stat.st_size, "modified_ns": str(stat.st_mtime_ns), "sha256": media.file_sha256(path)},
                  "audio_stream": stream, "start": round(start, 4), "end": round(covered, 4), "segments": core["segments"],
                  "gaps": core["gaps"], "pins": [], "sections": core["sections"], "accents": core["accents"][:MAX_ACCENTS], "recipe": RECIPE}
        stored = call.put("music_map", fields)
        return {"map": stored["id"], "start": fields["start"], "end": fields["end"], "segments": len(core["segments"]),
                "gaps": len(core["gaps"]), "sections": len(core["sections"]), "accents": len(fields["accents"]),
                "accents_truncated": core["truncated"]["accents"], "uncovered_seconds": _uncovered(fields),
                "next": "get {map, view: segments} for confidence and alternatives; beats {map, start, end} for the grid."}

    if request.get("background"):
        return call.job("analyze music", work, max(60, (end - start) * 2), None)
    return work(lambda *_: None, lambda: False)


# ---- reading a stored map -------------------------------------------------------------------------------------------------

def body(document):
    """The map's own fields: the server's envelope removed."""
    return {key: value for key, value in document.items() if key not in SERVER}


def load_map(call, map_id):
    """The stored music_map (without the envelope) of this workspace; refuses a missing or modified document."""
    document, _info = call.document(map_id, "music_map")
    return body(document)


def file_reason(doc):
    """Why the map's music file no longer matches what was analysed (size, time or presence on disk), or None. The content is not re-read."""
    target = doc["target"]
    try:
        stat = Path(target["path"]).stat()
    except OSError:
        return "the music file is missing"
    if stat.st_size != target["bytes"] or str(stat.st_mtime_ns) != target["modified_ns"]:
        return "the music file changed since the map was analysed: analyze it again"
    return None


def _uncovered(doc):
    """Seconds of the map's range that no pulse segment covers (gaps, unanalysed time)."""
    covered = sum(seg["end"] - seg["start"] for seg in doc["segments"])
    return round(max(0.0, doc["end"] - doc["start"] - covered), 3)


def beats_of(doc, start, end):
    """Beats of the map between two file seconds: [{time, segment, bar_position, downbeat}]. bar_position is None without a downbeat."""
    rows = []
    for seg in doc["segments"]:
        a, b = max(start, seg["start"]), min(end, seg["end"])
        if b <= a:
            continue
        period = 60 / seg["bpm"]
        k = max(0, math.ceil((a - seg["first_beat"]) / period - 1e-9))
        while seg["first_beat"] + k * period < b - 1e-9:
            known = "downbeat" in seg
            position = (k - seg["downbeat"]) % seg["beats_per_bar"] if known else None
            rows.append({"time": round(seg["first_beat"] + k * period, 4), "segment": seg["id"], "bar_position": position,
                         "downbeat": known and position == 0})
            k += 1
    return rows


beats = beats_of   # the name other lots import: beats(map, start, end)


def nearest(doc, time, kinds=("beat", "downbeat", "accent", "section")):
    """Nearest point of each kind to a file second: {kind: {time, delta_ms}}, None when the map has none of that kind."""
    rows = beats_of(doc, doc["start"], doc["end"])
    pools = {"beat": [row["time"] for row in rows], "downbeat": [row["time"] for row in rows if row["downbeat"]],
             "accent": [item["time"] for item in doc.get("accents", [])],
             "section": sorted({point for item in doc.get("sections", []) for point in (item["start"], item["end"])})}
    out = {}
    for kind in kinds:
        pool = sorted(pools.get(kind, []))
        if not pool:
            out[kind] = None
            continue
        i = bisect.bisect_left(pool, time)
        best = min(pool[max(0, i - 1):i + 1], key=lambda t: abs(t - time))   # the nearest on each side of time
        out[kind] = {"time": best, "delta_ms": round((best - time) * 1000, 2)}
    return out


def _labelled(doc):
    """Sections with the labels of the pins applied: a user label outranks an agent label, and both outrank a provisional guess."""
    rank = {"user": 2, "agent": 1}
    out = []
    for item in doc["sections"]:
        row = dict(item)
        mid = (item["start"] + item["end"]) / 2
        labels = [pin for pin in doc["pins"] if pin["kind"] == "section" and pin["time"] <= mid < pin.get("end", pin["time"])]
        if labels:
            pin = max(labels, key=lambda p: (rank[p["by"]], p["time"]))
            row.update(label=pin["label"], origin=pin["by"], confidence="high", label_pin=pin["id"])
        out.append(row)
    return out


def _grid(doc):
    return sorted(row["time"] for row in beats_of(doc, doc["start"], doc["end"]))


# ---- pins and labels ------------------------------------------------------------------------------------------------------

def _cut(seg, a, b):
    """A piece of a segment on [a, b): the same grid, its first beat moved to the first beat at or after a."""
    period = 60 / seg["bpm"]
    piece = {**seg, "start": round(a, 4), "end": round(b, 4)}
    offset = (seg["first_beat"] - a) % period
    if period - offset < 1e-4:   # a beat on the cut: float rounding must not push it one period later
        offset = 0.0
    piece["first_beat"] = round(a + offset, 4)
    if "downbeat" in seg:   # the bar index counts from the first beat: moving the first beat moves the index
        skipped = round((piece["first_beat"] - seg["first_beat"]) / period)
        piece["downbeat"] = (seg["downbeat"] - skipped) % seg["beats_per_bar"]
    return piece


def _apply_tempo(doc, pin):
    a, b, bpm = pin["time"], pin.get("end"), pin.get("bpm")
    if b is None or b <= a or bpm is None:
        raise ToolError("a tempo pin needs bpm, time and an end later than time.")
    for other in doc["pins"]:
        if other["kind"] == "tempo" and other["time"] < b and a < other.get("end", other["time"]) and abs(other["bpm"] / bpm - 1) > 0.005:
            raise ToolError(f"contradicts tempo pin {other['id']} ({other['bpm']} bpm from {other['time']} s to {other['end']} s): "
                            f"this pin asks {bpm} bpm for the same time. Nothing was stored.")
    before = [s for s in doc["segments"] if s["end"] <= a + 1e-9]
    first = a
    if before:
        prev = max(before, key=lambda s: s["end"])
        period = 60 / prev["bpm"]
        last = prev["first_beat"] + math.floor(max(0.0, a - prev["first_beat"]) / period) * period
        first = a + ((last - a) % (60 / bpm))
    out = []
    for s in doc["segments"]:
        if s["end"] <= a or s["start"] >= b:
            out.append(s)
            continue
        if s["start"] < a:
            out.append(_cut(s, s["start"], a))
        if s["end"] > b:
            out.append(_cut(s, b, s["end"]))
    out.append({"id": ("p_" + pin["id"])[:40], "start": round(a, 4), "end": round(b, 4), "bpm": round(bpm, 3), "first_beat": round(first, 4),
                "beats_per_bar": 4, "bars_unknown": "a tempo pin gives no bar: pin a downbeat", "score": 1.0, "confidence": "high", "origin": "user", "alternatives": []})
    gaps = []
    for g in doc["gaps"]:
        for left, right in clocks.subtract((g["start"], g["end"]), [(a, b)]):
            gaps.append({"start": round(left, 4), "end": round(right, 4), "reason": g["reason"]})
    doc["segments"] = sorted(out, key=lambda s: s["start"])
    doc["gaps"] = gaps
    return doc


def _apply_beat(doc, pin):
    """A beat or downbeat pin re-phases its segment only within one bar (four beats) either side of the pin; the rest of the segment
    keeps its own grid, so a distant pin is not moved."""
    t, kind = pin["time"], pin["kind"]
    seg = next((s for s in doc["segments"] if s["start"] <= t < s["end"]), None)
    if seg is None:
        raise ToolError(f"no pulse at {t} s: pin a tempo region first (kind tempo with bpm, time and end) so a beat can be placed.")
    period = 60 / seg["bpm"]
    first = seg["start"] + ((t - seg["start"]) % period)
    for other in doc["pins"]:
        if other["kind"] in ("beat", "downbeat") and seg["start"] <= other["time"] < seg["end"]:
            off = _beat_distance(other["time"], first, period)
            if off > 0.03:
                raise ToolError(f"contradicts pin {other['id']}: its beat at {other['time']} s is {round(off * 1000)} ms off the grid this pin "
                                f"defines (segment {seg['id']}). Nothing was stored.")
    new = {**seg, "first_beat": round(first, 4)}
    bars = seg["beats_per_bar"]
    if kind == "downbeat":
        new["downbeat"] = round((t - first) / period) % bars
        new.pop("bars_unknown", None)
    elif "downbeat" in seg:
        new["downbeat"] = round((seg["first_beat"] + seg["downbeat"] * period - first) / period) % bars
    for other in doc["pins"]:
        if other["kind"] == "downbeat" and seg["start"] <= other["time"] < seg["end"] and "downbeat" in new:
            if round((other["time"] - first) / period) % bars != new["downbeat"]:
                raise ToolError(f"contradicts downbeat pin {other['id']} at {other['time']} s: the downbeat of this grid is elsewhere "
                                f"(segment {seg['id']}). Nothing was stored.")
    a0, b0 = max(seg["start"], t - 4 * period), min(seg["end"], t + 4 * period)
    pieces = ([_cut(seg, seg["start"], a0)] if a0 > seg["start"] else []) + [_cut(new, a0, b0)] + \
        ([_cut(seg, b0, seg["end"])] if b0 < seg["end"] else [])
    doc["segments"] = sorted([p for s in doc["segments"] for p in (pieces if s is seg else [s])], key=lambda s: s["start"])
    return doc


def _apply_pin(current, pin):
    """The map with one pin applied: only the segments and gaps the pin touches change; the others stay exactly as they were."""
    if len(current["pins"]) >= MAX_PINS:
        raise ToolError(f"a map holds at most {MAX_PINS} pins.")
    if any(other["id"] == pin["id"] for other in current["pins"]):
        raise ToolError(f"a pin with id {pin['id']} exists in this map.")
    doc = {**current, "segments": [dict(s) for s in current["segments"]], "gaps": [dict(g) for g in current["gaps"]]}
    if pin["kind"] == "section":
        end = pin.get("end")
        if end is None or end <= pin["time"] or not pin.get("label"):
            raise ToolError("a section pin needs label, time and an end later than time.")
        for other in doc["pins"]:
            if other["kind"] == "section" and other["time"] < end and pin["time"] < other.get("end", other["time"]) \
                    and other["by"] == pin["by"] and other.get("label") != pin["label"]:
                raise ToolError(f"contradicts {other['by']} label {other['id']} ({other['label']}) over the same time. Nothing was stored.")
    elif pin["kind"] == "tempo":
        doc = _apply_tempo(doc, pin)
    elif pin["kind"] in ("beat", "downbeat"):
        doc = _apply_beat(doc, pin)   # a phrase pin is recorded only: a phrase start need not sit on the beat grid, so it moves none
    doc["pins"] = [*current["pins"], pin]
    return doc


def _pin_request(call, request, pin):
    old, _info = call.document(request["map"], "music_map")
    current = body(old)
    new = _apply_pin(current, pin)
    stored = call.put("music_map", new, supersedes=request["map"])
    fresh = [s for s in new["segments"] if s not in current["segments"]]     # a cut segment keeps its id: list each id once
    return {"map": stored["id"], "supersedes": request["map"], "pin": pin["id"], "kind": pin["kind"], "changed_segments": list(dict.fromkeys(s["id"] for s in fresh)),
            "unchanged_segments": len(new["segments"]) - len(fresh), "pins": len(new["pins"]),
            "next": "get {map: new id, view: segments} to read the recalculated grid."}


def _pin(call, request):
    return _pin_request(call, request, request["pin"])


def _label(call, request):
    if request["end"] <= request["start"]:
        raise ToolError("a label needs end later than start.")
    key = repr(sorted((k, str(v)) for k, v in request.items() if k != "id")).encode()
    pin = {"id": request.get("id") or "lab_" + hashlib.sha256(key).hexdigest()[:8], "kind": "section", "time": request["start"],
           "end": request["end"], "label": request["label"], "by": request["by"]}
    if "text" in request:
        pin["text"] = request["text"]
    return _pin_request(call, request, pin)


# ---- actions ----------------------------------------------------------------------------------------------------------------

def _get(call, request):
    doc = load_map(call, request["map"])
    view = request.get("view", "sections")
    rows = {"sections": lambda: _labelled(doc), "segments": lambda: doc["segments"], "pins": lambda: doc["pins"]}[view]()
    summary = {"segments": len(doc["segments"]), "gaps": len(doc["gaps"]),
               "gap_reasons": {r: sum(1 for g in doc["gaps"] if g["reason"] == r) for r in ("silence", "no_stable_pulse", "too_short")},
               "sections": len(doc["sections"]), "pins": len(doc["pins"]), "accents": len(doc["accents"]),
               "confidence": {level: sum(1 for s in doc["segments"] if s["confidence"] == level) for level in ("high", "medium", "low")},
               "uncovered_seconds": _uncovered(doc), "range": [doc["start"], doc["end"]],
               "target": {"path": doc["target"]["path"], "sha256": doc["target"]["sha256"]}}
    return {"map": request["map"], "view": view, "summary": summary, **call.page(view, rows, request["map"])}


def _beats(call, request):
    doc = load_map(call, request["map"])
    rows = beats_of(doc, request["start"], request["end"])
    return {"map": request["map"], "start": request["start"], "end": request["end"], **call.page("beats", rows, request["map"])}


def _assign(call, request):
    return assign(load_map(call, request["map"]), request)


def _beat_at(doc, t):
    """Beat length in seconds of the segment that holds map time t (the nearest one outside the map): a window follows its own tempo."""
    if not doc["segments"]:
        return 0.5
    seg = min(doc["segments"], key=lambda s: 0 if s["start"] <= t < s["end"] else min(abs(t - s["start"]), abs(t - s["end"])))
    return 60 / seg["bpm"]


def assign(doc, request):
    """Cues on the map's points, strongest cue first; a point is held by one cue. A deliberate off-beat cue keeps its time."""
    start = request.get("music_start", 0.0)
    grid = _grid(doc)
    bars = [row["time"] for row in beats_of(doc, doc["start"], doc["end"]) if row["downbeat"]]
    accents = [a["time"] for a in doc["accents"]]
    windows = {"section": 4, "key_cut": 2, "peak": 0.5, "effect": 0.5, "fine": 0.25}      # in beats of the tempo at the cue
    pools = {"section": sorted({p for s in doc["sections"] for p in (s["start"], s["end"])} | set(bars)),
             "key_cut": bars,
             "peak": [a["time"] for a in doc["accents"] if a["strength"] >= 0.7],
             "effect": sorted(set(accents) | set(grid)),
             "fine": sorted(set(grid + [(a + b) / 2 for a, b in zip(grid, grid[1:])]))}
    claimed, out, unassigned = {}, [], []
    for cue in sorted(request["cues"], key=lambda c: (-RANK[c["kind"]], -c.get("priority", 0), c["id"])):
        if cue.get("off_beat"):
            out.append({"id": cue["id"], "kind": cue["kind"], "time": round(cue["time"], 4), "reason": "deliberate off-beat: kept at its time"})
            continue
        t = cue["time"] - start
        pool, window = pools[cue["kind"]], windows[cue["kind"]] * _beat_at(doc, t)
        reach = sorted((p for p in pool if abs(p - t) <= window), key=lambda p: abs(p - t))
        if not reach:
            why = "the map has no bar (no clear downbeat)" if cue["kind"] == "key_cut" and not pool else f"no {cue['kind']} point within {round(window, 3)} s"
            unassigned.append({"id": cue["id"], "reason": why})
            continue
        free = [p for p in reach if round(p, 4) not in claimed]
        if not free:
            unassigned.append({"id": cue["id"], "reason": f"every {cue['kind']} point in reach is held by a stronger cue ({claimed[round(reach[0], 4)]})"})
            continue
        point = free[0]
        why = ("nearest point, free" if point == reach[0] else
               f"nearest point {round(reach[0] + start, 4)} s is held by {claimed[round(reach[0], 4)]}; the next free point is used")
        claimed[round(point, 4)] = cue["id"]
        out.append({"id": cue["id"], "kind": cue["kind"], "time": round(point + start, 4), "residual_ms": round((point - t) * 1000, 2), "reason": why})
    return {"map": request.get("map"), "hierarchy": sorted(RANK, key=lambda k: -RANK[k]), "assignments": out, "unassigned": unassigned,
            "counts": {"assigned": sum(1 for row in out if "residual_ms" in row), "off_beat": sum(1 for row in out if "residual_ms" not in row),
                       "unassigned": len(unassigned)}}


def align(anchor, target, rate, source_in=0, speed=1, source_duration=None, frames=None, handles=None):
    """Place a source moment on a target second at a constant speed, snapped to the project's frame. Refuses an anchor outside the kept
    range or past the source, and a clip whose source runs out. Offers a trim and a retime that remove the residual."""
    a, t, sin, sp = clocks.exact(anchor), clocks.exact(target), clocks.exact(source_in), clocks.exact(speed)
    if a < sin:
        raise ToolError(f"the action at {float(a)} s lies before the kept range (in point {float(sin)} s): trim the in point or pick another anchor.")
    if source_duration is not None and a >= clocks.exact(source_duration):
        raise ToolError(f"the action at {float(a)} s is past the end of the source ({source_duration} s).")
    start = clocks.aligned_start(t, a, sin, sp)
    if start < 0:
        raise ToolError(f"the clip would start at {float(start)} s, before the timeline origin: move the target later or trim the in point.")
    snap = clocks.snap(start, rate)
    fps = clocks.rate(rate)
    consumed = clocks.exact(frames) / fps * sp if frames else None
    if consumed is not None and a >= sin + consumed:
        raise ToolError("The action is at or after the end of the kept range. Extend the clip or pick another anchor.")
    if consumed is not None and source_duration is not None and sin + consumed > clocks.exact(source_duration):
        raise ToolError(f"the clip needs {float(sin + consumed):.3f} s of source from its in point ({float(sin):.3f} s), but the source ends at "
                        f"{source_duration} s: it is too short; shorten the clip or lower the speed.")
    result = {"start": float(start), "start_exact": clocks.text(start), "frame": snap.frame,
              "snapped": {**snap.told(rate), "residual_ms": round(float(snap.residual) * 1000, 2)},
              "source_cost": {"speed": float(sp), "consumed_seconds": float(consumed) if consumed is not None else None}, "alternatives": []}
    if snap.residual != 0:
        exact_time = snap.time
        in2 = a - sp * (t - exact_time)
        delta = in2 - sin
        inside = (handles is None or (-delta <= clocks.exact(handles["before"]) and delta <= clocks.exact(handles["after"]))) and in2 <= a
        if consumed is not None:
            inside = inside and a < in2 + consumed and (source_duration is None or in2 + consumed <= clocks.exact(source_duration))
        result["alternatives"].append({"kind": "trim", "source_in": float(in2), "delta_in_ms": round(float(delta) * 1000, 2), "residual_ms": 0.0,
                                       "usable": bool(in2 >= 0 and inside),
                                       "why": "in point moved so the impact lands on the frame; needs source handles" if in2 >= 0 and inside
                                       else "the new in point is outside the source or the handles"})
        if t > exact_time:
            new_speed = (a - sin) / (t - exact_time)
            fits = new_speed > 0 and (frames is None or (t - exact_time < clocks.exact(frames) / fps and
                                     (source_duration is None or sin + clocks.exact(frames) / fps * new_speed <= clocks.exact(source_duration))))
            cost = float(clocks.exact(frames) / fps * (new_speed - sp)) if frames else None
            result["alternatives"].append({"kind": "retime", "speed": float(new_speed), "source_cost_seconds": cost, "residual_ms": 0.0,
                                           "usable": bool(fits), "why": "speed changed so the impact lands on the frame"})
    return result


def ramp_points(duration, anchor, speed, curve):
    """Velocity points (event seconds, speed) of a constrained ramp whose source at `anchor` equals constant-speed playback.
    slow_in: 1.5x falling to 0.5x at the anchor; anticipation: a short reverse, then a solved approach that reaches the anchor on time;
    recovery: constant to the anchor, then a dip to 0.5x and back. Every curve is piecewise linear, integrated exactly by trapezoids."""
    D, A, v = clocks.exact(duration), clocks.exact(anchor), clocks.exact(speed)
    if curve not in CURVES:
        raise ToolError(f"unknown curve {curve}; use one of {', '.join(CURVES)}.")
    if not 0 < A <= D:
        raise ToolError("the anchor must lie inside the event: 0 < anchor <= duration.")
    tail = [(D, v)] if D > A else []
    if curve == "constant":
        return [(Fraction(0), v), (D, v)]
    if curve == "slow_in":
        return [(Fraction(0), v * Fraction(3, 2)), (A, v / 2)] + tail
    if curve == "recovery":
        mid = A + (D - A) / 4
        return [(Fraction(0), v), (A, v)] + ([(mid, v / 2), (D, v)] if D > A else [])
    head = [(Fraction(0), v), (A / 4, -v / 4), (3 * A / 4, 3 * v / 2)]

    def area(last):
        pts = head + [(A, last)]
        return sum((t1 - t0) * (s0 + s1) / 2 for (t0, s0), (t1, s1) in zip(pts, pts[1:]))
    base, slope = area(Fraction(0)), area(Fraction(1)) - area(Fraction(0))
    peak = (v * A - base) / slope
    if not -1 <= peak <= 10:
        raise ToolError("the anticipation would need a speed outside -1..10 for this anchor: use a longer event or a lower speed.")
    return head + [(A, peak)] + tail


def _integral(points):
    return sum((t1 - t0) * (s0 + s1) / 2 for (t0, s0), (t1, s1) in zip(points, points[1:]))


def _cumulative(points, at):
    """Integral of the speed from 0 to `at` (exact)."""
    total = Fraction(0)
    for (t0, s0), (t1, s1) in zip(points, points[1:]):
        if at <= t0:
            break
        end = min(at, t1)
        s_end = s0 + (s1 - s0) * (end - t0) / (t1 - t0)
        total += (end - t0) * (s0 + s_end) / 2
    return total


def ramp(duration, anchor, speed, curve, rate, audio, grouped=False, protected=False, source_in=0, source_duration=None):
    """A speed ramp for vegas_set_event_velocity: points, consumed source, the anchor's residual in frames and ms, and the sound treatment.
    The protected-peak refusal is a net, not a live check: the four built-in curves are exact (residual 0 by construction), and no
    public input reaches an inexact curve today, so the refusal fires only if a future curve is inexact."""
    D, A, v, sin = clocks.exact(duration), clocks.exact(anchor), clocks.exact(speed), clocks.exact(source_in)
    if grouped and audio != "muted":
        raise ToolError("a grouped dialogue clip: velocity does not move its sound, so the sound would drift from the picture. Mute the clip or "
                        "separate its sound first.")
    points = ramp_points(D, A, v, curve)
    total = _integral(points)
    if sin + min(_cumulative(points, t) for t, _ in points) < 0:
        raise ToolError("the reverse would run before the source's first frame: move the in point later or lower the reverse.")
    if source_duration is not None and sin + total > clocks.exact(source_duration):
        raise ToolError(f"the ramp uses {float(sin + total):.3f} s of source, but the file ends at {source_duration} s: it is too short.")
    residual = _cumulative(points, A) - v * A
    fps = clocks.rate(rate)
    if protected and abs(residual) * fps > Fraction(1, 2):   # shortcut: never fires for the four built-in curves (residual 0 by construction), for a future inexact curve
        raise ToolError("the ramp moves the protected action peak by more than half a frame: refused. Use curve constant.")
    treatment = ("muted: the event carries no sound in the ramp" if audio == "muted"
                 else "separate_audio: velocity never moves the sound; edit the audio separately, the ramp gives no sync guarantee")
    return {"points": [{"time": round(float(t), 4), "speed": round(float(s), 4), "curve": "linear"} for t, s in points],
            "duration": float(D), "consumed_source_seconds": float(total), "source_end": float(sin + total),
            "anchor": {"event_time": float(A), "residual_frames": round(float(residual * fps), 4), "residual_ms": round(float(residual) * 1000, 3)},
            "sound": treatment, "native_preview": "linear pieces are exact; a VEGAS curve other than linear needs a native preview"}


def speech_to_timeline(cues, kept, shift=0):
    """Speech spans (source seconds) mapped through kept ranges [(source_start, source_end, timeline_start)] to timeline seconds.
    Returns (pieces [(id, start, end)], omitted [ids]); a span across a cut is split at the cut."""
    pieces, omitted = [], []
    for cue_id, start, end in cues:
        s, e = clocks.exact(start), clocks.exact(end)
        hit = False
        for ks, ke, t0 in kept:
            span = clocks.overlap((s, e), (clocks.exact(ks), clocks.exact(ke)))
            if span:
                a, b = span
                lo = clocks.exact(t0) + (a - clocks.exact(ks)) + clocks.exact(shift)
                hi = clocks.exact(t0) + (b - clocks.exact(ks)) + clocks.exact(shift)
                if hi > max(lo, 0):   # a shift can move the span before the timeline start: only its part from 0 stays
                    hit = True
                    pieces.append((cue_id, float(max(lo, 0)), float(hi)))
        if not hit:
            omitted.append(cue_id)
    return pieces, omitted


def mix(rate, speech, kept, length=None, shift=0, depth_db=-12.0, attack=0.15, hold=0.2, release=0.8, stems=False, track="music",
        existing_automation=False):
    """Ducking of a music track under speech: merged timeline spans, the VEGAS duck request, the plan's frame ranges, every span the
    track-wide change touches, and the balance status (unverified without a separate speech stem)."""
    fps = clocks.rate(rate)
    pieces, omitted = speech_to_timeline([(c["id"], c["start"], c["end"]) for c in speech],
                                         [(k["source_start"], k["source_end"], k["timeline_start"]) for k in kept], shift)
    cut_points = sorted({float(clocks.exact(k["timeline_start"])) for k in kept})
    spans = clocks.merge([(clocks.exact(a), clocks.exact(b)) for _id, a, b in pieces], gap=clocks.exact(0.25))
    if length is not None:
        spans = [(a, min(b, clocks.exact(length))) for a, b in spans if a < clocks.exact(length)]
    touched = clocks.merge([(max(Fraction(0), a - clocks.exact(attack)), b + clocks.exact(release)) for a, b in spans])
    crossing = [c for c in cut_points if any(a <= c <= b + clocks.exact(release) for a, b in spans)]
    clipped = [c["id"] for c in speech if sum(1 for pid, _a, _b in pieces if pid == c["id"]) > 1
               or any(pid == c["id"] and abs((b - a) - (clocks.exact(c["end"]) - clocks.exact(c["start"]))) > 1e-9 for pid, a, b in pieces)]
    frames = [{"start": int(math.floor(a * fps)), "end": int(math.ceil(b * fps))} for a, b in spans]
    out = {"duck": {"speech": [{"start": float(a), "end": float(b)} for a, b in spans], "shift": 0, "depth_db": depth_db, "attack": attack,
                    "hold": hold, "release": release},
           "plan_duck": {"track": track, "speech": frames, "depth_db": depth_db, "attack": attack, "hold": hold, "release": release,
                         "replaces": False, "why": "speech ducking proposed from the speech cues"},
           "spans": len(spans), "omitted": omitted, "clipped_cues": clipped,
           "touched": [[float(a), float(b)] for a, b in touched], "track_wide": True, "release_crosses_edit": [float(c) for c in crossing],
           "balance": {"verified": bool(stems), "reason": "separate speech and music stems were given" if stems else
                       "no separate speech stem: the music level under the speech is not measured"}}
    if existing_automation:
        out["replaces"] = "withheld: the track has automation; merge the duck with it or pass replace_envelope deliberately"
        out["duck"] = None
    return out


def fit(planned, measured, window):
    """Offsets of measured impulses to planned times and the robust line through them (Theil-Sen). planned: [(id, time)], measured:
    sorted times. Several impulses inside the window make an anchor ambiguous; it is left out of the fit."""
    rows, ambiguous, unmatched = [], [], []
    for anchor_id, at in planned:
        i, j = bisect.bisect_left(measured, at - window), bisect.bisect_right(measured, at + window)
        if j == i:
            unmatched.append(anchor_id)
        elif j - i > 1:
            ambiguous.append(anchor_id)
        else:
            rows.append((anchor_id, at, measured[i] - at))
    slope = intercept = None
    if len(rows) >= 2:
        pairs = [(o2 - o1) / (p2 - p1) for i, (_a, p1, o1) in enumerate(rows) for _b, p2, o2 in rows[i + 1:] if p2 != p1]
        slope = _median(pairs) if pairs else None
        intercept = _median([o - (slope or 0.0) * p for _a, p, o in rows])
    return {"rows": rows, "ambiguous": ambiguous, "unmatched": unmatched, "slope": slope, "intercept": intercept}


def _median(values):
    values = sorted(values)
    mid = len(values) // 2
    return values[mid] if len(values) % 2 else (values[mid - 1] + values[mid]) / 2


FLASH_SIZE, FLASH_STEP, FLASH_MAX = (64, 36), 60, 1800   # picture read at 64x36 gray; a rise of 60 levels (of 255) is a flash; 30 min at most


def _flashes(path, cache):
    """Onset times (file seconds, from each frame's own pts, so variable frame rates are read as they are) of the picture's luma steps,
    and the median frame interval. A step is a frame at least FLASH_STEP levels brighter than the one before."""
    meta = media.info(path, cache)
    if meta["duration"] and meta["duration"] > FLASH_MAX:
        raise ToolError(f"measure reads the picture of at most {FLASH_MAX // 60} min; pass a shorter export or measure its audio only.")
    width, height = FLASH_SIZE
    size = width * height
    done = media._run([media._tool("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "info", "-i", str(path), "-map", "0:v:0", "-an",
                       "-vf", f"scale={width}:{height},format=gray,showinfo", "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", "gray", "-"], 900)
    shown = [(int(index), float(value)) for index, value in media.SHOWINFO_FRAME.findall(done.stderr.decode("utf-8", "replace"))]
    if [index for index, _ in shown] != list(range(len(shown))) or len(done.stdout) != len(shown) * size:
        raise ToolError("the picture could not be read frame by frame, so no flash check is made for this file.")
    luma = [sum(done.stdout[k * size:(k + 1) * size]) / size for k in range(len(shown))]
    times = [shown[k][1] for k in range(len(shown))]
    steps = sorted(b - a for a, b in zip(times, times[1:]))
    period = steps[len(steps) // 2] if steps else None
    return [round(times[k], 4) for k in range(1, len(luma)) if luma[k] - luma[k - 1] >= FLASH_STEP], period


def _summary(result, uncertainty):
    """One modality's offsets against its planned times: delay, drift, spread and a verdict. Repeated pulses that match two anchors
    each outnumber the unambiguous ones: nothing is fitted then (delay None)."""
    rows, slope, intercept = result["rows"], result["slope"], result["intercept"]
    delay = intercept if slope is not None else (_median([o for _a, _p, o in rows]) if rows else None)
    span = (max(p for _a, p, _o in rows) - min(p for _a, p, _o in rows)) if len(rows) >= 2 else 0.0
    drift = None if slope is None else slope * span
    spread = max((abs(o - (intercept + slope * p)) for _a, p, o in rows), default=None) if slope is not None else None
    if result["ambiguous"] and len(result["ambiguous"]) >= len(rows):
        verdict = "ambiguous"
        delay = drift = None
    elif not rows:
        verdict = "no_match"
    elif spread is not None and spread > 0.04:
        verdict = "inconsistent"
    elif drift is not None and abs(drift) > 0.04:
        verdict = "progressive_drift"
    else:
        verdict = "constant_delay"
    return {"matched": len(rows), "ambiguous": result["ambiguous"], "unmatched": result["unmatched"],
            "offsets_ms": [{"id": a, "planned": p, "offset_ms": round(o * 1000, 2)} for a, p, o in rows][:200],
            "delay_ms": None if delay is None else round(delay * 1000, 2),
            "drift_ms_over_span": None if drift is None else round(drift * 1000, 2),
            "drift_ms_per_minute": None if slope is None else round(slope * 60000, 3),
            "residual_spread_ms": None if spread is None else round(spread * 1000, 2),
            "uncertainty_ms": round(uncertainty * 1000, 2), "verdict": verdict}


def _measure(call, request):
    """Audio impulses (top level, as before) and picture flashes (key picture) against the same planned times, with their agreement.
    Verified is never set: a flash and a pulse show a known offset, not lip sync."""
    path, window = Path(request["path"]), request.get("window", 0.25)
    planned = [(item["id"], item["time"]) for item in request["anchors"]]
    impulses = media.transients(path, call.cache)
    measured = sorted({round(hit["time"], 3) for band in ("low", "mid", "high") for hit in impulses["hits"].get(band, [])})
    audio = _summary(fit(planned, measured, window), media.BEAT_HOP / media.BEAT_RATE)
    picture = None
    if request.get("picture", True) and any(s["type"] == "video" for s in media.info(path, call.cache)["streams"]):
        flashes, period = _flashes(path, call.cache)
        picture = _summary(fit(planned, flashes, window), (period or 0.0) / 2)
    elif request.get("picture", True):
        picture = {"verdict": "no_video", "reason": "the file has no picture stream: no flash is measured"}
    agreement = None
    if audio["delay_ms"] is not None and picture and picture.get("delay_ms") is not None:
        gap = round(picture["delay_ms"] - audio["delay_ms"], 2)
        limit = max(audio["uncertainty_ms"], picture["uncertainty_ms"])
        agreement = {"picture_minus_sound_ms": gap, "verdict": "agree" if abs(gap) <= limit else "disagree", "limit_ms": limit}
    return {"path": str(path), **audio, "picture": picture, "agreement": agreement, "certified": False,
            "not_checked": ["lip sync is never certified by this measure", "a repeated pulse or flash can match two anchors",
                            "the picture is read at 64x36 gray: a flash below 60 levels is not seen"],
            "note": "file seconds are taken as render seconds; delay, drift and uncertainty are in milliseconds"}


ACTIONS = {
    "analyze": Action(_analyze, ANALYZE, "Measure beats, tempo changes, gaps, accents and provisional sections of one audio stream; store a music map.",
                      access="index", example={"path": "D:\\Media\\music.wav", "bpm_min": 90, "bpm_max": 150},
                      conditions=("path must be an existing media file with sound; at most 30 min per map (pass start and end).",
                                  "stores a music_map document in the workspace; the map id is the document id.")),
    "get": Action(_get, GET, "Summary of a map: counts, confidence, uncovered time; its sections, segments or pins as pages.", access="read",
                  example={"map": "music_map_1", "view": "sections"}, pages="rows"),
    "beats": Action(_beats, BEATS, "Beat times of a map between two file seconds, with bar positions where a downbeat is known.", access="read",
                    example={"map": "music_map_1", "start": 0, "end": 10}, pages="beats"),
    "pin": Action(_pin, PIN_REQUEST, "Pin a beat, downbeat, phrase, tempo region or section; stores a new map version with only the touched spans changed.",
                  access="store", example={"map": "music_map_1", "pin": {"id": "pin_tempo1", "kind": "tempo", "time": 12, "end": 40, "bpm": 120, "by": "user"}},
                  conditions=("a contradictory pin is refused and the current map stays as it is.",)),
    "label": Action(_label, LABEL, "Give a section a label from the user or the agent; it outranks the provisional guess.", access="store",
                    example={"map": "music_map_1", "start": 0, "end": 30, "label": "chorus", "by": "user"}),
    "assign": Action(_assign, ASSIGN, "Place cues on the map's grid: sections on section edges, key cuts on bars, peaks on strong accents, effects on transients, fine edits on subdivisions.",
                     access="read", example={"map": "music_map_1", "music_start": 0, "cues": [{"id": "hook_cut", "kind": "key_cut", "time": 12.0}]}),
    "align": Action(lambda call, request: align(request["anchor"], request["target"], request["rate"], request.get("source_in", 0),
                                                 request.get("speed", 1), request.get("source_duration"), request.get("frames"), request.get("handles")),
                    ALIGN, "Start of a clip that puts a source moment on a target second, snapped to the frame, with the residual and alternatives.",
                    access="read", example={"anchor": 2.36, "target": 18.5, "rate": "30/1"}, workspace=False),
    "ramp": Action(lambda call, request: ramp(request["duration"], request["anchor"], request.get("speed", 1), request["curve"], request["rate"],
                                              request["audio"], request.get("grouped", False), request.get("protected", False),
                                              request.get("source_in", 0), request.get("source_duration")),
                   RAMP, "Velocity points for a speed ramp that keeps the action's source moment on its time; source use and sound treatment.",
                   access="read", example={"duration": 2.0, "curve": "anticipation", "anchor": 1.2, "rate": "30/1", "audio": "muted"}, workspace=False),
    "mix": Action(lambda call, request: mix(request["rate"], request["speech"], request["kept"], request.get("length"), request.get("shift", 0),
                                            request.get("depth_db", -12.0), request.get("attack", 0.15), request.get("hold", 0.2),
                                            request.get("release", 0.8), request.get("stems", False), request.get("track", "music"),
                                            request.get("existing_automation", False)),
                  MIX, "Map speech through the kept ranges to a ducking request of the music track, its plan frames, and every span it touches.",
                  access="read", example={"rate": "30/1", "speech": [{"id": "s1", "start": 2.0, "end": 4.5}],
                                          "kept": [{"source_start": 0, "source_end": 10, "timeline_start": 0}]}, workspace=False),
    "measure": Action(_measure, MEASURE, "After an export: offset of audio impulses from planned anchors, constant delay against drift; never certifies lip sync.",
                      access="index", example={"path": "D:\\Media\\render.mp4", "anchors": [{"id": "a1", "time": 2.0}, {"id": "a2", "time": 6.0},
                                                                                              {"id": "a3", "time": 10.0}]}, workspace=False),
}
