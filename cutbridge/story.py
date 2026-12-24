"""Story outline, frame budget, intensity curve, arrangement and critique (lot E1-E7).

A story is planned from its inputs on every call: a brief (sealed before `store`), a highlight selection and a structure of sequences with
preferred, minimum and maximum seconds, dependencies and obligatory anchors. `store` writes the plan as a story document. Requests carry
seconds and rates; the document holds frames at the timeline rate. No VEGAS job and no media read happen here.
Limits: roles are matched from highlight dimensions by fixed formulas (not calibrated on footage); the search is bounded and says so;
pronoun continuity looks only at the first word of a kept utterance (transcript needed) and never changes the order; phrase boundaries
beyond the highlight flags are not checked.
"""

import heapq
import itertools
import re
from fractions import Fraction

from . import clocks, highlights
from .editorial import Action
from .records import story as records
from .records.common import ID
from .schemas import BOOL, ToolError, obj

ROLE_FLOOR = 0.3                                   # a candidate below this fit for a role is not offered for it
POOL, MAX_PICKS, BEAM, BEAM_LIMIT = 8, 4, 64, 256  # bounded search: moments offered per sequence, moments per sequence, states kept
FILL_ROUNDS = 4                                    # rounds of fill: each is one whole search
PURPOSE_KEYS = ("id", "role", "purpose", "min", "preferred", "max", "after", "anchors", "alternatives", "optional", "overlap", "mood")
EXHAUSTIVE_MINIMUM = 12                            # up to this many sequences the minimal conflicting set is searched exhaustively
REVIEW_FLAGS = frozenset(("phrase_end_unknown", "speech_cut"))   # speech boundary unknown: a person reviews the moment first
# Words that refer back to an earlier utterance (English, French). A kept utterance that opens with one needs its predecessor kept too.
PRONOUNS = frozenset(("he", "she", "it", "they", "him", "her", "them", "his", "its", "their", "this", "that", "these", "those",
                      "il", "elle", "ils", "elles", "lui", "leur", "eux", "ce", "c", "cela", "ça", "ceci", "celui", "celle", "ceux", "celles"))
PREVIOUS_SECONDS = 60.0                                         # how far back the utterance before a kept one is looked for
OPENING_SECONDS, FLAT_RANGE, ABRUPT_LEVEL, SOURCE_SHARE, DENSITY_SECONDS, EFFECTS_PER_WINDOW, REPEAT_RUN = 6.0, 0.2, 0.6, 0.6, 2.0, 2, 4
STEADY_TOPICS = ("pacing", "rhythm", "style", "energy", "tone")
STEADY_WORDS = ("minimalist", "minimaliste", "steady", "constant", "régulier", "regulier")   # the brief asks for even lengths and a flat energy
PAUSE_NEAR = 0.1                                   # normalised time around a planned pause where a dip is intended
# The plan.md beat sheet for 90 s (seconds): id, role, weight. Scaled to the requested length; breathing room may be dropped.
BEAT = (("hook", "hook", 6), ("introduction", "introduction", 14), ("development", "development", 20), ("acceleration", "build_up", 15),
        ("breathing", "breathing", 7), ("climax", "climax", 22), ("ending", "ending", 6))
BEAT_PURPOSE = {"hook": "A compelling event with a reason to keep watching", "introduction": "Context and location, including the approved opener",
                "development": "Growing stakes, no redundant setup", "acceleration": "Change of rhythm supported by action or music",
                "breathing": "Intentional contrast with the surrounding material", "climax": "Key impact and the strongest relevant material",
                "ending": "Resolution, reaction and complete audio ending"}
# role -> what makes a moment fit it, and how much. "calm" is the absence of intensity. A dimension nobody measured is left out of the mean and
# named; below EVIDENCE of the weights the fit is unknown (None), never a number.
ROLE_FIT = {
    "hook": {"intensity": .6, "novelty": .4}, "introduction": {"readability": .5, "relevance": .5}, "context": {"readability": .6, "relevance": .4},
    "development": {"readability": .5, "narrative": .25, "relevance": .25}, "transition": {"music_fit": .5, "quality": .5}, "breathing": {"calm": .6, "quality": .4},
    "build_up": {"intensity": .5, "music_fit": .5}, "climax": {"intensity": .5, "emotion": .3, "relevance": .2}, "ending": {"quality": .5, "emotion": .25, "narrative": .25},
}
EVIDENCE = 0.5
CORE = (1.0, 1.5)                                  # seconds before and after its anchor that a shortened moment always keeps
ROLE_LEVEL = {"hook": .8, "introduction": .4, "context": .4, "development": .55, "transition": .5, "breathing": .2, "build_up": .7, "climax": 1.0, "ending": .45}
SETUP_ROLES = ("hook", "introduction", "context", "development", "build_up")
RATE_TEXT = {"type": "string", "pattern": "^[0-9]{1,5}(\\.[0-9]{1,6})?(/[1-9][0-9]{0,5})?$"}
DRAFT = {"brief": ID, "selection": ID, "delivery": ID, "seconds": {"type": "number", "exclusiveMinimum": 0, "maximum": 3600}, "rate": RATE_TEXT,
         "structure": {"type": "array", "maxItems": 32, "items": records.PURPOSE},
         "constraints": {"type": "array", "maxItems": 64, "items": records.CONSTRAINT},
         "points": {"type": "array", "maxItems": 64, "items": records.POINT},
         "non_linear": BOOL,                       # a montage: moments of one source may play in any order. Otherwise only declared pairs may
         "fill": BOOL,                             # give the time a sequence cannot fill to the others, inside their own maximum. The reply lists it
         "beam": {"type": "integer", "minimum": 1, "maximum": BEAM_LIMIT}}


# Time and graphs

def _fr(seconds, fps):
    return clocks.snap(seconds, fps).frame


def _rate_text(fps):
    return f"{fps.numerator}/{fps.denominator}"


def _fit(role, dimensions):
    """(fit or None, the dimensions nobody measured)."""
    value, known, missing = 0.0, 0.0, []
    for name, weight in ROLE_FIT[role].items():
        measured = (dimensions.get("intensity" if name == "calm" else name) or {}).get("value")
        if measured is None:
            missing.append("intensity" if name == "calm" else name)
        else:
            value, known = value + weight * (1 - measured if name == "calm" else measured), known + weight
    return (round(value / known, 6) if known >= EVIDENCE - 1e-9 else None), missing


def _topo(nodes, edges):
    """(order, stuck): nodes in dependency order, ties by their position in nodes; stuck are the nodes on or behind a cycle."""
    rank = {node: number for number, node in enumerate(nodes)}
    successors, waiting = {node: [] for node in nodes}, dict.fromkeys(nodes, 0)
    for first, second in edges:
        successors[first].append(second)
        waiting[second] += 1
    heap = [rank[node] for node in nodes if waiting[node] == 0]
    heapq.heapify(heap)
    order = []
    while heap:
        node = nodes[heapq.heappop(heap)]
        order.append(node)
        for following in successors[node]:
            waiting[following] -= 1
            if waiting[following] == 0:
                heapq.heappush(heap, rank[following])
    done = set(order)
    return order, [node for node in nodes if node not in done]


def _cycle(stuck, edges):
    """One cycle among the stuck nodes, in order: walk back along predecessors until a node repeats."""
    previous = {}
    for first, second in edges:
        if first in stuck and second in stuck:
            previous.setdefault(second, first)
    node, seen = stuck[0], []
    while node not in seen:
        seen.append(node)
        node = previous.get(node, node)
    return list(reversed(seen[seen.index(node):]))


