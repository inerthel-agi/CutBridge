"""Creative variants (lot H1-H8): independent treatments of one edit, their lineage, local sketches, blind review, adoption and combination.

A variant is a new edit_plan document whose inputs name its parent, plus a `variant` document that records how it was made: the direction,
the structural distance from the parent, the content digest and the budget slot it spent. Parents are never changed. A sketch is a local
rhythm mockup made with FFmpeg (picture clips at low resolution, no audio, no effects): never a render, and no VEGAS job starts. A version
that differs from another only by name or colour has the same content digest and is refused before work or spending.
Excerpt: the exact vegas_render request for a variant's first seconds is stored and described; nothing is submitted.
Limits: story drafts place no effects, so a direction's effect density is its fade pattern; a sketch draws a ramp at its average speed
(the source it reads follows clocks.consumed, the curve is not drawn); sparse sources may leave a direction without a distinct version
(generate says so); the comparison reads plans and sketch lengths, not the picture or sound of a render.
"""

import copy
import html
import json
from fractions import Fraction
from pathlib import Path
import shutil

from . import brief as briefs, clocks, direction, edit_plan, media, music, report, story
from .editorial import Action, OUT_FILE, OUT_FOLDER
from .records.common import ID, IDS, strings
from .schemas import TEXT, ToolError, obj

DIRECTIONS = {
    "cinematic": {"stretch": 1.25, "fades": "sequence_edges", "exclude_climax": False,
                  "differs": {"structure": "longer windows for the climax and ending (preferred x1.25)", "timing": "fewer, longer clips",
                              "effects": "fade in and out at every sequence edge", "music": "cuts on phrase starts", "emphasis": "picture and held reveals"},
                  "may_vary": ["clip lengths inside their windows", "which moments fill optional sequences", "fade lengths"]},
    "dynamic": {"stretch": 0.6, "fades": "none", "exclude_climax": False,
                "differs": {"structure": "shorter windows (preferred x0.6)", "timing": "more, shorter clips", "effects": "hard cuts only",
                            "music": "a cut on every accent", "emphasis": "rhythm and impact"},
                "may_vary": ["clip lengths inside their windows", "which moments fill optional sequences", "cut rhythm"]},
    "narrative": {"stretch": 1.0, "fades": "act_edges", "exclude_climax": False,
                  "differs": {"structure": "story windows unchanged", "timing": "story timing", "effects": "fades only at the first and last sequence",
                              "music": "cuts at section changes", "emphasis": "setup and the order of events"},
                  "may_vary": ["order of optional moments", "fade lengths"]},
    "experimental": {"stretch": 1.0, "fades": "climax", "exclude_climax": True,
                     "differs": {"structure": "the plan's first climax moment is excluded from the search", "timing": "story windows unchanged",
                                 "effects": "fades on the climax sequence only", "music": "off-beat cuts allowed", "emphasis": "unexpected moments"},
                     "may_vary": ["which climax moment is used", "order of optional moments", "fade placement"]},
}
MUST_KEEP = ["required moments (pinned and mandatory clips)", "protected ranges and their protections", "delivery: length, rate and frame size",
             "the sealed brief's statements"]
FADE_FRAMES, SKETCH_CLIPS, SPAN_SECONDS, SKETCH_WIDTH, SKETCH_MAX_HEIGHT = 12, 64, 1.5, 320, 2048
MUSIC_GRID = {"cinematic": "downbeat", "dynamic": "accent", "narrative": "section", "experimental": None}   # the music point a direction's cuts land on
MAX_SHIFT, EXCERPT_SECONDS, EXCERPT_MAX = 0.25, 10, 60   # a cut moves at most a quarter second to meet the music
PEAK = 0.8   # a selection candidate's intensity (0..1) from which its clip counts as a peak
NEEDS = ["a fresh preview of this plan (edit_plan preview)", "an audit of the render after export"]   # a combined plan has neither yet
DECISIONS = {"adopt": "adopted", "abandon": "abandoned"}
CONTEXT = {"none": "The reviewer had no information about the excerpts.", "brief": "The reviewer read the brief only.",
           "names": "The reviewer knew the variant names."}
STRIP = ("cutbridge_doc", "supersedes", "experimental", *direction.SERVER_FIELDS)   # what a stored document keeps outside its fields

DIRECTION = strings(*DIRECTIONS)
NAMES = {"type": "array", "minItems": 1, "maxItems": 4, "items": DIRECTION}
DIRECTIONS_REQUEST = obj({"directions": NAMES, "count": {"type": "integer", "minimum": 1, "maximum": 4}})
FORK_REQUEST = obj({"plan": ID, "direction": DIRECTION}, ("plan", "direction"))
GENERATE_REQUEST = obj({"plan": ID, "directions": NAMES, "count": {"type": "integer", "minimum": 1, "maximum": 4}}, ("plan",))
TRIM_REQUEST = obj({"variant": ID, "shorten": {"type": "array", "maxItems": 64, "items": obj({"id": ID, "frames": {"type": "integer", "minimum": 1,
                    "maximum": 2**31 - 1}}, ("id", "frames"))}, "drop": IDS, "reason": TEXT}, ("variant", "reason"))
SKETCH_REQUEST = obj({"variant": ID, "file": OUT_FILE, "width": {"type": "integer", "minimum": 96, "maximum": 1280}}, ("variant", "file"))
REVIEW_REQUEST = obj({"sketches": {"type": "array", "minItems": 2, "maxItems": 2, "items": ID}, "folder": OUT_FOLDER,
                      "reviewer_context": strings("none", "brief", "names")}, ("sketches", "folder", "reviewer_context"))
REVEAL_REQUEST = obj({"review": ID, "choice": strings("a", "b", "neither"), "words": {**TEXT, "minLength": 1}}, ("review",))   # choice and words go together
COMPARE_REQUEST = obj({"variants": {"type": "array", "minItems": 2, "maxItems": 4, "items": ID},
                       "preference": obj({"variant": ID, "words": {**TEXT, "minLength": 1}}, ("variant", "words"))}, ("variants",))
ADOPT_REQUEST = obj({"variant": ID, "decision": strings("adopt", "abandon"), "words": {**TEXT, "minLength": 1}, "sequences": IDS, "reason": TEXT},
                    ("variant", "words"))
COMBINE_REQUEST = obj({"parts": {"type": "array", "minItems": 2, "maxItems": 4,
                                 "items": obj({"variant": ID, "sequences": {"type": "array", "minItems": 1, "maxItems": 64, "items": ID}},
                                              ("variant", "sequences"))},
                       "title": TEXT}, ("parts",))
EXCERPT_REQUEST = obj({"variant": ID, "file": OUT_FILE, "renderer": TEXT, "template": TEXT,
                       "seconds": {"type": "number", "exclusiveMinimum": 0, "maximum": EXCERPT_MAX}}, ("variant", "file", "renderer", "template"))
REFUSE_REQUEST = obj({"excerpt": ID, "words": {**TEXT, "minLength": 1}}, ("excerpt", "words"))
LIST_REQUEST = obj({"plan": ID})


# Structure of a version: its clips, their timing and fades. Ids of the plan are not content; a renamed plan has the same content.

def _moment(item):
    return item.get("candidate") or f"{item.get('source')}@{item.get('in')}"


def _riders(items):
    """{sound clip id: its picture clip}: a clip's own sound follows its picture, so it is never counted as a moment of its own."""
    pictures = {item["group"]: item for item in items if item.get("group") and item.get("track") == "picture"}
    return {item["id"]: pictures[item["group"]] for item in items if item.get("track") != "picture" and item.get("group") in pictures}


def _own(items):
    riders = _riders(items)
    return [item for item in items if item.get("id") not in riders]


def _follow(items):
    """Each clip's own sound takes the span and the fades its picture now has."""
    riders = _riders(items)
    for item in items:
        mate = riders.get(item.get("id"))
        if mate:
            for key in ("start", "frames", "fade_in", "fade_out"):
                item.pop(key, None)
                if key in mate:
                    item[key] = copy.deepcopy(mate[key])


def _content(items):
    items = _own(items)
    return [[_moment(item), item.get("source"), item.get("in"), item["start"], item["frames"], (item.get("fade_in") or {}).get("frames"),
             (item.get("fade_out") or {}).get("frames")] for item in sorted(items, key=lambda item: item["start"])]