def _level_at(points, at):
    """(level, tolerance) of the target curve at a normalised time, linear between points and flat outside them."""
    if at <= points[0]["at"]:
        return points[0]["level"], points[0]["tolerance"]
    for first, second in zip(points, points[1:]):
        if first["at"] <= at <= second["at"]:
            share = 0 if second["at"] == first["at"] else (at - first["at"]) / (second["at"] - first["at"])
            return first["level"] + (second["level"] - first["level"]) * share, max(first["tolerance"], second["tolerance"])
    return points[-1]["level"], points[-1]["tolerance"]


# Inputs

def _constraints(raw):
    found = []
    for item in raw:
        if item["kind"] != "exclude" and item.get("b") is None:
            raise ToolError(f"A {item['kind']} constraint needs a and b: two candidate ids.")
        if item.get("b") == item["a"]:
            raise ToolError("A constraint names two different candidates.")
        found.append((item["kind"], item["a"], item.get("b")))
    return found


def _selection(call, request, brief_id):
    if request.get("selection"):
        document, sel_id = call.document(request["selection"], "selection")[0], request["selection"]
    else:
        sel_id, document = call.latest("selection")
    if document is not None and brief_id and document.get("brief") != brief_id:
        raise ToolError("This selection was ranked for another brief (or none): rank it again for that brief.")
    return sel_id, document


def _budget(request, brief):
    """The frame budget's seconds and rate, from the request or the brief's delivery; None when no length is known."""
    deliveries = brief.get("deliveries", []) if brief else []
    name = request.get("delivery")
    chosen = None
    if name is not None:
        chosen = next((item for item in deliveries if item["name"] == name), None)
        if chosen is None:
            raise ToolError(f"The brief has no delivery {name}" + (f" (it has {', '.join(item['name'] for item in deliveries)})" if deliveries else "")
                            + ". Nothing was computed.")
    elif len(deliveries) == 1:
        chosen = deliveries[0]
    seconds = request.get("seconds", (chosen or {}).get("duration_seconds"))
    if seconds is None:
        return None
    rate = request.get("rate") or (chosen or {}).get("rate")
    if rate is None:
        raise ToolError("A frame budget needs a rate (30000/1001, 30): give rate, or a delivery of the brief with rate.")
    return {"seconds": float(seconds), "fps": clocks.rate(rate), "delivery": (chosen or {}).get("name"), "tolerance": (chosen or {}).get("tolerance_seconds", 0)}


def _structure(request, budget):
    """Sequences in the order given (or the beat sheet), with seconds: min 0 and max 1.5 x preferred when not stated."""
    given = request.get("structure")
    if given:
        items = []
        for raw in given:
            item = dict(raw)
            item.setdefault("purpose", item["role"].replace("_", " "))
            item.setdefault("min", 0.0)
            item.setdefault("max", 1.5 * item["preferred"])
            item.setdefault("after", [])
            item.setdefault("anchors", [])
            item.setdefault("optional", False)
            item.setdefault("overlap", 0.0)
            items.append(item)
    elif budget is not None:
        share = budget["seconds"] / 90
        items = [{"id": sid, "role": role, "purpose": BEAT_PURPOSE[sid], "min": 0.5 * weight * share, "preferred": weight * share,
                  "max": 1.5 * weight * share, "after": [], "anchors": [], "optional": role == "breathing", "overlap": 0.0} for sid, role, weight in BEAT]
    else:
        raise ToolError("No structure and no length: give structure, or seconds with rate, or a delivery of the brief with duration_seconds.")
    seen = set()
    for item in items:
        if item["id"] in seen:
            raise ToolError(f"Sequence {item['id']} is given twice.")
        seen.add(item["id"])
        if len(set(item["anchors"])) != len(item["anchors"]):
            raise ToolError(f"Sequence {item['id']} names an anchor twice.")
        if len(set(item.get("alternatives", []))) != len(item.get("alternatives", [])):   # alternatives are named for a person to choose from: not placed
            raise ToolError(f"Sequence {item['id']} names an alternative twice.")
        if not 0 <= item["min"] <= item["preferred"] <= item["max"]:
            raise ToolError(f"Sequence {item['id']}: its window must satisfy 0 <= min <= preferred <= max (seconds).")
    if items[0]["overlap"]:
        raise ToolError("The first sequence has no earlier one to overlap: its overlap must be 0.")
    return items


def _candidates(selection):
    """Candidates of the selection with their effective span (trims applied, setup and payoff included), fits and state; sorted by id."""
    if not selection:
        return {}
    state = highlights._decision_state(selection["decisions"])
    member, group_state = highlights._groups(selection["groups"])
    found = {}
    for item in sorted(selection["candidates"], key=lambda row: row["id"]):
        entry = state.get(item["id"], {})
        start = item["start"] if entry.get("start") is None else entry["start"]
        end = item["end"] if entry.get("end") is None else entry["end"]
        trimmed = entry.get("start") is not None or entry.get("end") is not None
        if item.get("setup") and not trimmed:
            start = min(start, item["setup"][0])     # a response is never placed before its setup
        if item.get("payoff") and not trimmed:       # a trim is a person's or the agent's explicit choice: it stands as it is
            end = max(end, item["payoff"][1])
        group = member.get(item["id"])
        if group_state.get(group) == "uncertain":
            group = None
        flags = sorted(set(item.get("flags", [])))
        dimensions = item["dimensions"]
        fits = {role: _fit(role, dimensions) for role in ROLE_FIT}
        # Speech, a pin and a trim keep their length; anything else may be shortened around its anchor to fit a sequence.
        spoken = (dimensions.get("narrative") or {}).get("value") is not None
        whole = trimmed or spoken or entry.get("pinned", False)
        core = (start, end) if whole else (max(start, min(item["anchor"], end) - CORE[0]), min(end, max(item["anchor"], start) + CORE[1]))
        payoff_end = item["payoff"][1] if item.get("payoff") and not trimmed else None   # the part shortening must keep (see _compose)
        found[item["id"]] = {"source": item["source"], "start": start, "end": end, "core": core, "group": group, "flags": flags, "payoff_end": payoff_end,
                             "fits": {role: fit for role, (fit, _missing) in fits.items()}, "missing": {role: missing for role, (_fit_value, missing) in fits.items()}, "intensity": (dimensions.get("intensity") or {}).get("value"),
                             "rejected": entry.get("rejected", False), "pinned": entry.get("pinned", False), "review": bool(REVIEW_FLAGS & set(flags))}
    return found


def _outline(items, constraints, cands):
    """Dependencies, anchors and constraints checked without any timing: dangling references, cycles and contradictions are listed."""
    ids = [item["id"] for item in items]
    known = set(ids)
    dangling, contradictions, anchored, purposes = [], [], {}, []
    for item in items:
        for dep in item["after"]:
            if dep not in known:
                dangling.append({"kind": "unknown_dependency", "sequence": item["id"], "ref": dep})
        states = []
        for cid in item["anchors"]:
            if cid in anchored:
                contradictions.append({"kind": "anchored_twice", "candidate": cid, "sequences": [anchored[cid], item["id"]]})
            anchored.setdefault(cid, item["id"])
            cand = cands.get(cid)
            state = "missing" if cand is None else "rejected" if cand["rejected"] else "needs_review" if cand["review"] else "ok"
            if state != "ok":
                dangling.append({"kind": f"anchor_{state}", "sequence": item["id"], "candidate": cid})
            states.append({"candidate": cid, "state": state})
        alternatives = []   # a choice for this sequence, never placed by the search: its state shows whether it can be chosen
        for cid in item.get("alternatives", []):
            cand = cands.get(cid)
            state = "missing" if cand is None else "rejected" if cand["rejected"] else "needs_review" if cand["review"] else "ok"
            if state != "ok":
                dangling.append({"kind": f"alternative_{state}", "sequence": item["id"], "candidate": cid})
            alternatives.append({"candidate": cid, "state": state})
        purposes.append({"id": item["id"], "role": item["role"], "purpose": item["purpose"], "after": item["after"], "optional": item["optional"],
                         "window": {"min": item["min"], "preferred": item["preferred"], "max": item["max"]}, "overlap": item["overlap"], "anchors": states,
                         "alternatives": alternatives})
    for cid, cand in sorted(cands.items()):
        if cand["pinned"] and cid not in anchored:
            dangling.append({"kind": "pin_not_anchored", "candidate": cid, "why": "a pinned moment must be placed: name it in a sequence's anchors"})
    before = {(first, second) for kind, first, second in constraints if kind == "before"}
    for kind, first, second in constraints:
        for cid in (first, second):
            if cid is not None and cid not in cands:
                dangling.append({"kind": "constraint_candidate_unknown", "candidate": cid, "constraint": kind})
        if kind == "before" and (second, first) in before and first < second:
            contradictions.append({"kind": "before_both_ways", "candidates": [first, second]})
        if kind == "together" and first in anchored and second in anchored and anchored[first] != anchored[second]:
            contradictions.append({"kind": "together_across_sequences", "candidates": [first, second]})
        if kind == "exclude" and first in anchored:
            contradictions.append({"kind": "anchored_and_excluded", "candidate": first})
    edges = [(dep, item["id"]) for item in items for dep in item["after"] if dep in known]
    edges += [(anchored[a], anchored[b]) for a, b in before if a in anchored and b in anchored and anchored[a] != anchored[b]]
    order, stuck = _topo(ids, edges)
    cycles = [{"sequences": _cycle(stuck, edges)}] if stuck else []
    by_id = {item["id"]: item for item in items}
    ok = not (dangling or contradictions or cycles)
    return {"ok": ok, "dangling": dangling, "contradictions": contradictions, "cycles": cycles, "purposes": purposes,
            "order": None if stuck else [by_id[node] for node in order]}


# Frame budget

def _allocate(target, rows):
    """Frames per sequence: rows are (lo, preferred, hi, overlap) in chronology. Spans sum to target + overlaps (an overlap is shown once).
    Largest remainder: each sequence gets floor(its share of the spans), clamped to [lo, hi]; the leftover frames go to the sequences
    furthest below their share (ties: the earlier one), or come off the sequences furthest above it. Returns (frames, shortfall)."""
    need = target + sum(row[3] for row in rows)
    floor, ceiling = sum(row[0] for row in rows), sum(row[2] for row in rows)
    if floor > need:
        return None, _minimum(rows, need)
    if ceiling < need:
        why = f"the maxima add up to {ceiling} frames, below the {need} the sequences must span: raise a maximum or add a sequence"
        return None, {"kind": "maximum", "frames": need - ceiling, "affected": "all", "why": why, "minimal": False}
    weights = [row[1] for row in rows] if sum(row[1] for row in rows) else [1] * len(rows)
    ideal = [Fraction(need * weight, sum(weights)) for weight in weights]
    frames = [min(max(int(share), row[0]), row[2]) for share, row in zip(ideal, rows)]
    rest = need - sum(frames)
    while rest:
        if rest > 0:
            index = max((i for i in range(len(rows)) if frames[i] < rows[i][2]), key=lambda i: (ideal[i] - frames[i], -i))
            frames[index] += 1
            rest -= 1
        else:
            index = max((i for i in range(len(rows)) if frames[i] > rows[i][0]), key=lambda i: (frames[i] - ideal[i], -i))
            frames[index] -= 1
            rest += 1
    return frames, None


def _minimum(rows, need):
    """The smallest set of sequences whose minima alone exceed the spans available. Exhaustive for a few sequences (then minimal is proven)."""
    lows = [row[0] for row in rows]
    count = len(rows)
    if count <= EXHAUSTIVE_MINIMUM:
        chosen = next(combo for size in range(1, count + 1) for combo in itertools.combinations(range(count), size) if sum(lows[i] for i in combo) > need)
        method, minimal = "exhaustive", True
    else:
        taken, total = [], 0
        for index in sorted(range(count), key=lambda i: (-lows[i], i)):
            taken.append(index)
            total += lows[index]
            if total > need:
                break
        chosen, method, minimal = tuple(sorted(taken)), "greedy", False
    excess = sum(lows[i] for i in chosen) - need
    return {"kind": "minimum", "frames": excess, "affected": list(chosen), "minimal": minimal, "method": method,
            "why": f"the minima of these sequences need {excess} frame(s) more than the target span allows",
            "options": ["shorten a minimum or drop an optional sequence", "move or unpin an anchored moment", "raise the target length"]}


# Arrangement

def _topo_canonical(subset, before, cands):
    nodes = sorted(subset, key=lambda cid: (cands[cid]["source"], cands[cid]["start"], cid))
    order, stuck = _topo(nodes, [(a, b) for a, b in before if a in subset and b in subset])
    return None if stuck else order


def _least(cand):
    return min(cand["frames"], cand.get("least", cand["frames"]))