def _fades(items, sequences, mode):
    """Fade the first and last clip of the sequences the direction names; replaces the fades the items had."""
    roles = {seq["id"]: seq.get("role") for seq in sequences}
    for item in items:
        item.pop("fade_in", None)
        item.pop("fade_out", None)
    groups = {}
    for item in sorted(_own(items), key=lambda item: item["start"]):
        groups.setdefault(item.get("sequence"), []).append(item)
    names = list(groups)
    chosen = {"none": [], "sequence_edges": names, "act_edges": names[:1] + names[-1:],
              "climax": [name for name in names if roles.get(name) == "climax"]}[mode]
    for name in chosen:
        group = groups[name]
        for item, key in ((group[0], "fade_in"), (group[-1], "fade_out")):
            frames = min(FADE_FRAMES, item["frames"] // 2)
            if frames:
                item[key] = {"frames": frames, "curve": "smooth"}
    _follow(items)


def _faded(items):
    return sum(("fade_in" in item) + ("fade_out" in item) for item in _own(items))


def _cuts_per_minute(found, fps):
    if len(found) < 2:
        return 0.0
    visible = max(start + frames for _, start, frames in found) - min(start for _, start, _ in found)
    return round((len(found) - 1) * 60 * float(fps) / visible, 3)


def measure(parent, child, fps):
    """Structural distance of a child's clips from the parent's: shared moments, order of the shared ones, cut timing, cut rate, fades.
    different is true when the content differs at all (a name or a colour alone never does)."""
    before = [(_moment(item), item["start"], item["frames"]) for item in _own(parent)]
    after = [(_moment(item), item["start"], item["frames"]) for item in _own(child)]
    first = {}
    for key, start, _ in before:
        first.setdefault(key, start)
    shared = list(dict.fromkeys(key for key, _, _ in after if key in first))
    pairs = [(a, b) for index, a in enumerate(shared) for b in shared[index + 1:]]
    starts = {start for _, start, _ in before}
    return {"moments": {"parent": len(before), "child": len(after), "shared": len(shared), "new": len(after) - len(shared)},
            "order": {"pairs": len(pairs), "discordant": sum(1 for a, b in pairs if first[a] > first[b])},
            "cut_frames_shared": sum(1 for _, start, _ in after if start in starts),
            "cuts_per_minute": {"parent": _cuts_per_minute(before, fps), "child": _cuts_per_minute(after, fps)},
            "fades": {"parent": _faded(parent), "child": _faded(child)},
            "different": _content(parent) != _content(child)}


def _even(value):
    return 2 * max(1, round(value / 2))


def _dec(value):
    return f"{float(value):.6f}"


# Reading the workspace

def _docs(call, doc_type):
    """(id, document, seq) of the intact documents of one type that nothing supersedes, oldest first."""
    found, ws = [], call.ws
    for doc_id, info in ws.index().items():
        if info.get("type") != doc_type or "superseded_by" in info:
            continue
        document, modified = ws.read(doc_id, info)
        if document is not None and not modified:
            found.append((doc_id, document, info["seq"]))
    return sorted(found, key=lambda row: row[2])


def _siblings(call, parent):
    return [(doc_id, document) for doc_id, document, _ in _docs(call, "variant") if document["parent"] == parent]


def _known(call, parent, plan):
    """Digests of the versions of this plan that exist already: the parent's own and each variant's."""
    return {direction.digest(_content(plan["items"]))} | {document["digest"] for _, document in _siblings(call, parent)}


def _same_file(document):
    """A sketch's file must still hold the bytes it was made with."""
    file = document["file"]
    try:
        current = media.file_sha256(file["path"])
    except OSError:
        current = None
    if current != file["sha256"]:
        raise ToolError(f"{file['path']} changed or is gone since the sketch was made: sketch the variant again. Nothing was written.")


def _budget(call):
    return briefs.budget(call.ws)["budgets"]


def _picture(plan):
    if "picture" not in {track["key"] for track in plan["tracks"]}:
        raise ToolError("the plan has no track named picture: variants place their clips there. Nothing was stored.")


def _align(items, fps, doc, music_start, kind):
    """Moves each cut between two touching picture clips onto the nearest point of the music's kind, when it is within MAX_SHIFT.
    Clip starts and lengths change; source in points do not. Returns the number of cuts moved."""
    moved = 0
    ordered = sorted(items, key=lambda item: item["start"])
    for left, right in zip(ordered, ordered[1:]):
        if left["start"] + left["frames"] != right["start"] or left.get("ramp") or right.get("ramp"):
            continue
        cut = right["start"]
        found = music.nearest(doc, float(Fraction(cut) / fps - music_start), kinds=(kind,))[kind]
        if found is None:
            continue
        shift = round((music_start + clocks.exact(found["time"])) * fps) - cut
        if shift == 0 or abs(float(Fraction(shift) / fps)) > MAX_SHIFT or left["frames"] + shift < 1 or right["frames"] - shift < 1:
            continue
        left["frames"] += shift
        right.update(start=right["start"] + shift, frames=right["frames"] - shift)
        moved += 1
    return moved


def _seconds(path):
    """Duration of a media file as ffprobe reads it, or None when it does not decode."""
    try:
        text = media._run([media._tool("ffprobe"), "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                          timeout=60).stdout.decode("utf-8", "replace").strip()
        return round(float(text), 3)
    except (ToolError, ValueError):
        return None


# Directions

def _directions(call, request):
    names = request.get("directions") or list(DIRECTIONS)
    count = request.get("count", len(names))
    budget = _budget(call)["directions"]
    asked = names[:count]
    room = len(asked) if budget["remaining"] is None else min(len(asked), budget["remaining"])
    not_made = [{"direction": name, "why": f"not requested: count is {count}"} for name in names[count:]]
    not_made += [{"direction": name, "why": f"direction budget: {budget['used']} used of {budget['limit']}; nothing spent"} for name in asked[room:]]
    return {"available": asked[:room], "not_made": not_made, "budget": budget, "must_keep": MUST_KEEP,
            "directions": {name: {"intended": DIRECTIONS[name]["differs"], "may_vary": DIRECTIONS[name]["may_vary"]} for name in names},
            "intended_means": "what the direction asks of the search; generate reports what it actually changed, and may refuse it",
            "next": "fork {plan, direction} makes one available direction; generate makes structural alternatives from a plan's story."}


# Versions

def _fork(call, request):
    plan_id, name = request["plan"], request["direction"]
    plan = call.document(plan_id, "edit_plan")[0]
    fps = clocks.rate(plan["timeline"]["rate"])
    items = copy.deepcopy(plan["items"])
    _fades(items, plan.get("sequences", []), DIRECTIONS[name]["fades"])
    digest = direction.digest(_content(items))
    if digest in _known(call, plan_id, plan):
        raise ToolError(f"The {name} direction gives a version identical to one already made from {plan_id} (digest {digest[:12]}). "
                        "Nothing was stored or spent.")
    body = edit_plan._body(plan)
    body.update(title=f"{plan['title']} · {name}", items=items, inputs={**(body.get("inputs") or {}), "parent": plan_id},
                history=[*body.get("history", []), {"what": f"fork {name}: fades set by the direction", "from": plan_id}])
    report_ = edit_plan.validate_plan(body, call.ws)
    if not report_["ok"]:
        raise ToolError(f"The {name} version is invalid: {report_['problems'][0]['message']}. Nothing was stored or spent.")
    spent = briefs.spend(call, "direction", f"fork:{digest[:24]}")
    written = edit_plan.new_plan(call, body)
    distance = measure(plan["items"], items, fps)
    variant = call.put("variant", {"kind": "fork", "direction": name, "parent": plan_id, "plan": written["id"], "digest": digest,
                                   "status": "unreviewed", "distance": distance, "may_vary": DIRECTIONS[name]["may_vary"], "must_keep": MUST_KEEP})
    return {"variant": variant["id"], "plan": written["id"], "parent": plan_id, "direction": name, "parent_unchanged": True,
            "distance": distance, "spent": spent, "next": "generate and sketch compare structure; a fork changes effects only."}


def _stretched(item, factor):
    """Preferred and minimum seconds scaled by the direction; the maximum never drops below the parent's, so the sequences can still fill the length."""
    return {**item, "min": item.get("min", 0) * factor, "preferred": item["preferred"] * factor,
            "max": item.get("max", item["preferred"] * 1.5) * max(1.0, factor)}


def _clips(draft):
    items = [{"id": f"s{number:03d}", "kind": "clip", "track": "picture", "source": entry["source"], "in": entry["in"], "start": entry["start"],
              "frames": entry["frames"], "candidate": entry["candidate"], "sequence": entry["sequence"], "why": entry["why"]}
             for number, entry in enumerate(draft["order"], 1)]
    sequences = [{key: value for key, value in seq.items() if key in ("id", "start", "end", "role", "purpose") and value is not None}
                 for seq in draft["sequences"]]
    return items, sequences


def _structural(distance):
    """Moments, order or cut timing differ from the parent: effects alone are a fork, not a structural alternative."""
    moments, timing = distance["moments"], distance["cuts_per_minute"]
    return bool(moments["new"] or moments["child"] != moments["parent"] or distance["order"]["discordant"]
                or distance["cut_frames_shared"] != moments["child"] or timing["parent"] != timing["child"])


def _asked_before(call, plan_id, name, request):
    """A generated version of this plan came from the same direction, brief, selection and constraints (what its stored story keeps of the
    request). The parent's story is the same for every sibling, so these are the parts that can differ. No seed exists to compare."""
    for _, variant in _siblings(call, plan_id):
        if variant.get("kind") == "generated" and variant.get("direction") == name and variant.get("story"):
            old = call.document(variant["story"], "story")[0]
            if (old.get("brief"), old.get("selection"), old.get("constraints", [])) == (request.get("brief"), request.get("selection"), request["constraints"]):
                return True
    return False


def _alternative(call, plan_id, plan, story_id, source, name, fps, known):
    profile = DIRECTIONS[name]
    request = {"seconds": float(clocks.frame_time(source["timeline"]["length"], source["timeline"]["rate"])), "rate": source["timeline"]["rate"], "fill": True,
               "structure": [_stretched(item, profile["stretch"]) for item in source["structure"]],
               "constraints": [dict(item) for item in source.get("constraints", [])], "points": source.get("curve", [])}
    for key in ("brief", "selection", "non_linear"):
        if source.get(key):
            request[key] = source[key]
    if profile["exclude_climax"]:
        climax = {seq["id"] for seq in plan.get("sequences", []) if seq.get("role") == "climax"}
        first = next((item for item in plan["items"] if item.get("sequence") in climax and item.get("candidate")), None)
        if first is None:
            raise ToolError("the plan has no climax moment to exclude for this direction")
        request["constraints"].append({"kind": "exclude", "a": first["candidate"], "why": "experimental: a different climax moment"})
    if _asked_before(call, plan_id, name, request):   # checked before the search, the expensive step; the digest check below stays
        raise ToolError(f"the {name} request is identical to one already made from {plan_id}: nothing was spent")
    draft = story._draft(call, request)
    if draft["status"] not in ("solved", "partial"):
        raise ToolError(f"the story search is {draft['status']}: {draft['reason']}")
    if draft["brief"] and not draft["sealed"]:
        raise ToolError("the brief is not sealed: seal it first (cutbridge_brief seal). Nothing was spent.")
    items, sequences = _clips(draft)
    sources = {found["key"] for found in plan["sources"]}
    missing = sorted({item["source"] for item in items} - sources)
    if missing:
        raise ToolError(f"source {missing[0]} is not in the plan's sources (index it and make the plan again)")
    inputs, aligned = plan.get("inputs") or {}, 0
    if MUSIC_GRID[name] and inputs.get("music_map"):
        if inputs.get("music_start") is None:
            raise ToolError("the plan names a music map but no music_start: place the music on the timeline first. Nothing was spent.")
        aligned = _align(items, fps, call.document(inputs["music_map"], "music_map")[0], clocks.exact(inputs["music_start"]), MUSIC_GRID[name])
        if not aligned:
            raise ToolError(f"the {name} direction moves no cut onto the music's {MUSIC_GRID[name]} within {MAX_SHIFT} s. Nothing was spent.")
    _fades(items, sequences, profile["fades"])
    digest = direction.digest(_content(items))
    if digest in known:
        raise ToolError(f"the {name} direction gives a version identical to the parent or to one already made ({digest[:12]}): nothing was spent")
    distance = measure(plan["items"], items, fps)
    heard = {item["track"] for item in plan["items"] if item["id"] in _riders(plan["items"])}
    if heard:                                      # the parent plays its clips' own sound: so does the version
        items = edit_plan.ride(items, {found["key"]: found for found in plan["sources"]}, sorted(heard)[0])
    if not _structural(distance):
        raise ToolError(f"the {name} direction changes effects only, not moments, order or cut timing: use fork for effects. Nothing was spent.")
    body = edit_plan._body(plan)
    unresolved =[f"unresolved in the story: {item}"[:4000] for item in draft["unresolved"][:20]]
    body.update(title=f"{plan['title']} · {name}", items=items, sequences=sequences, exceptions=[*body.get("exceptions", []), *unresolved],
                inputs={**(body.get("inputs") or {}), "parent": plan_id},
                history=[*body.get("history", []), {"what": f"variant {name}: {len(items)} clips from a story search with the direction's windows and fades",
                                                    "from": plan_id}])
    report_ = edit_plan.validate_plan(body, call.ws)
    if not report_["ok"]:
        raise ToolError(f"the {name} plan is invalid: {report_['problems'][0]['message']}. Nothing was stored or spent.")
    spent = briefs.spend(call, "alternative", f"gen:{digest[:24]}")
    stored = story._store_action(call, request)
    body["inputs"]["story"] = stored["id"]
    written = edit_plan.new_plan(call, body)
    variant = call.put("variant", {"kind": "generated", "direction": name, "parent": plan_id, "plan": written["id"], "story": stored["id"],
                                   "digest": digest, "status": "unreviewed", "distance": distance, "may_vary": profile["may_vary"], "must_keep": MUST_KEEP})
    known.add(digest)
    undeclared = _budget(call)["alternatives"]["limit"] is None   # no cap in the brief: the slot is counted but never refused
    return {"direction": name, "variant": variant["id"], "plan": written["id"], "story": stored["id"], "distance": distance,
            "spent": spent, "unresolved": len(draft["unresolved"]), "cuts_on_music": aligned, "grid": MUSIC_GRID[name],
            **({"budget": "the brief declares no alternatives limit: generated alternatives are counted but not capped"} if undeclared else {})}


def _generate(call, request):
    plan_id = request["plan"]
    plan = call.document(plan_id, "edit_plan")[0]
    story_id = (plan.get("inputs") or {}).get("story")
    if not story_id:
        raise ToolError(f"Plan {plan_id} names no story (inputs.story): generate re-runs the story search. Use fork for it. Nothing was stored.")
    source = call.document(story_id, "story")[0]
    _picture(plan)
    fps = clocks.rate(plan["timeline"]["rate"])
    known = _known(call, plan_id, plan)
    names = request.get("directions") or list(DIRECTIONS)
    count = request.get("count", len(names))
    left = _budget(call)["alternatives"]
    room = count if left["remaining"] is None else min(count, left["remaining"])   # a declared limit caps what is made, not what is asked
    made, refused, not_made = [], [], []
    for name in names:
        if len(made) >= room:
            why = (f"not tried: {count} asked and made" if len(made) == count else
                   f"alternatives budget: {left['used'] + len(made)} used of {left['limit']}; not tried, nothing spent")
            not_made.append({"direction": name, "why": why})
            continue
        try:
            made.append(_alternative(call, plan_id, plan, story_id, source, name, fps, known))
        except ToolError as error:
            refused.append({"direction": name, "why": str(error)})
    music = "cuts moved onto the plan's music map where the direction asks" if (plan.get("inputs") or {}).get("music_map") else \
        "not varied: the plan names no music map"
    return {"parent": plan_id, "made": made, "refused": refused, "not_made": not_made, "asked": count,
            "variety": "full" if len(made) == count and not not_made else "limited",
            "disclosure": f"{len(made)} of {count} asked versions were made from {len(names)} directions; the rest are listed in not_made or refused. "
                          f"Music alignment: {music}. Sparse sources limit variety: the rest are not invented.",
            "next": "compare the made versions, sketch two of them and review the sketches."}


def _trim(call, request):
    """A changed copy of one branch: items shortened or dropped by id, later items moved up to close the gap. The branch and its siblings
    are not touched; the copy names the branch it replaces. Timeline rows that point at frames are refused, not moved."""
    doc = call.document(request["variant"], "variant")[0]
    plan = call.document(doc["plan"], "edit_plan")[0]
    root = doc["parent"]
    for key in ("ducks", "envelopes", "markers", "gaps", "changes"):
        if plan.get(key):
            raise ToolError(f"the branch holds {key}: trim moves clips only and would leave these on the wrong frames. Nothing was stored.")
    if (plan.get("subtitles") or {}).get("cues"):
        raise ToolError("the branch holds subtitle cues: trim moves clips only and would leave them on the wrong frames. Nothing was stored.")
    fps = clocks.rate(plan["timeline"]["rate"])
    items, riders = {item["id"]: item for item in plan["items"]}, _riders(plan["items"])
    shorten = {row["id"]: row["frames"] for row in request.get("shorten", [])}
    drop = list(request.get("drop", []))
    named = [*shorten, *drop]
    ridden = next((name for name in named if name in riders), None)
    if ridden:
        raise ToolError(f"{ridden} is the sound of {riders[ridden]['id']}: name the picture clip, its sound follows. Nothing was stored.")
    if len(set(named)) != len(named):
        raise ToolError("an item is named twice (shorten and drop): name each item once. Nothing was stored.")
    if not named:
        raise ToolError("trim names no item to shorten or drop: nothing would change. Nothing was spent.")
    missing = [name for name in named if name not in items]
    if missing:
        raise ToolError(f"the branch has no item {missing[0]}. Nothing was stored.")
    removed = []
    for name, frames in shorten.items():
        item = items[name]
        if item.get("ramp"):
            raise ToolError(f"{name} has a speed ramp: a ramp is not shortened here (drop it, or change it in VEGAS). Nothing was stored.")
        if frames >= item["frames"]:
            raise ToolError(f"{name} has {item['frames']} frames: {frames} is not shorter. Nothing was stored.")
        removed.append((item["start"] + frames, item["start"] + item["frames"]))
    removed += [(items[name]["start"], items[name]["start"] + items[name]["frames"]) for name in drop]
    spanning = [item["id"] for item in plan["items"] if item["id"] not in riders and item["id"] not in named
                and any(item["start"] < high and low < item["start"] + item["frames"] for low, high in removed)]
    if spanning:   # such a clip would keep its length across the closed gap and run past the picture
        raise ToolError(f"{', '.join(spanning[:8])} run across the removed frames and are not named: shorten or drop them too. Nothing was stored.")

    def later(frame):
        """The frame a branch frame has in the copy: every removed span before it moves what follows up."""
        return frame - sum(min(max(frame - low, 0), high - low) for low, high in removed)
    kept = []
    for item in sorted(plan["items"], key=lambda item: item["start"]):
        ident = riders[item["id"]]["id"] if item["id"] in riders else item["id"]
        if ident in drop:
            continue
        row = copy.deepcopy(item)
        row["frames"] = shorten.get(ident, item["frames"])
        row["start"] = later(item["start"])
        if (row.get("anchor") or {}).get("target") is not None:   # a target is a timeline second: it moves with its clip
            row["anchor"]["target"] = clocks.text(Fraction(later(clocks.exact(row["anchor"]["target"]) * fps)) / fps)
        kept.append(row)
    live = {row["sequence"] for row in kept if row.get("sequence")}
    sequences = [{**seq, "start": later(seq["start"]), "end": later(seq["end"])} for seq in plan.get("sequences", []) if seq["id"] in live]
    gone = [seq["id"] for seq in plan.get("sequences", []) if seq["id"] not in live]
    body = edit_plan._body(plan)
    body.update(title=f"{plan['title']} · trimmed", items=kept, timeline={**plan["timeline"], "length": later(plan["timeline"]["length"])},
                inputs={**(body.get("inputs") or {}), "parent": doc["plan"]},
                history=[*body.get("history", []), {"what": f"trim: {len(shorten)} shortened, {len(drop)} dropped", "from": doc["plan"]}])
    if "sequences" in plan:
        body["sequences"] = sequences
    digest = direction.digest(_content(kept))
    if digest in _known(call, root, call.document(root, "edit_plan")[0]):
        raise ToolError(f"The trimmed branch would be identical to a version already made ({digest[:12]}). Nothing was stored or spent.")
    report_ = edit_plan.validate_plan(body, call.ws)
    if not report_["ok"]:
        raise ToolError(f"The trimmed branch is invalid: {report_['problems'][0]['message']}. Nothing was stored or spent.")
    spent = briefs.spend(call, "iteration", f"trim:{digest[:24]}")
    written = edit_plan.new_plan(call, body)
    distance = measure(plan["items"], kept, fps)
    variant = call.put("variant", {"kind": "trimmed", "parent": root, "plan": written["id"], "replaces": request["variant"], "digest": digest,
                                   "status": "unreviewed", "distance": distance, "reason": request["reason"], "may_vary": [], "must_keep": MUST_KEEP,
                                   "shortened": [{"id": name, "frames": frames} for name, frames in shorten.items()],
                                   "dropped": [{"id": name} for name in drop] + [{"sequence": name} for name in gone]})
    return {"variant": variant["id"], "plan": written["id"], "replaces": request["variant"], "parent": root, "parent_unchanged": True,
            "shortened": len(shorten), "dropped": len(drop), "sequences_removed": gone, "distance": distance, "spent": spent,
            "next": "sketch or compare the trimmed version. The replaced branch and its siblings are unchanged."}


def _sketch(call, request):
    doc = call.document(request["variant"], "variant")[0]
    plan = call.document(doc["plan"], "edit_plan")[0]
    fps = clocks.rate(plan["timeline"]["rate"])
    video = {track["key"] for track in plan["tracks"] if track["type"] == "video"}
    sources = {found["key"]: found for found in plan["sources"]}
    limit = max(1, round(SPAN_SECONDS * float(fps)))
    omitted, clips, approximation = [], [], []
    for item in sorted(_own(plan["items"]), key=lambda item: item["start"]):
        if item.get("kind") != "clip" or item.get("track") not in video:
            omitted.append(f"{item['id']}: {item.get('kind')} on {item.get('track')} is not drawn (a sketch shows picture clips)")
            continue
        found = sources.get(item["source"], {})
        if not found.get("has_video") or not found.get("width"):
            omitted.append(f"{item['id']}: source {item['source']} has no picture: left out, so the sketch is shorter here")
            continue
        reason = edit_plan._disk(found)
        if reason:
            raise ToolError(f"{found['path']}: {reason}. The sketch was not made.")
        dropped = [name for name in ("effects", "fade_in", "fade_out", "crop") if item.get(name)]
        if dropped:
            omitted.append(f"{item['id']}: not drawn: {', '.join(dropped)}")
        clips.append((item, found))
    for key in ("ducks", "envelopes", "markers", "gaps"):
        if plan.get(key):
            omitted.append(f"{len(plan[key])} {key} not drawn: a sketch has picture only")
    if (plan.get("subtitles") or {}).get("cues"):
        omitted.append(f"{len(plan['subtitles']['cues'])} subtitle cues not drawn: a sketch has picture only")
    if not clips:
        raise ToolError("No picture clip can be drawn from this plan: a sketch needs picture clips whose sources are on disk. Nothing was spent.")
    if len(clips) > SKETCH_CLIPS:
        raise ToolError(f"The plan has {len(clips)} picture clips; a sketch takes at most {SKETCH_CLIPS}. Nothing was spent.")
    width = _even(request.get("width", SKETCH_WIDTH))
    height = _even(width * clips[0][1]["height"] / clips[0][1]["width"])
    if height > SKETCH_MAX_HEIGHT:
        raise ToolError(f"The sketch would be {height} pixels high; choose a smaller width. Nothing was spent.")
    inputs, filters, spans, total = [], [], [], 0
    for number, (item, found) in enumerate(clips):
        frames = min(item["frames"], limit)
        if item.get("ramp"):
            shown = frames / float(fps)
            read = clocks.consumed([(point["frame"] / float(fps), float(point["speed"]), point.get("curve", "linear")) for point in item["ramp"]], shown)
            if read <= 0:
                raise ToolError(f"{item['id']}: a speed ramp that reads no source (a hold or a reverse) cannot be sketched. Nothing was spent.")
            speed, seconds = read / shown, read   # the source the ramp consumes, played in the frames shown: its average speed
            approximation.append(f"{item['id']}: a speed ramp is drawn at its average speed ({speed:.3f}x); its curve is not drawn")
        else:
            speed = Fraction(str(item.get("speed", 1)))
            if speed <= 0:
                raise ToolError(f"{item['id']}: a sketch plays forward only (speed {speed}). Nothing was spent.")
            seconds = Fraction(frames) / fps * speed
        inputs += ["-ss", _dec(clocks.exact(item["in"])), "-t", _dec(seconds), "-i", found["path"]]
        filters.append(f"[{number}:v]setpts=(PTS-STARTPTS)/{_dec(speed)},scale={width}:{height}:force_original_aspect_ratio=decrease,"
                       f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:black,setsar=1,fps={fps.numerator}/{fps.denominator},format=yuv420p[v{number}]")
        spans.append({"item": item["id"], "source": item["source"], "in": clocks.text(clocks.exact(item["in"])), "speed": float(speed),
                      "frames": frames, "start": total})
        total += frames
    filters.append("".join(f"[v{number}]" for number in range(len(clips))) + f"concat=n={len(clips)}:v=1:a=0[out]")
    out = Path(request["file"])
    if out.exists():
        raise ToolError(f"{out} exists; nothing was overwritten. Choose another file name.")
    spent = briefs.spend(call, "sketch", f"sketch:{request['variant']}")
    command = [media._tool("ffmpeg"), "-hide_banner", "-nostdin", "-loglevel", "error", "-n", *inputs, "-filter_complex", ";".join(filters),
               "-map", "[out]", "-c:v", "libx264", "-preset", "veryfast", "-crf", "30", "-pix_fmt", "yuv420p", "-an", "-map_metadata", "-1",
               "-map_chapters", "-1", "-movflags", "+faststart", str(out)]   # the sources' titles and tags must not reach a blind review
    try:
        media._run(command, timeout=600)
        probe = media._run([media._tool("ffprobe"), "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(out)],
                           timeout=60).stdout.decode("utf-8", "replace").strip()
    except BaseException:
        out.unlink(missing_ok=True)   # a failed encode leaves no partial file; the spent slot stays spent
        raise
    try:
        measured = round(float(probe), 3)
    except ValueError:
        measured = None
        approximation.append("ffprobe reported no duration: the sketch's length is unmeasured")
    if measured is not None and abs(measured - float(Fraction(total) / fps)) > 1.5 / float(fps):
        approximation.append(f"measured {measured:.3f} s against {float(Fraction(total) / fps):.3f} s planned: a source ended early or a span was short")
    approximation[:0] = ["a rhythm sketch, not a render: picture clips only, no audio, no effects, low resolution",
                         f"each clip shows at most {limit} frames from its in point"]
    stat = out.stat()
    kept = omitted if len(omitted) <= 64 else [*omitted[:63], f"{len(omitted) - 63} more not drawn"]
    written = call.put("variant_sketch", {"variant": request["variant"], "plan": doc["plan"], "width": width, "height": height,
                                          "rate": f"{fps.numerator}/{fps.denominator}", "frames": total,
                                          **({"measured_seconds": measured} if measured is not None else {}),
                                          "file": {"path": str(out), "bytes": stat.st_size, "modified_ns": str(stat.st_mtime_ns),
                                                   "sha256": media.file_sha256(out)},
                                          "render": False, "omitted": kept, "approximation": approximation[:16], "spans": spans})
    return {"sketch": written["id"], "variant": request["variant"], "file": str(out), "bytes": stat.st_size, "frames": total,
            "seconds": measured, "width": width, "height": height, "render": False, "omitted": len(omitted),
            "approximation": approximation[:16], "spent": spent,
            "next": "A sketch is not a render and started no VEGAS job. review compares two sketches blind."}


# Review and reveal

def _page(context, review_id):
    """The review page: two excerpts from this folder, and a note with the exact request that records the answer."""
    blind = context == "none"
    title = "Blind excerpt review" if blind else "Excerpt review"

    def excerpt(letter):
        return (f'<section aria-labelledby="excerpt-{letter.lower()}"><h2 id="excerpt-{letter.lower()}">Excerpt {letter}</h2>'
                f'<video controls preload="metadata" src="{letter.lower()}.mp4" aria-label="Excerpt {letter}"></video></section>')
    request = {"action": "reveal", "workspace": "<the edit's workspace folder>",
               "request": {"review": review_id, "choice": "a", "words": "<the reviewer's words>"}}
    answer = (f'<section aria-labelledby="answer"><h2 id="answer">Your answer</h2>'
              '<p>Play both excerpts. Then choose "a", "b" or "neither" and write your words in the box. This page cannot store the answer: '
              'send the request below to the cutbridge_variants tool with the choice and words filled in.</p>'
              '<label for="note">Your words</label><textarea id="note" rows="4" cols="60" style="max-width:100%"></textarea>'
              f'<pre><code>{html.escape(json.dumps(request, ensure_ascii=False, indent=1))}</code></pre></section>')
    return ("<!doctype html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n<meta name=\"robots\" content=\"noindex\">\n"
            f'<meta http-equiv="Content-Security-Policy" content="{report.POLICY}">\n'
            f'<meta name="viewport" content="width=device-width, initial-scale=1">\n<title>{title}</title>\n<style>{report.STYLE}</style>\n</head>\n'
            f"{report.SKIP_BODY}{report.MAIN_OPEN}\n<h1>{title}</h1>\n<p>{CONTEXT[context]}</p>\n{excerpt('A')}\n{excerpt('B')}\n{answer}\n"
            "</main>\n</body>\n</html>\n")


def _review(call, request):
    ids = request["sketches"]
    if len(set(ids)) != 2:
        raise ToolError("review compares two different sketches. Nothing was written.")
    docs = {item: call.document(item, "variant_sketch")[0] for item in ids}
    for document in docs.values():
        _same_file(document)
    pair = sorted(ids)
    previous = sum(1 for _, found, _ in _docs(call, "variant_review") if sorted(found["sketches"]) == pair)
    order = ids if previous % 2 == 0 else ids[::-1]   # each pair alternates which sketch is A, so the order is balanced over reviews
    folder, context = Path(request["folder"]), request["reviewer_context"]
    targets = [folder / "index.html", folder / "a.mp4", folder / "b.mp4"]
    if any(path.exists() for path in targets):
        raise ToolError(f"{folder} already holds a review page or excerpts; nothing was overwritten. Choose an empty folder.")
    copied, page = [], folder / "index.html"
    try:
        for letter, item in zip("ab", order):
            target = folder / f"{letter}.mp4"
            shutil.copyfile(docs[item]["file"]["path"], target)
            copied.append(target)
            if media.file_sha256(target) != docs[item]["file"]["sha256"]:
                raise ToolError("an excerpt copy does not match its sketch. Nothing was kept.")
        playback = {}
        for letter in "ab":
            seconds = _seconds(folder / f"{letter}.mp4")
            playback[letter] = {"bytes_match": True, "decodes": seconds is not None, "seconds": seconds}
        playback["viewing"] = "not verified: the page cannot report playback back"
        written = call.put("variant_review", {"sketches": pair, "order": list(order), "blind": context == "none", "context": context,
                                              "folder": str(folder), "page": str(page), "playback": playback})
    except BaseException:
        for path in copied:
            path.unlink(missing_ok=True)
        raise
    try:   # the page names the review's id, so it is written once the review is recorded
        page.write_text(_page(context, written["id"]), "utf-8", newline="\n")
    except OSError as error:
        raise ToolError(f"review {written['id']} was recorded, but its page could not be written ({error}). Choose another folder and review again.") from error
    return {"review": written["id"], "page": str(page), "blind": context == "none", "context": context,
            "next": f"Give the reviewer the page. Then reveal {written['id']} with the answer, which shows which variant was A."}


def _reveal(call, request):
    doc_id = request["review"]
    index = call.ws.index()
    while "superseded_by" in index.get(doc_id, {}):   # the newest revision of this review holds the reveal
        doc_id = index[doc_id]["superseded_by"]
    doc, _ = call.document(doc_id, "variant_review")
    answered = "choice" in request
    if answered != ("words" in request):
        raise ToolError("choice and words go together: give the reviewer's choice and their words. Nothing was stored.")
    if "revealed" in doc and (not answered or "answer" in doc):   # a reveal sent without the answer leaves the answer open
        if answered:
            raise ToolError("this review was already revealed and answered: the answer is recorded and cannot change. Nothing was stored.")
        return {"review": doc_id, "revealed": doc["revealed"], "blind": doc["blind"], "answer": doc.get("answer")}
    fields = {key: value for key, value in doc.items() if key not in STRIP}
    if "revealed" not in doc:
        variants = {item: call.document(item, "variant_sketch")[0]["variant"] for item in doc["order"]}
        fields["revealed"] = {"a": variants[doc["order"][0]], "b": variants[doc["order"][1]]}
    if answered:   # the answer names the variant it chose, so the comparison can read it without the page
        choice = request["choice"]
        fields["answer"] = {"choice": choice, "words": request["words"],
                            **({"variant": fields["revealed"][choice]} if choice != "neither" else {})}
    written = call.put("variant_review", fields, doc_id)
    return {"review": request["review"], "revision": written["id"], "revealed": fields["revealed"], "blind": doc["blind"],
            "answer": fields.get("answer"), "next": "compare the two variants, then adopt the one the user chose, in the user's words."}


def _excerpt(call, request):
    """The exact vegas_render request for the first seconds of a variant. It is described and stored; nothing is submitted."""
    doc = call.document(request["variant"], "variant")[0]
    plan = call.document(doc["plan"], "edit_plan")[0]
    total = float(Fraction(plan["timeline"]["length"]) / clocks.rate(plan["timeline"]["rate"]))
    seconds = round(min(request.get("seconds", EXCERPT_SECONDS), total), 3)
    out = Path(request["file"])
    if out.exists():
        raise ToolError(f"{out} exists; nothing was overwritten. Choose another file name.")
    arguments = {"path": str(out), "renderer": request["renderer"], "template": request["template"], "start": 0, "duration": seconds, "overwrite": False}
    written = call.put("variant_excerpt", {"variant": request["variant"], "plan": doc["plan"], "start": 0, "duration": seconds,
                                           "request": {"action": "vegas_render", "arguments": arguments}, "submitted": False, "decision": "pending"})
    return {"excerpt": written["id"], "variant": request["variant"], "request": {"action": "vegas_render", "arguments": arguments},
            "submitted": False, "duration": seconds,
            "needs": ["the variant's plan must be the project open in VEGAS (compile, preview and apply it) before this render shows it",
                      "the user approves the render; only then send this request as vegas_render"],
            "next": "Nothing was started. refuse {excerpt, words} records a refusal; a refused excerpt stays refused."}


def _refuse(call, request):
    """Records the user's refusal of an excerpt, in the user's words. Starts nothing and changes no plan."""
    doc_id, index = request["excerpt"], call.ws.index()
    while "superseded_by" in index.get(doc_id, {}):
        doc_id = index[doc_id]["superseded_by"]
    doc, _ = call.document(doc_id, "variant_excerpt")
    fields = {key: value for key, value in doc.items() if key not in STRIP}
    fields.update(decision="refused", words=request["words"])
    written = call.put("variant_excerpt", fields, doc_id)
    return {"excerpt": request["excerpt"], "revision": written["id"], "decision": "refused", "submitted": False,
            "next": "No render was started. A new excerpt needs a new request."}


# Comparison and adoption

def _sketch_faults(call, variant_id, fps):
    """Why a variant's sketches are not what their plan says: a changed file, or a length that misses the planned frames."""
    faults = []
    for _, sketch, _ in _docs(call, "variant_sketch"):
        if sketch["variant"] != variant_id:
            continue
        try:
            _same_file(sketch)
        except ToolError as error:
            faults.append(str(error))
            continue
        planned, measured = sketch["frames"] / float(fps), sketch.get("measured_seconds")
        if measured is None or abs(measured - planned) > 1.5 / float(fps):
            faults.append(f"sketch {sketch['file']['path']} lasts {measured} s; its plan says {planned:.3f} s")
    return faults


def _pace(clips, fps):
    """Cuts per 10 s of the picture span and the holds (one clip, from cut to cut), measured from the plan's clip frames."""
    if not clips:
        return {"clips": 0, "seconds": None, "cuts_per_10s": None, "longest_hold_seconds": None, "mean_hold_seconds": None}
    seconds = float(Fraction(max(c["start"] + c["frames"] for c in clips) - min(c["start"] for c in clips)) / fps)
    holds = [c["frames"] / float(fps) for c in clips]
    return {"clips": len(clips), "seconds": round(seconds, 3), "cuts_per_10s": round((len(clips) - 1) * 10 / seconds, 3) if seconds else None,
            "longest_hold_seconds": round(max(holds), 3), "mean_hold_seconds": round(sum(holds) / len(holds), 3)}


def _peaks(call, plan, clips, fps):
    """Peaks on the picture, measured from the music map's accents when the plan places its music, else from the selection's intensity.
    A missing or unreadable source is named, never counted as zero."""
    inputs = plan.get("inputs") or {}
    try:
        if inputs.get("music_map") and inputs.get("music_start") is not None:
            doc = call.document(inputs["music_map"], "music_map")[0]
            start = clocks.exact(inputs["music_start"])
            accents = [round((start + clocks.exact(accent["time"])) * fps) for accent in doc.get("accents", [])]
            on = [frame for frame in accents if any(c["start"] <= frame < c["start"] + c["frames"] for c in clips)]
            cuts = {c["start"] for c in clips}
            span = (max(c["start"] + c["frames"] for c in clips) - min(c["start"] for c in clips)) / float(fps) if clips else 0
            return {"source": "music_map", "accents": len(accents), "on_picture": len(on), "on_cut": sum(1 for frame in on if frame in cuts),
                    "on_picture_per_10s": round(len(on) * 10 / span, 3) if span else None}
        if inputs.get("selection"):
            candidates = call.document(inputs["selection"], "selection")[0].get("candidates", [])
            values = {c["id"]: (c.get("dimensions", {}).get("intensity") or {}).get("value") for c in candidates}
            seen = [c["candidate"] for c in clips if c.get("candidate")]
            known = [values[name] for name in seen if values.get(name) is not None]
            return {"source": "selection", "threshold": PEAK, "clips": len(seen), "high": sum(value >= PEAK for value in known),
                    "unknown": len(seen) - len(known), "measure": "the candidate's intensity (0..1) as highlights measured it"}
    except ToolError as error:
        return {"source": None, "reason": f"not measured: {error}"}
    return {"source": None, "reason": "the plan names no music map (with music_start) and no selection: no peak is measured"}


def _profile(call, row):
    doc = row
    plan = call.document(doc["plan"], "edit_plan")[0]
    fps = clocks.rate(plan["timeline"]["rate"])
    items = _own(plan["items"])
    clips = [item for item in items if item.get("kind") == "clip"]
    found = edit_plan.validate_plan(plan, call.ws)
    stale = edit_plan.stale(call.ws, plan)
    faults = _sketch_faults(call, row["id"], fps)
    per_source = {}
    for clip in clips:
        per_source[clip["source"]] = per_source.get(clip["source"], 0) + 1
    seconds = (max(item["start"] + item["frames"] for item in items) - min(item["start"] for item in items)) / float(fps) if items else 0
    return {"variant": row["id"], "plan": doc["plan"], "kind": doc["kind"], "direction": doc.get("direction"), "status": doc["status"],
            "footage": {"sources": len(per_source), "clips": len(clips), "per_source": sorted(per_source.values(), reverse=True)[:8]},
            "pace": _pace(clips, fps), "peaks": _peaks(call, plan, clips, fps),
            "sync": {"anchored_clips": sum(1 for clip in clips if clip.get("anchor")), "clips": len(clips),
                     "music_start": (plan.get("inputs") or {}).get("music_start")},
            "effects": {"fades": _faded(items), "per_minute": round(_faded(items) * 60 / seconds, 3) if seconds else None},
            "delivery": {"problems": len(found["problems"]) + len(faults), "first": found["problems"][:3] + [{"code": "sketch", "message": text}
                                                                                                             for text in faults[:3]],
                         "stale": len(stale), "sketch_faults": len(faults)},
            "hard": {"ok": bool(found["ok"] and not stale and not faults)}}


def _compare(call, request):
    rows = [_profile(call, {"id": item, **call.document(item, "variant")[0]}) for item in request["variants"]]
    rows.sort(key=lambda row: (not row["hard"]["ok"], row["delivery"]["problems"]))   # compliance only: preference never orders
    compliant = [row["variant"] for row in rows if row["hard"]["ok"]]
    pick = request.get("preference")
    if pick is None:
        winner, basis = None, "no human answer: silence is not a preference, so there is no winner"
    elif pick["variant"] not in request["variants"]:
        raise ToolError(f"The preference names {pick['variant']}, which is not compared here. Nothing was read as a preference.")
    elif pick["variant"] not in compliant:
        winner, basis = None, "the preferred version fails hard compliance: no winner"
    else:
        winner, basis = pick["variant"], {"user_words": pick["words"]}
    return {"rows": rows, "compliant": compliant, "winner": winner, "basis": basis, "budget": _budget(call),
            "order": "hard compliance, then delivery faults; preference is reported separately",
            "not_measured": ["the picture and sound of any render", "human preference unless given", "effect quality (only fade counts)"]}


def _joined(found, applied):
    """An audit whose render joined (same project token and revision) an applied state of the plan."""
    link = (found.get("links") or {}).get("render") or {}
    return link.get("status") == "joined" and (link.get("project_token"), link.get("revision")) in applied


def _readiness(call, variant_id, doc):
    """Each need of a combined version with the recorded facts that meet it (empty while unmet). Only documents count: a preview of every
    unit of the plan made after the combination and not blocked, and a joined audit of a render of an applied state of the plan.
    A statement, a reply or a note meets nothing."""
    ws = call.ws
    made, root = ws.index()[variant_id]["seq"], edit_plan._lineage(ws, doc["plan"])
    fresh = [(doc_id, found) for doc_id, found, seq in _docs(call, "preview")
             if seq > made and found["verdict"] != "blocked" and edit_plan._lineage(ws, found["plan"]) == root]
    total, covered = (fresh[-1][1]["units"] if fresh else 0), {}
    for doc_id, found in fresh:   # oldest first, so the newest preview of each unit is kept
        covered[found["unit"]] = doc_id
    applied = {(found.get("project_token"), found.get("revision_after")) for _, found, _ in edit_plan.executions(ws, doc["plan"])
               if found.get("state") == "completed" and found.get("revision_after")}
    audits = [doc_id for doc_id, found, _ in _docs(call, "audit") if _joined(found, applied)]
    checks = [{"need": NEEDS[0], "met_by": [covered[unit] for unit in range(total)] if total and all(unit in covered for unit in range(total)) else [],
               "why": f"{sum(unit in covered for unit in range(total))} of {total} units have a preview made after the combination"},
              {"need": NEEDS[1], "met_by": audits[-1:], "why": "no audit of a render of an applied state of this plan" if not audits else "joined audit"}]
    unmet = [check["need"] for check in checks if not check["met_by"]]
    return {"ready": not unmet, "unmet": unmet, "checks": checks}


def _adopt(call, request):
    """The user's one decision on a variant: adopt (with the sequences chosen) or abandon. Abandoning keeps every source and sketch."""
    doc = call.document(request["variant"], "variant")[0]
    plan = call.document(doc["plan"], "edit_plan")[0]
    decision = DECISIONS[request.get("decision", "adopt")]
    chosen = request.get("sequences", [])
    if decision == "abandoned" and chosen:
        raise ToolError("abandon takes no sequences: it sets the whole branch aside. Nothing was stored.")
    known = {seq["id"] for seq in plan.get("sequences", [])}
    missing = [seq for seq in chosen if seq not in known]
    if missing:
        raise ToolError(f"The variant has no sequence {missing[0]} (it has {', '.join(sorted(known)) or 'none'}). Nothing was stored.")
    needs = list(doc.get("needs", []))
    combined = doc["kind"] == "combined"
    readiness = _readiness(call, request["variant"], doc) if combined else {}   # ready only when every need has a recorded fact
    pending = {"state": "needs_preview", "apply": "nothing may be applied to this plan before a new preview of it"} if combined and not readiness["ready"] else {}
    fields = {"variant": request["variant"], "plan": doc["plan"], "decision": decision, "words": request["words"], "by": "user",
              "sequences": chosen, "needs": needs, **readiness, **pending, **({"reason": request["reason"]} if "reason" in request else {})}
    with call.ws.lock():   # the check and the write are one step: a second decision is never stored beside the first
        earlier = [(found_id, found) for found_id, found, _ in _docs(call, "variant_adoption") if found["variant"] == request["variant"]]
        if earlier:
            raise ToolError(f"variant {request['variant']} already has a decision ({earlier[0][1]['decision']}, {earlier[0][0]}): one decision per "
                            "variant, so this one is refused. Nothing was stored.")
        written = direction.put_server_locked(call.ws, "variant_adoption", fields, call.author)
    return {"adoption": written["id"], "variant": request["variant"], "plan": doc["plan"], "decision": decision, "status": doc["status"],
            "sequences": chosen or "all", "needs": needs, **readiness, **pending,
            **({"junctions": doc["junctions"], "dropped": doc["dropped"]} if combined else {}),
            "sketches_kept": True,
            "next": "adoption records the decision only: a plan that needs a preview still needs one before any edit."
            if doc["status"] == "needs_preview" else "adoption records the decision only; compile and preview the plan before any edit."}


def _combine(call, request):
    parts = []
    for part in request["parts"]:
        doc = call.document(part["variant"], "variant")[0]
        plan = call.document(doc["plan"], "edit_plan")[0]
        known = {seq["id"] for seq in plan.get("sequences", [])}
        missing = [seq for seq in part["sequences"] if seq not in known]
        if missing:
            raise ToolError(f"variant {part['variant']} has no sequence {missing[0]}. Nothing was stored.")
        parts.append((part, doc, plan))
    if len({part["variant"] for part, _, _ in parts}) != len(parts):
        raise ToolError("a part names the same variant twice. Nothing was stored.")
    first = parts[0][2]
    timeline = dict(first["timeline"])
    tracks = sorted((track["key"], track["type"], track["order"]) for track in first["tracks"])
    merged, items, sequences, junctions, phases, cursor = {}, [], [], [], set(), 0
    fps = clocks.rate(timeline["rate"])
    windows, plans = [], {doc["plan"]: plan for _, doc, plan in parts}   # (plan, low, high, shift) of each kept span
    for number, (part, doc, plan) in enumerate(parts, 1):
        if clocks.rate(plan["timeline"]["rate"]) != clocks.rate(timeline["rate"]) or (plan["timeline"]["width"], plan["timeline"]["height"]) != (timeline["width"], timeline["height"]):
            raise ToolError(f"variant {part['variant']} has another rate or frame size: its clips cannot join this plan. Nothing was stored.")
        if sorted((track["key"], track["type"], track["order"]) for track in plan["tracks"]) != tracks:
            raise ToolError(f"variant {part['variant']} has other tracks: combine needs the same tracks in every part. Nothing was stored.")
        for found in plan["sources"]:
            if merged.setdefault(found["key"], found) != found:
                raise ToolError(f"source {found['key']} differs between parts: the same key names two files. Nothing was stored.")
        chosen = [item for item in plan["items"] if item.get("sequence") in part["sequences"]]
        if not chosen:
            raise ToolError(f"variant {part['variant']} has no clip in the chosen sequences. Nothing was stored.")
        if any(item.get("event_id") for item in chosen):
            raise ToolError("a chosen clip is already on the timeline (event_id): combine builds a new plan from plan clips only. Nothing was stored.")
        low = min(item["start"] for item in chosen)
        high = max(item["start"] + item["frames"] for item in chosen)
        for item in chosen:
            moved = copy.deepcopy(item)
            moved.update(id=f"p{number}_{item['id']}", start=item["start"] - low + cursor)
            if "sequence" in item:
                moved["sequence"] = f"p{number}_{item['sequence']}"
            if "group" in item:
                moved["group"] = f"p{number}_{item['group']}"
            if moved.get("anchor", {}).get("target") is not None:   # the target is a timeline second: it moves with its clip
                moved["anchor"]["target"] = clocks.text(clocks.exact(moved["anchor"]["target"]) + Fraction(cursor - low) / fps)
            items.append(moved)
        for seq in plan.get("sequences", []):
            if seq["id"] in part["sequences"]:
                sequences.append({**seq, "id": f"p{number}_{seq['id']}", "start": seq["start"] - low + cursor, "end": seq["end"] - low + cursor})
        windows.append((doc["plan"], low, high, cursor - low))
        if number > 1:
            junctions.append({"at": cursor, "from": number - 1, "to": number, "gap": 0})
        cursor += high - low
        phases.add(_music_key((plan.get("inputs") or {}).get("music_start")))
    carried = {"ducks": [], "envelopes": [], "markers": [], "cues": []}
    lost = {"ducks": 0, "envelopes": 0, "markers": 0, "subtitles": 0, "changes": 0, "gaps": 0}
    for plan_id, body_plan in plans.items():   # each plan's rows once, moved into the first kept span that holds them
        for key in ("ducks", "envelopes", "markers"):
            for row in body_plan.get(key, []):
                shift = _place(windows, plan_id, *_span(row))
                if shift is None:
                    lost[key] += 1
                else:
                    carried[key].append(_shifted(row, shift))
        for cue in (body_plan.get("subtitles") or {}).get("cues", []):
            shift = _place(windows, plan_id, cue["start"], cue["end"])
            if shift is None:
                lost["subtitles"] += 1
            else:
                carried["cues"].append(_shifted(cue, shift))
        lost["changes"] += len(body_plan.get("changes", []))
        lost["gaps"] += len(body_plan.get("gaps", []))
    carried["cues"].sort(key=lambda cue: cue["start"])
    phase = "unverified" if phases == {"null"} else "aligned" if len(phases) == 1 else "mismatch"
    notes = [f"combined from {len(parts)} parts: {len(junctions)} junction(s), each contiguous (gap 0)"]
    notes += [f"{count} {key} not carried (outside the kept span, or not a kind combine moves): place them again"
              for key, count in lost.items() if count]
    if phase == "mismatch":
        notes.append(f"music phase differs between parts ({', '.join(sorted(phases))}): re-align before any music claim")
    if phase == "unverified":
        notes.append("music phase not recorded in any part: unverified")
    body = {"title": request.get("title") or f"Combined ({len(parts)} parts)", "purpose": "build", "timeline": {**timeline, "length": cursor},
            "sources": list(merged.values()), "tracks": first["tracks"], "items": items, "sequences": sequences,
            "inputs": {"parent": parts[0][1]["plan"]}, "exceptions": notes,
            "history": [{"what": f"combined: parts {', '.join(part['variant'] for part, _, _ in parts)}", "from": parts[0][1]["plan"]}]}
    for key in ("ducks", "envelopes", "markers"):
        if carried[key]:
            body[key] = carried[key]
    if carried["cues"]:
        body["subtitles"] = {**{key: value for key, value in (first.get("subtitles") or {}).items() if key != "cues"}, "cues": carried["cues"]}
    body["history"][0]["why"] = "ducks, envelopes, markers and subtitle cues move with their span; anything outside it is listed as not carried"
    report_ = edit_plan.validate_plan(body, call.ws)
    if not report_["ok"]:
        raise ToolError(f"The combined plan is invalid: {report_['problems'][0]['message']}. Nothing was stored.")
    dropped = [{"variant": part["variant"], "sequences": [seq["id"] for seq in plan.get("sequences", []) if seq["id"] not in part["sequences"]],
                "clips": sum(1 for item in _own(plan["items"]) if item.get("sequence") not in part["sequences"])} for part, _, plan in parts]
    written = edit_plan.new_plan(call, body)
    variant = call.put("variant", {"kind": "combined", "parent": parts[0][1]["plan"], "plan": written["id"], "digest": direction.digest(_content(items)),
                                   "status": "needs_preview", "phase": phase, "parts": [{"variant": part["variant"], "plan": doc["plan"],
                                                                                       "sequences": part["sequences"]} for part, doc, _ in parts],
                                   "junctions": junctions, "dropped": dropped, "needs": NEEDS, "may_vary": [], "must_keep": MUST_KEEP})
    return {"variant": variant["id"], "plan": written["id"], "junctions": junctions, "dropped": dropped, "phase": phase, "notes": notes,
            "needs": NEEDS}


def _span(row):
    """First and last frame a timeline row covers: a duck's speech, an envelope's points, a marker or a subtitle cue."""
    if "speech" in row:
        return min(span["start"] for span in row["speech"]), max(span["end"] for span in row["speech"])
    if "points" in row:
        return min(point["frame"] for point in row["points"]), max(point["frame"] for point in row["points"])
    if "frame" in row:
        return row["frame"], row.get("end", row["frame"])
    return row["start"], row["end"]


def _place(windows, plan_id, first, last):
    """The shift of the first kept span of this plan that holds frames first to last, or None."""
    return next((shift for owner, low, high, shift in windows if owner == plan_id and low <= first and last <= high), None)


def _shifted(row, by):
    """A copy of a timeline row with every frame it holds moved by `by` frames."""
    moved = copy.deepcopy(row)
    for part in (moved, *moved.get("speech", []), *moved.get("points", [])):
        for key in ("start", "end", "frame"):
            if key in part:
                part[key] += by
    return moved


def _music_key(value):
    return "null" if value is None else str(value)


def _list(call, request):
    sketch_of = {doc_id: document["variant"] for doc_id, document, _ in _docs(call, "variant_sketch")}
    reviews = [sketch_of.get(sketch) for _, document, _ in _docs(call, "variant_review") for sketch in document["sketches"]]
    decided = {document["variant"]: document for _, document, _ in _docs(call, "variant_adoption")}
    excerpts = [document for _, document, _ in _docs(call, "variant_excerpt")]
    rows = []
    for doc_id, document, _ in _docs(call, "variant"):
        if request.get("plan") not in (None, document["parent"]):
            continue
        inputs = call.document(document["plan"], "edit_plan")[0].get("inputs") or {}
        unresolved = len(call.document(inputs["story"], "story")[0]["unresolved"]) if inputs.get("story") else None
        mine = [row["decision"] for row in excerpts if row["variant"] == doc_id]
        profile = _profile(call, {"id": doc_id, **document})
        status = _readiness(call, doc_id, document) if document["kind"] == "combined" else {}
        rows.append({**({"ready": status["ready"], "unmet": status["unmet"]} if status else {}),"variant": doc_id, "kind": document["kind"], "direction": document.get("direction"), "parent": document["parent"],
                     "plan": document["plan"], "status": document["status"], "digest": document["digest"][:12],
                     "compliant": profile["hard"]["ok"], "delivery_problems": profile["delivery"]["problems"],
                     "sketches": sum(1 for owner in sketch_of.values() if owner == doc_id),
                     "sketch_status": "sketched" if doc_id in sketch_of.values() else "not sketched", "reviews": reviews.count(doc_id),
                     "excerpts": mine, "decision": decided[doc_id]["decision"] if doc_id in decided else None,
                     "needs": document.get("needs", []), "unresolved": unresolved, "replaces": document.get("replaces")})
    return {**call.page("variants", rows, direction.digest(rows)), "budget": _budget(call),
            "not_measured": ["unresolved is null for a combined variant: it names no story", "playback of a review's excerpts (only that they decode)"]}


ACTIONS = {
    "directions": Action(_directions, DIRECTIONS_REQUEST,
                         "The four creative directions: how each differs, what may vary, what must be kept, and which the budget leaves room for.",
                         access="read", example={"directions": ["cinematic", "dynamic", "narrative", "experimental"], "count": 2},
                         conditions=("Reads the brief's direction budget. Spends nothing.",)),
    "fork": Action(_fork, FORK_REQUEST,
                   "A child version of a plan under one direction's fade pattern, with its parent named; the parent is unchanged.",
                   access="store", example={"plan": "plan0001", "direction": "cinematic"},
                   conditions=("An identical version is refused before any spending. Spends one direction slot.",)),
    "generate": Action(_generate, GENERATE_REQUEST,
                       "Structural alternatives from a plan's story: the story search re-run with each direction's windows, constraints and fades. "
                       "count caps how many are made; the directions not made are listed with the reason.",
                       access="store", example={"plan": "plan0001", "directions": ["dynamic", "experimental"], "count": 2},
                       conditions=("Colour-only, renamed and identical versions are refused. Each made version spends one alternative slot.",
                                   "An identical version is found only after the story search has run: that search costs time, but a refusal spends nothing.")),
    "trim": Action(_trim, TRIM_REQUEST,
                   "A changed copy of one branch: items shortened or dropped by id, later items moved up. It replaces that branch; parent and siblings are unchanged.",
                   access="store", example={"variant": "variant0001", "shorten": [{"id": "s002", "frames": 45}], "drop": ["s004"],
                                            "reason": "The middle is slow."},
                   conditions=("Identical copies are refused before spending. Spends one iteration. Timeline rows (ducks, envelopes, markers, subtitles) "
                               "are refused, not moved. Nothing is deleted.",)),
    "sketch": Action(_sketch, SKETCH_REQUEST,
                     "A local rhythm mockup of a variant: picture clips at low resolution, no audio, no effects. Never a render.",
                     access="file", example={"variant": "variant0001", "file": "D:\\Media\\sketch-a.mp4", "width": 320},
                     conditions=("Starts no VEGAS job and no full render. Counts once per variant in the sketch budget.",)),
    "review": Action(_review, REVIEW_REQUEST,
                     "A local page with two sketches as Excerpt A and Excerpt B, in a balanced hidden order, with neutral labels.",
                     access="file", example={"sketches": ["sketch0001", "sketch0002"], "folder": "D:\\Media\\review", "reviewer_context": "none"},
                     conditions=("Blind only when the reviewer context is none. The page names no variant.",)),
    "reveal": Action(_reveal, REVEAL_REQUEST, "Records which variant was A and which was B, after the review, with the reviewer's answer in their words.",
                     access="store", example={"review": "review0001", "choice": "a", "words": "The first one feels slower."},
                     conditions=("A reveal sent without choice and words leaves the answer open; the first answer after it is stored with the reveal kept. "
                                 "Once answered, the answer cannot change.",)),
    "compare": Action(_compare, COMPARE_REQUEST,
                      "Footage, pace, peaks, sync, effect density, delivery faults and budget of variants, with hard compliance apart from preference.",
                      access="read", example={"variants": ["variant0001", "variant0002"]},
                      conditions=("No human answer means no winner.",)),
    "adopt": Action(_adopt, ADOPT_REQUEST, "Records the user's one decision on a variant (adopt with its sequences, or abandon) in the user's words; changes no plan.",
                    access="store", example={"variant": "variant0001", "decision": "adopt", "words": "Use this opening.", "sequences": ["hook"]},
                    conditions=("A second decision on the same variant is refused. Sketches, sources and plans are kept: nothing is deleted.",)),
    "combine": Action(_combine, COMBINE_REQUEST,
                      "A new child plan from sequences of several variants, contiguous, with music phase checked; it needs a preview and an audit.",
                      access="store", example={"parts": [{"variant": "variant0001", "sequences": ["hook"]},
                                                         {"variant": "variant0002", "sequences": ["ending"]}]},
                      conditions=("Anchors, ducks, envelopes, markers and subtitles are not carried: they are listed as exceptions.",)),
    "excerpt": Action(_excerpt, EXCERPT_REQUEST,
                      "The exact vegas_render request for the first seconds of a variant: described and stored, never submitted.",
                      access="store", example={"variant": "variant0001", "file": "D:\\Media\\excerpt-a.mp4", "renderer": "<installed renderer>",
                                               "template": "<installed template>", "seconds": 10},
                      conditions=("Starts no VEGAS job. The variant's plan must be applied in VEGAS before the render shows it.",)),
    "refuse": Action(_refuse, REFUSE_REQUEST, "Records the user's refusal of an excerpt, in the user's words. Starts nothing.", access="store",
                     example={"excerpt": "excerpt0001", "words": "Not this cut."}),
    "list": Action(_list, LIST_REQUEST, "Shortlist of variants by id: lineage, sketch status, compliance, decision, reviews, excerpts, unresolved choices, "
                                       "and the budget. Reads only; pages resume by cursor.",
                   access="read",
                   example={"plan": "plan0001"}, pages="variants"),
}