def _lengths(seq, order, cands):
    """Frames of each moment in its sequence: whole when they fit, else each gives up its share of what is too long, never its core."""
    room = {cid: 0 if cid in seq["anchors"] else cands[cid]["frames"] - _least(cands[cid]) for cid in order}
    excess, total = sum(cands[cid]["frames"] for cid in order) - seq["span"], sum(room.values())
    if excess <= 0:
        return {cid: cands[cid]["frames"] for cid in order}
    cut = {cid: excess * room[cid] // total for cid in order}
    for cid in sorted(order, key=lambda item: (-(excess * room[item] % total), item))[:excess - sum(cut.values())]:
        cut[cid] += 1
    return {cid: cands[cid]["frames"] - cut[cid] for cid in order}


def _blocked(seq, cands, base, fps, non_linear=False):
    """What stands in the way of a sequence that nothing fills, in seconds: its window against the moments that fit its role."""
    say = lambda frames: f"{float(clocks.frame_time(frames, fps)):.1f} s"
    window = f"it takes {say(seq['lo'])} to {say(seq['span'])}"
    fitting = [cid for cid in base if (cands[cid]["fits"][seq["role"]] or 0) >= ROLE_FLOOR]
    if not fitting:
        missing = sorted({name for cid in base for name in cands[cid].get("missing", {}).get(seq["role"], [])})
        return f"{window}; no moment fits the role {seq['role']}" + (f" (not measured or labelled: {', '.join(missing)})" if missing else "")
    return (f"{window}; {len(fitting)} moment(s) fit the role, lasting {say(min(_least(cands[cid]) for cid in fitting))} at the shortest and "
            f"{say(sum(cands[cid]['frames'] for cid in fitting))} together, before overlaps and moments used earlier"
            + ("" if non_linear else " and the order of each source (non_linear: true for a montage)"))


def _admit(seq, subset, placed, cands, before, together, linked):
    """(score, order) when this subset may fill the sequence after the placed moments, else None. Every rule is a hard constraint."""
    full, least = sum(cands[cid]["frames"] for cid in subset), sum(_least(cands[cid]) if cid not in seq["anchors"] else cands[cid]["frames"] for cid in subset)
    if full < seq["lo"] or least > seq["span"]:
        return None
    total = min(full, seq["span"])
    members = set(subset)
    if len(members) != len(subset) or members & placed.keys():
        return None
    groups = [cands[cid]["group"] for cid in subset if cands[cid]["group"]]
    used = {cands[cid]["group"] for cid in placed if cands[cid]["group"]}
    if len(set(groups)) != len(groups) or used & set(groups):
        return None
    for first, second in before:
        if first in members and second in placed:
            return None
    for first, second in together:
        if (first in members and second in placed) or (second in members and first in placed):
            return None
    order = _topo_canonical(subset, before, cands)
    if order is None:
        return None
    rank = {cid: number for number, cid in enumerate(order)}
    for first, second in together:
        if first in members and second in members and abs(rank[first] - rank[second]) != 1:
            return None
    for cid in subset:
        cand = cands[cid]
        for other in list(placed) + [o for o in subset if o != cid]:
            if other == cid or cands[other]["source"] != cand["source"]:
                continue
            ocand = cands[other]
            if cand["start"] < ocand["end"] and ocand["start"] < cand["end"]:
                return None
            earlier = other in placed or rank[other] < rank[cid]
            first, second = (other, cid) if earlier else (cid, other)
            if linked is not None and cands[first]["start"] > cands[second]["start"] and frozenset((first, second)) not in linked:
                return None   # the story would play this source out of order: only a declared non-linear move or montage allows it
    # The fit of what fills the sequence, frame by frame: many short moments are not better than one that fits, and what stays empty counts against it.
    value = (sum((cands[cid]["fits"][seq["role"]] or 0.0) * frames for cid, frames in _lengths(seq, subset, cands).items()) - (seq["span"] - total)) / max(seq["span"], 1)
    return round(value, 9), order


def _clashes(cands):
    """The moments that can never share a story with each one: overlapping on the same source, or duplicates."""
    found = {cid: set() for cid in cands}
    for first, second in itertools.combinations(cands, 2):
        a, b = cands[first], cands[second]
        if (a["source"] == b["source"] and a["start"] < b["end"] and b["start"] < a["end"]) or (a["group"] and a["group"] == b["group"]):
            found[first].add(second)
            found[second].add(first)
    return found


def _room(free, clashes, cands):
    """(moments, frames) that these could still give, at most: of two that exclude each other only the longer one counts."""
    moments = frames = 0
    left = set(free)
    for cid in sorted(free):
        if cid not in left:
            continue
        left.discard(cid)
        rival = next((other for other in sorted(clashes[cid] & left)), None)
        left.discard(rival)
        moments, frames = moments + 1, frames + max(cands[cid]["frames"], cands[rival]["frames"] if rival else 0)
    return moments, frames


def _search(seqs, cands, constraints, beam, free=False):
    """Beam search over the sequences in chronology. Returns the best complete arrangement, or the sequence where no state survived.
    complete is False when a bound (pool, moments per sequence, beam) cut the search: then no failure is a proof."""
    before = [(a, b) for kind, a, b in constraints if kind == "before"]
    together = [(a, b) for kind, a, b in constraints if kind == "together"]
    linked = None if free else {frozenset((a, b)) for kind, a, b in constraints if kind == "non_linear"}   # None: any order is allowed
    excluded = {a for kind, a, _b in constraints if kind == "exclude"}
    anchored = {cid for seq in seqs for cid in seq["anchors"]}
    base = [cid for cid, cand in cands.items() if cid not in anchored and cid not in excluded and not cand["rejected"] and not cand["review"]]
    complete, states = True, [(0.0, {}, [])]
    # What the sequences after each one still ask of the free moments: a state that leaves less can never be completed, so it is dropped.
    # Asked together by every later sequence that can only take moments one of them can take too, in frames and in moments.
    asked = [max(0, seq["lo"] - sum(cands[cid]["frames"] for cid in seq["anchors"] if cid in cands)) for seq in seqs]
    longest, clashes = max((cands[cid]["frames"] for cid in base), default=1), _clashes(cands)
    fitting = [{cid for cid in base if (cands[cid]["fits"][seq["role"]] or 0) >= ROLE_FLOOR} for seq in seqs]
    for number, seq in enumerate(seqs):
        grown, offered = [], 0
        needs = []
        for after in range(number + 1, len(seqs)):
            sharing = [other for other in range(number + 1, len(seqs)) if fitting[other] <= fitting[after] and asked[other]]
            if sharing:
                needs.append((fitting[after], sum(asked[other] for other in sharing), sum(-(-asked[other] // longest) for other in sharing)))
        for score, placed, picks in states:
            # the pool is per state: a moment already placed in this branch is not offered again, so a long story can use every moment
            pool = [cid for cid in base if cid not in placed and cands[cid]["fits"][seq["role"]] is not None and cands[cid]["fits"][seq["role"]] >= ROLE_FLOOR]
            pool.sort(key=lambda cid: (-cands[cid]["fits"][seq["role"]], cid))
            offered = max(offered, len(pool))
            if len(pool) > POOL:
                complete, pool = False, pool[:POOL]
            if len(pool) > MAX_PICKS:
                complete = False
            for size in range(min(MAX_PICKS, len(pool)) + 1):
                for combo in itertools.combinations(pool, size):
                    verdict = _admit(seq, seq["anchors"] + list(combo), placed, cands, before, together, linked)
                    if verdict is not None:
                        used = placed.keys() | set(combo) | set(seq["anchors"])
                        open_ = {cid for cid in base if cid not in used and not clashes[cid] & used}
                        if any(moments > room[0] or frames > room[1] for able, frames, moments in needs for room in [_room(open_ & able, clashes, cands)]):
                            continue
                        grown.append((score + verdict[0], {**placed, **dict.fromkeys(verdict[1], number)}, picks + [verdict[1]]))
        if not grown:
            return {"failed": seq["id"], "complete": complete, "pool": offered}
        grown.sort(key=lambda state: (-state[0], sorted(state[1])))
        if len(grown) > beam:
            complete, grown = False, grown[:beam]
        states = grown
    score, _placed, picks = states[0]
    return {"failed": None, "complete": complete, "score": round(score, 9), "picks": picks}


def _why(cid, cand, picked, cands, excluded):
    if cand["rejected"]:
        return "rejected by a decision"
    if cand["review"]:
        return f"speech boundary unknown ({', '.join(cand['flags'])}): review before use"
    if cid in excluded:
        return "excluded by a constraint"
    if all(value is None for value in cand["fits"].values()):
        return "no role can be scored: dimension evidence is missing"
    for other in picked:
        if cand["group"] and cands[other]["group"] == cand["group"]:
            return f"duplicate of {other} (group {cand['group']})"
    for other in picked:
        ocand = cands[other]
        if ocand["source"] == cand["source"] and ocand["start"] < cand["end"] and cand["start"] < ocand["end"]:
            return f"overlaps {other} on the same source"
    best = max(((role, value) for role, value in cand["fits"].items() if value is not None), key=lambda pair: (pair[1], pair[0]))
    return f"ranked below the picks: best role {best[0]} fit {best[1]:.2f}; out of the window or the budget"


def _compose(seqs, cands, picks, constraints, fps):
    excluded = {a for kind, a, _b in constraints if kind == "exclude"}
    order, sequences, picked, unresolved = [], [], {}, []
    for seq, moments in zip(seqs, picks):
        at = seq["start"]
        lengths = _lengths(seq, moments, cands)
        for cid in moments:
            cand, frames, begin = cands[cid], lengths[cid], clocks.exact(cands[cid]["start"])
            picked[cid] = seq["id"]
            missing = cand.get("missing", {}).get(seq["role"])
            why = "anchored in this sequence" if cid in seq["anchors"] else f"{seq['role']} fit {cand['fits'][seq['role']]:.2f}" + (f" without {', '.join(missing)}" if missing else "")
            if frames < cand["frames"]:
                # Taken from both ends in proportion to what lies outside the core, so that the anchor stays where it is in the story.
                before, after = max(0.0, cand["core"][0] - cand["start"]), max(0.0, cand["end"] - cand["core"][1])
                begin += clocks.frame_time(round((cand["frames"] - frames) * before / ((before + after) or 1)), fps)
                why += f"; shortened from {float(clocks.frame_time(cand['frames'], fps)):.1f} s around its anchor"
                if cand.get("payoff_end") is not None and begin + clocks.frame_time(frames, fps) < clocks.exact(cand["payoff_end"]):
                    why += "; the payoff beyond the core is cut"   # a requested payoff the shortened moment no longer holds is flagged, never silent
            order.append({"candidate": cid, "source": cand["source"], "in": clocks.text(begin), "sequence": seq["id"], "start": at, "frames": frames, "why": why})
            at += frames
        filled = at - seq["start"]
        if filled < seq["span"]:
            unresolved.append(f"{seq['id']}: {seq['span'] - filled} of its {seq['span']} frames are not filled by any candidate")
        sequences.append({"id": seq["id"], "role": seq["role"], "purpose": seq["purpose"], "start": seq["start"], "end": seq["start"] + seq["span"],
                          "min": seq["lo"], "preferred": seq["pref"], "max": seq["max"], "filled": filled, "optional": seq["optional"],
                          "overlap": seq["overlap"], **({"mood": seq["mood"]} if "mood" in seq else {})})
    discarded = []
    for cid in sorted(cands):
        if cid in picked:
            continue
        cand = cands[cid]
        options = sorted(({"role": role, "fit": value} for role, value in cand["fits"].items() if (value or -1) >= ROLE_FLOOR),
                         key=lambda option: (-option["fit"], option["role"]))
        discarded.append({"candidate": cid, "why": _why(cid, cand, picked, cands, excluded), "roles": options})
        if cand["review"]:
            unresolved.append(f"{cid}: speech boundary unknown ({', '.join(cand['flags'])}): review before use")
    unused = [{"sequence": seq["id"], "role": seq["role"], "why": "optional sequence: no moment chosen"} for seq, moments in zip(seqs, picks)
              if seq["optional"] and not moments]
    return sequences, order, discarded, unresolved, unused


def _continuity(call, order, fps):
    """Review items for a kept utterance that opens with a pronoun or demonstrative when the utterance before it is not kept.
    Reads the transcript only (speech observations); never changes the order. Returns (items, note)."""
    from .index import DB_NAME, open_index
    if not (call.ws.folder / "index" / DB_NAME).exists():
        return [], {"checked": 0, "not_checked": "no media index: nothing was compared"}
    review, checked, without = [], 0, 0
    kept = [(item["source"], Fraction(item["in"]), Fraction(item["in"]) + Fraction(item["frames"]) / fps) for item in order]
    with open_index(call.ws) as index:
        for item in order:
            begin, finish = Fraction(item["in"]), Fraction(item["in"]) + Fraction(item["frames"]) / fps
            opening = next((row for row in index.observations(source=item["source"], kinds=["speech"], start=float(begin), end=float(finish))
                            if str(row["value"].get("text", "")).strip()), None)
            if opening is None:
                without += 1
                continue
            checked += 1
            found = re.search(r"[^\W\d_]+", str(opening["value"]["text"]).lower())
            word = found.group(0) if found else ""
            if word not in PRONOUNS:
                continue
            earlier = [row for row in index.observations(source=item["source"], kinds=["speech"], start=max(0.0, opening["start"] - PREVIOUS_SECONDS),
                                                       end=opening["start"]) if row["end"] <= opening["start"] + 1e-9 and str(row["value"].get("text", "")).strip()]
            if not earlier:
                continue
            before = max(earlier, key=lambda row: row["end"])
            if any(source == item["source"] and other_start < float(before["end"]) and float(before["start"]) < other_end for source, other_start, other_end in kept):
                continue
            review.append(f"{item['candidate']}: opens with '{word}' (speech at {opening['start']:.2f} s) and the utterance before it "
                          f"({before['start']:.2f}-{before['end']:.2f} s) is not kept: review the reference before use; nothing was changed")
    return review, {"checked": checked, "no_transcript": without}


def _curve(points, sequences, order, length, cands):
    """Target points (given, or one per sequence from its role), the measured intensity of each moment, planned pauses and where
    the measure leaves its tolerance outside a pause. A missing measure is listed as absent, never as zero."""
    if points:
        targets = sorted((dict(point) for point in points), key=lambda point: point["at"])
    else:
        targets = [{"at": round((seq["start"] + (seq["end"] - seq["start"]) / 2) / length, 6), "level": ROLE_LEVEL[seq["role"]],
                    "tolerance": 0.25 if seq["role"] == "breathing" else 0.15, **({"pause": True, "note": "planned pause: breathing room"}
                                                                                if seq["role"] == "breathing" else {})} for seq in sequences]
    measured = []
    for item in order:
        level = cands[item["candidate"]]["intensity"]
        measured.append({"at": round((item["start"] + item["frames"] / 2) / length, 6), "candidate": item["candidate"], "sequence": item["sequence"],
                         "level": level, "reason": None if level is not None else "intensity not measured"})
    pauses = [{"at": point["at"], "why": point.get("note") or "planned pause"} for point in targets if point.get("pause")]
    deviations = []
    for row in measured:
        if row["level"] is None:
            continue
        level, tolerance = _level_at(targets, row["at"])
        if abs(row["level"] - level) > tolerance and not any(abs(pause["at"] - row["at"]) <= PAUSE_NEAR for pause in pauses):
            deviations.append({"at": row["at"], "candidate": row["candidate"], "measured": row["level"], "target": round(level, 3),
                               "delta": round(row["level"] - level, 3)})
    return {"targets": targets, "measured": measured, "pauses": pauses, "absent": sum(1 for row in measured if row["level"] is None),
            "deviations": deviations}


def _anchor_pins(items, cands):
    """Gives each pinned moment that no sequence names to the sequence whose role it fits best and that can hold it. Told in the reply."""
    named, told = {cid for item in items for cid in item["anchors"]}, []
    for cid in sorted(cands):
        cand = cands[cid]
        if not cand["pinned"] or cand["rejected"] or cid in named:
            continue
        seconds = cand["end"] - cand["start"]
        fits = [(cand["fits"][item["role"]], -index) for index, item in enumerate(items) if cand["fits"][item["role"]] is not None
                and item["max"] >= seconds + sum(cands[other]["end"] - cands[other]["start"] for other in item["anchors"] if other in cands)]
        if fits:
            item = items[-max(fits)[1]]
            item["anchors"] = [*item["anchors"], cid]
            told.append({"candidate": cid, "sequence": item["id"], "why": f"pinned; best fit is {item['role']} ({max(fits)[0]:.2f})"})
    return told


def _unfilled(plan):
    return sum(row["end"] - row["start"] - row["filled"] for row in plan.get("sequences", []))


def _draft(call, request, stage="arrange"):
    """_plan, and with fill the best of a few rounds in which the time that a sequence cannot fill goes to those that can hold more.
    A sequence never passes its own maximum; one that no moment fills is shortened to what it holds."""
    first = best = plan = _plan(call, request, stage)
    if stage != "arrange" or not request.get("fill"):
        return plan
    for _ in range(FILL_ROUNDS):
        if plan["status"] != "partial" or not _unfilled(plan):
            break
        fps, held = plan["fps"], {row["id"]: row for row in plan["sequences"]}
        seconds = lambda frames: float(clocks.frame_time(frames, fps))
        span = {ident: row["end"] - row["start"] for ident, row in held.items()}
        room = {ident: max(0, row["max"] - span[ident]) for ident, row in held.items() if row["filled"] == span[ident]}
        if not sum(room.values()):
            break
        spare, structure = min(_unfilled(plan), sum(room.values())), []
        for item in plan["outline"]["order"]:
            row = held[item["id"]]
            wanted = span[item["id"]] + round(spare * room[item["id"]] / sum(room.values())) if item["id"] in room else row["filled"]
            changed = {"preferred": seconds(wanted), "min": min(item["min"], seconds(wanted)), "max": max(item["max"], seconds(wanted)) if item["id"] in room else seconds(wanted)}
            structure.append({**{key: value for key, value in item.items() if key in PURPOSE_KEYS}, **changed})
        plan = _plan(call, {**request, "structure": structure}, stage)
        if plan["status"] not in ("solved", "partial"):
            break
        if _unfilled(plan) < _unfilled(best):
            best = plan
    if best is not first:
        before = {row["id"]: row["end"] - row["start"] for row in first["sequences"]}
        best["pins_placed"] = first["pins_placed"]
        best["lengths_changed"] = [{"sequence": row["id"], "from_frames": before[row["id"]], "to_frames": row["end"] - row["start"]}
                                   for row in best["sequences"] if row["end"] - row["start"] != before[row["id"]]]
    return best


def _plan(call, request, stage):
    """The whole plan from the request. stage: outline (no length needed), allocate (frames only) or arrange (the moments too)."""
    brief_id = request.get("brief")
    brief = sealed = None
    if brief_id:
        brief, info = call.document(brief_id, "brief")
        sealed = "sealed" in info
    sel_id, selection = _selection(call, request, brief_id)
    budget = _budget(request, brief)
    items = _structure(request, budget)
    constraints = _constraints(request.get("constraints", []))
    cands = _candidates(selection)
    pinned = _anchor_pins(items, cands) if stage == "arrange" else []
    outline = _outline(items, constraints, cands)
    plan = {"pins_placed": pinned, "brief": brief_id, "sealed": sealed, "selection": sel_id, "delivery": budget and budget["delivery"], "outline": outline, "budget": None,
            "status": None, "reason": None, "shortfall": None}
    if not outline["ok"]:
        named = [f"{row['kind']} {row.get('sequence') or row.get('candidate') or row.get('candidates')}" for row in (outline["dangling"] + outline["contradictions"])[:3]]
        named += [f"cycle {' > '.join(cycle['sequences'])}" for cycle in outline["cycles"][:2]]
        return {**plan, "status": "conflict", "reason": "the outline has dangling references, cycles or contradictions: " + "; ".join(named)}
    if budget is None:
        return plan
    fps = budget["fps"]
    length = _fr(budget["seconds"], fps)
    plan["budget"] = {"seconds": budget["seconds"], "rate": _rate_text(fps), "frames": length, "delivery": budget["delivery"],
                      "snap": clocks.snap(budget["seconds"], fps).told(fps)}
    for cand in cands.values():
        cand["frames"] = max(1, _fr(cand["end"], fps) - _fr(cand["start"], fps))
        cand["least"] = max(1, _fr(cand["core"][1], fps) - _fr(cand["core"][0], fps))
    rows = []
    for index, item in enumerate(outline["order"]):
        floor = sum(cands[cid]["frames"] for cid in item["anchors"] if cid in cands)
        low = max(_fr(item["min"], fps), floor, 0 if item["optional"] else 1)
        pref = _fr(item["preferred"], fps)
        rows.append((low, pref, max(_fr(item["max"], fps), low, pref), _fr(item["overlap"], fps) if index else 0))
    frames, shortfall = _allocate(length, rows)
    if shortfall:
        if shortfall["kind"] == "minimum":
            shortfall["affected"] = [item["id"] for number, item in enumerate(outline["order"]) if number in shortfall["affected"]]
        shortfall["seconds"] = round(float(clocks.frame_time(shortfall["frames"], fps)), 3)
        return {**plan, "status": "conflict", "reason": shortfall["why"], "shortfall": shortfall}
    seqs, start = [], 0
    for index, (item, span, row) in enumerate(zip(outline["order"], frames, rows)):
        if index:
            # an overlap longer than either sequence would end the story before its own last sequence: the visible span would be wrong
            if row[3] > min(frames[index - 1], span):
                return {**plan, "status": "conflict", "reason": f"sequence {item['id']} overlaps the previous one by {row[3]} frames: "
                                                                f"more than the shorter of the two ({min(frames[index - 1], span)} frames)"}
            start += frames[index - 1] - row[3]
        seqs.append({"id": item["id"], "role": item["role"], "purpose": item["purpose"], "optional": item["optional"], "anchors": item["anchors"],
                     "lo": row[0], "pref": row[1], "max": row[2], "overlap": row[3], "span": span, "start": start,
                     **({"mood": item["mood"]} if "mood" in item else {})})
    plan["allocation"] = [{"id": seq["id"], "role": seq["role"], "min": seq["lo"], "preferred": seq["pref"], "max": seq["max"], "frames": seq["span"],
                           "start": seq["start"], "end": seq["start"] + seq["span"], "overlap": seq["overlap"]} for seq in seqs]
    plan["visible_frames"] = seqs[-1]["start"] + seqs[-1]["span"]
    if stage in ("outline", "allocate"):
        return plan
    beam = request.get("beam", BEAM)
    found = _search(seqs, cands, constraints, beam, request.get("non_linear", False))
    plan["search"] = {"method": "beam", "beam": beam, "pool": POOL, "max_picks": MAX_PICKS, "complete": found["complete"]}
    if found["failed"]:
        bound = "" if found["complete"] else f" (bounded: beam {beam}, {POOL} candidates offered per sequence, {MAX_PICKS} moments per sequence)"
        plan["status"] = "conflict" if found["complete"] else "exhausted"
        # the search fails first at found["failed"]; the cause can sit in a later sequence's needs, so the reason names the search, not one window
        plan["reason"] = (f"proven conflict: no moment set fills the sequences in order; the search first fails at sequence {found['failed']}" if found["complete"] else
                          f"bounded search exhausted at sequence {found['failed']}{bound}: no solution inside the bound; not a proof of impossibility")
        seq = next(item for item in seqs if item["id"] == found["failed"])
        plan["reason"] += f". {seq['id']}: {_blocked(seq, cands, [cid for cid, cand in cands.items() if not cand['rejected'] and not cand['review']], fps, bool(request.get('non_linear')))}"
        plan["search"]["failed_at"] = found["failed"]
        return plan
    sequences, order, discarded, unresolved, unused = _compose(seqs, cands, found["picks"], constraints, fps)
    review, plan["search"]["continuity"] = _continuity(call, order, fps)
    unresolved += review
    plan.update(sequences=sequences, order=order, discarded=discarded, unresolved=unresolved, unused_roles=unused,
                status="partial" if unresolved else "solved", score=found["score"], length=length, fps=fps)
    plan["curve"] = _curve(request.get("points"), sequences, order, length, cands)
    return plan


# Actions

def _outline_action(call, request):
    plan = _draft(call, request, "outline")
    outline = plan["outline"]
    return {"brief": plan["brief"], "sealed": plan["sealed"], "selection": plan["selection"], "ok": outline["ok"], "budget": plan["budget"],
            "purposes": outline["purposes"], "dangling": outline["dangling"][:20], "dangling_total": len(outline["dangling"]),
            "contradictions": outline["contradictions"][:20], "cycles": outline["cycles"],
            "next": "No problem found: allocate the frames next." if outline["ok"] else "Fix the dangling, cycle or contradiction items, then outline again."}


def _allocate_action(call, request):
    plan = _draft(call, request, "allocate")
    return {"budget": plan["budget"], "status": plan["status"], "reason": plan["reason"], "shortfall": plan["shortfall"],
            "sequences": plan.get("allocation", []), "visible_frames": plan.get("visible_frames"),
            "matches_target": plan.get("visible_frames") == (plan["budget"] or {}).get("frames"),
            "method": "largest remainder within each [min, max]; an overlap counts once",
            "next": "Arrange the moments next." if plan["status"] is None else "Fix the shortfall (its options) and allocate again."}


def _curve_action(call, request):
    plan = _draft(call, request)
    if plan.get("curve") is None:
        raise ToolError(plan["reason"] or "A curve needs a length (seconds with rate, or a delivery of the brief) and a valid outline. Nothing was computed.")
    curve = plan["curve"]
    return {"targets": curve["targets"], "pauses": curve["pauses"], "absent": curve["absent"], "measured": curve["measured"][:50],
            "measured_total": len(curve["measured"]), "deviations": curve["deviations"][:20], "deviations_total": len(curve["deviations"]),
            "next": "Points are stored with store. A deviation is a proxy measure outside a target, not a defect: silence or a static shot can be intended. "
                    "A planned pause and an absent measure are not defects either."}


def _arrange_action(call, request):
    plan = _draft(call, request)
    if plan["status"] not in ("solved", "partial"):
        return {"status": plan["status"], "reason": plan["reason"], "search": plan.get("search"), "shortfall": plan["shortfall"],
                "next": "Change the structure, anchors or constraints, then arrange again."}
    generation = f"{plan['selection']}|{plan['brief']}|{plan['status']}|{len(plan['order'])}"
    return {"status": plan["status"], "score": plan["score"], "search": plan["search"], "sequences": plan["sequences"], "order": plan["order"],
            "unused_roles": plan["unused_roles"], "unresolved": plan["unresolved"][:20], "unresolved_total": len(plan["unresolved"]),
            **({"pins_placed": plan["pins_placed"]} if plan["pins_placed"] else {}), **({"lengths_changed": plan["lengths_changed"]} if plan.get("lengths_changed") else {}),
            **call.page("discarded", plan["discarded"], generation),
            "next": "discarded lists each moment not used, with its reason; continue with cursor. store keeps this arrangement."}


def _store_action(call, request):
    plan = _draft(call, request)
    if not plan["brief"]:   # E1: a story is planned from a sealed brief; without one nothing ties it to the person's intent
        raise ToolError("A story is stored only with its brief: pass brief (a sealed brief id). Nothing was stored.")
    if not plan["sealed"]:
        raise ToolError("The brief is not sealed: seal it first (cutbridge_brief seal). Nothing was stored.")
    if plan["budget"] is None and plan["status"] is None:   # no length: _draft stops before the budget exists
        raise ToolError("A story needs a length: give seconds with rate, or a delivery of the brief. Nothing was stored.")
    if plan["status"] not in ("solved", "partial"):
        raise ToolError(f"Nothing was stored: {plan['status']}: {plan['reason']}.")
    constraints = [{key: value for key, value in item.items()} for item in request.get("constraints", [])]
    structure = [{key: value for key, value in item.items() if key in PURPOSE_KEYS} for item in plan["outline"]["order"]]
    fields = {"timeline": {"rate": plan["budget"]["rate"], "length": plan["budget"]["frames"]}, "structure": structure, "constraints": constraints,
              "sequences": plan["sequences"], "curve": plan["curve"]["targets"], "order": plan["order"], "discarded": plan["discarded"],
              "unresolved": plan["unresolved"], "status": plan["status"], "search": plan["search"],
              **{key: plan[key] for key in ("brief", "selection", "delivery") if plan.get(key)}, **({"non_linear": True} if request.get("non_linear") else {})}
    written = call.put("story", fields, request.get("supersedes"))
    return {"id": written["id"], "seq": written["seq"], "hash": written["hash"], "status": plan["status"], "sequences": len(plan["sequences"]),
            "order": len(plan["order"]), "unresolved": plan["unresolved"][:20], "unresolved_total": len(plan["unresolved"]),
            **({"warnings": written["warnings"]} if "warnings" in written else {}),
            "next": "Critique the story next (critique), then plan the edit from it (cutbridge_edit_plan store)."}


def _critique(call, request):
    story, _info = call.document(request["story"], "story")
    fps, length = clocks.rate(story["timeline"]["rate"]), story["timeline"]["length"]
    sequences, order, curve = story["sequences"], story["order"], story["curve"]
    brief = call.document(story["brief"], "brief")[0] if story.get("brief") else None
    statements = brief.get("statements", []) if brief else []
    deliveries = brief.get("deliveries", []) if brief else []
    pauses = {seq["id"] for seq in sequences if seq["role"] == "breathing"}
    per_second = float(fps)
    findings = []

    def related(*topics):
        for item in statements:
            if item["topic"] in topics:
                return {"topic": item["topic"], "strength": item["strength"], "text": item["text"][:200]}
        return None

    def add(check, start, end, why, confidence, topics=(), contract=False):
        findings.append({"check": check, "range": {"domain": "timeline", "start": start, "end": end},
                         "seconds": [float(clocks.frame_time(start, fps)), float(clocks.frame_time(end, fps))], "rationale": why,
                         "brief": related(*topics), "confidence": confidence, "kind": "contract" if contract else "artistic",
                         "note": "contract: a delivery requirement" if contract else "artistic, not a delivery failure"})

    if sequences and sequences[0]["id"] not in pauses and sequences[0]["end"] - sequences[0]["start"] > OPENING_SECONDS * per_second:
        first = sequences[0]
        add("slow_opening", first["start"], first["end"], f"the first sequence lasts {(first['end'] - first['start']) / per_second:.1f} s; "
            f"the beat sheet keeps the hook within {OPENING_SECONDS:g} s", "low", ("opening", "hook", "pacing"))
    steady = any(item.get("topic") in STEADY_TOPICS and any(word in item["text"].casefold() for word in STEADY_WORDS) for item in statements)
    levels = [point["level"] for point in curve]   # a brief that asks for a steady or minimalist cut wants equal lengths and a flat curve
    if not steady and len(levels) >= 3 and max(levels) - min(levels) < FLAT_RANGE and not any(point.get("pause") for point in curve):
        add("flat_progression", 0, length, f"the target curve varies by {max(levels) - min(levels):.2f} over the whole story", "low", ("pacing", "energy"))
    run = 1
    for index in range(1, len(order) + 1):
        if index < len(order) and abs(order[index]["frames"] - order[index - 1]["frames"]) <= 1:
            run += 1
            continue
        if run >= REPEAT_RUN and not steady:
            first, last = order[index - run], order[index - 1]
            add("repetitive_lengths", first["start"], last["start"] + last["frames"], f"{run} moments in a row last the same length (within one frame)",
                "low", ("pacing", "rhythm"))
        run = 1
    totals = {}
    for item in order:
        totals[item["source"]] = totals.get(item["source"], 0) + item["frames"]
    if len(totals) >= 2 and sum(totals.values()):
        top = max(sorted(totals), key=lambda source: totals[source])
        if totals[top] / sum(totals.values()) > SOURCE_SHARE:
            own = [item for item in order if item["source"] == top]
            add("source_overuse", own[0]["start"], own[-1]["start"] + own[-1]["frames"],
                f"one source supplies {totals[top] / sum(totals.values()):.0%} of the story's frames", "medium", ("source", "variety", "footage"))
    spans = []
    for item in order:
        begin = float(Fraction(item["in"]))
        finish = begin + item["frames"] / per_second
        if any(source == item["source"] and begin < other_end and other_start < finish for source, other_start, other_end in spans):
            add("repeated_moment", item["start"], item["start"] + item["frames"], "this moment overlaps an earlier one from the same source",
                "high", ("repetition",))
        spans.append((item["source"], begin, finish))
    if request.get("plan"):
        plan_doc = call.document(request["plan"], "edit_plan")[0]
        plan_per_second = float(clocks.rate(plan_doc["timeline"]["rate"]))   # the plan's items count its own frames: bucket in seconds
        counts = {}
        for item in plan_doc["items"]:
            if item.get("effects"):
                key = int(item["start"] / plan_per_second // DENSITY_SECONDS)
                counts[key] = counts.get(key, 0) + len(item["effects"])
        for key, count in sorted(counts.items()):
            if count > EFFECTS_PER_WINDOW:
                first, last = round(key * DENSITY_SECONDS * per_second), round((key + 1) * DENSITY_SECONDS * per_second)   # story frames
                add("effect_density", first, last, f"{count} effects in {DENSITY_SECONDS:g} s of the plan", "medium", ("effects", "style"))
    for first, second in zip(sequences, sequences[1:]):
        if first["id"] in pauses or second["id"] in pauses:
            continue
        before_level, _ = _level_at(curve, (first["start"] + (first["end"] - first["start"]) / 2) / length)
        after_level, _ = _level_at(curve, (second["start"] + (second["end"] - second["start"]) / 2) / length)
        if abs(before_level - after_level) > ABRUPT_LEVEL:
            add("abrupt_change", max(first["start"], first["end"] - 1), min(second["end"], first["end"] + 1),
                f"the target level jumps by {abs(before_level - after_level):.2f} between {first['id']} and {second['id']} with no planned pause",
                "low", ("pacing", "transition"))
    for index, seq in enumerate(sequences):
        if seq["role"] in ("climax", "ending") and not any(prior["role"] in SETUP_ROLES for prior in sequences[:index]):
            add("unsupported_payoff", seq["start"], seq["end"], f"{seq['id']} pays off before any setup in the story", "medium", ("payoff", "setup"))
    if len(sequences) >= 2 and sequences[-1]["role"] == "ending" and sequences[-2]["role"] not in ("climax", "build_up", "development", "transition"):
        add("ending_unprepared", sequences[-1]["start"], sequences[-1]["end"],
            f"the ending follows a {sequences[-2]['role']}: no climax or build-up prepares it", "medium", ("ending", "payoff"))
    delivery = next((item for item in deliveries if item["name"] == story.get("delivery")), None) if story.get("delivery") else (
        deliveries[0] if len(deliveries) == 1 else None)
    if delivery and "duration_seconds" in delivery:
        seconds, tolerance = float(clocks.frame_time(length, fps)), float(delivery.get("tolerance_seconds", 0))
        if abs(seconds - delivery["duration_seconds"]) > tolerance:
            add("length_contract", 0, length, f"the story runs {seconds:.2f} s; the brief asks {delivery['duration_seconds']} s (tolerance {tolerance:g} s)",
                "high", ("duration", "length"), contract=True)
    findings.sort(key=lambda item: (item["range"]["start"], item["check"]))
    failures = [item for item in findings if item["kind"] == "contract"]
    return {"story": request["story"], "findings": findings[:50], "findings_total": len(findings),
            "delivery": {"ok": not failures, "failures": failures[:10]}, "artistic": sum(1 for item in findings if item["kind"] == "artistic"),
            "not_checked": ["picture and sound quality (no measures in the story)", "phrase continuity beyond the highlight flags and the first-word pronoun check",
                            "payoff evidence beyond the setup and the role", "effect density without a plan", "music sync (see the music map)"],
            "next": "Artistic findings are suggestions with their ranges; they never fail the delivery."}


ACTIONS = {
    "outline": Action(_outline_action, obj(DRAFT), "Ordered sequences with windows, dependencies, anchors and the dangling, cyclic and contradictory items.",
                      example={"seconds": 90, "rate": "30"}, conditions=("A structure or a length is needed: the beat sheet scales to seconds.",
                                                                          "Anchors and constraints name candidates of the selection; "
                                                                          "a rejected or unknown one is dangling.")),
    "allocate": Action(_allocate_action, obj(DRAFT), "Integer frame budget per sequence: min, preferred and max, with overlaps counted once.",
                       example={"seconds": 45, "rate": "30000/1001"},
                       conditions=("The spans sum to the target to one frame; a shortfall names the smallest conflicting set when it is proven minimal.",)),
    "curve": Action(_curve_action, obj(DRAFT), "Target intensity points with tolerance, measured proxies over them and the planned pauses.",
                    example={"seconds": 90, "rate": "30", "points": [{"at": 0.5, "level": 0.2, "tolerance": 0.1, "pause": True}]},
                    conditions=("Points are checked against the story's own moments; a missing measure is absent, never zero.",)),
    "arrange": Action(_arrange_action, obj(DRAFT), "Bounded search for the moments of each sequence, with discarded alternatives and their reasons.",
                      access="read", example={"seconds": 90, "rate": "30", "beam": 64}, pages="discarded",
                      conditions=("Anchors and constraints are hard. exhausted means the bound stopped the search; conflict is proven within the pool.",
                                  "Continue with cursor: the arrangement is recomputed from the same inputs, never from a stored state.")),
    "critique": Action(_critique, obj({"story": ID, "plan": ID}, ("story",)),
                       "Structural findings on a stored story: slow opening, flat curve, repetition, source overuse, abrupt change, payoff and ending.",
                       example={"story": "story0001"},
                       conditions=("Each finding has a range, a rationale and the brief statement it relates to. Artistic findings never fail delivery.",)),
    "store": Action(_store_action, obj({**DRAFT, "supersedes": ID}), "Stores the arrangement as a story document (the brief must be sealed).",
                    access="store", example={"seconds": 90, "rate": "30"},
                    conditions=("Refused while the outline has problems, the shortfall is proven or the search is exhausted.",
                                "A partial story keeps its unresolved items in the document.")),
}
