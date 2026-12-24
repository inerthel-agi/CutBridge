"""Editorial memory, version 2 (lot A): applicable cases for a context, contradictions, the lifecycle of a case, candidate patterns and
the decision library. Only the action that names a case writes it: reads never rewrite a file, and an inferred pattern is returned,
never stored. See records/memory.py and docs/editorial-tools.md.
"""

import json
import math
from contextlib import contextmanager

from . import direction
from .bridge import file_lock, read_json, timestamp, utc_now, write_json
from .records.common import ID, strings
from .records.memory import ADDED, VALUE
from .schemas import TEXT, ToolError, obj, validate

SELECTORS = ("project", "series", "genre", "sequence", "effect")
CONTEXT_KEYS = ("series", "genre", "sequence", "effect")   # what a pattern groups by; the project is counted, not grouped
RANK = {"sequence": 1, "effect": 1, "project": 2, "series": 3, "genre": 4}   # a case ranks by its most specific selector; none is always (5)
REASONS = ("context_missing", "disabled", "superseded", "other_project", "other_context", "pending_correction", "rejected", "evidence_only", "unscoped")
SERVER_KEYS = ("status", "history", "superseded_by", "outcome_words")
NOTE = "Only cases with a parameter and a value can contradict: free text was not compared."
SUBJECT = ADDED["subject"]
OUTCOME = obj({"id": ID, "outcome": strings("accepted", "rejected"), "user_words": TEXT}, ("id", "outcome", "user_words"))
INSTRUCTION = obj({"text": TEXT, "topic": ID, "value": VALUE}, ("text",))


def _subject(case):
    subject = case.get("subject")
    return {key: subject[key] for key in SELECTORS if isinstance(subject, dict) and isinstance(subject.get(key), str)}


def _fix(case):
    return case["correction"] if isinstance(case.get("correction"), dict) else {}


def _rank(subject):
    """(number, name) of the most specific selector; always is 5."""
    return min(((RANK[key], key) for key in subject), default=(5, "always"))


def _setting(case):
    """(parameter, value) a case states in a form a contradiction can compare, or None. A correction states what the user asked for."""
    if case.get("kind") == "correction":
        fix = _fix(case)
        return (fix["parameter"], fix["after"]) if "parameter" in fix and "after" in fix else None
    return (case["parameter"], case["value"]) if "parameter" in case and "value" in case else None


def _key(value):
    """Settings compare by value: 1 and 1.0 are one value; text is compared as written."""
    return json.dumps(float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else value, sort_keys=True)


def _tier(row):
    return 1 if row["kind"] == "exception" else 2


def _scalar(value, label):
    if isinstance(value, bool) or not (isinstance(value, (int, float)) and math.isfinite(value) or isinstance(value, str) and 0 < len(value) <= 256):
        raise ToolError(f"{label} must be a finite number, or text of 256 characters at most.")


def _judge(case, context, live=True):
    """(reason, why): reason is None when the case applies to the context. live=False ignores status and outcome (disabled guidance)."""
    status = case.get("status", "active")
    if live and status not in (None, "active"):
        return ("disabled", "the case is disabled") if status == "disabled" else ("superseded", f"replaced by {case.get('superseded_by')}")
    kind = case.get("kind", "preference")
    if kind == "validation":
        return "evidence_only", "a validation is evidence, not a rule"
    if live and kind == "correction" and case.get("outcome", "pending") != "accepted":
        if case.get("outcome") == "rejected":
            return "rejected", "the user rejected this correction"
        return "pending_correction", "no outcome yet: not applied"
    reach, subject = case.get("applies_to", "this_video"), _subject(case)
    if reach not in direction.REACH or (reach == "this_video" and "project" not in subject) or (reach == "similar_context" and not subject):
        return "unscoped", "names no project (this video) or no selector (similar context)"
    if "project" in subject and "project" in context and context["project"] != subject["project"]:
        return "other_project", f"the case is for project {subject['project']}"
    differ = [key for key in subject if key in context and direction.fold(str(context[key])) != direction.fold(str(subject[key]))]
    if differ:
        return "other_context", f"the case is for {differ[0]} {subject[differ[0]]}"
    absent = [key for key in subject if key not in context]
    if absent:
        return "context_missing", f"the context gives no {absent[0]}, which the case needs"
    return None, ("matches " + "; ".join(f"{key} {subject[key]}" for key in subject)) if subject else "a standing rule: applies in every context"


def _describe(case_id, case, why):
    subject = _subject(case)
    row = {"id": case_id, "kind": case.get("kind", "preference"), "reach": case.get("applies_to", "this_video"), "rank": _rank(subject)[1], "why": why}
    if subject:
        row["scope"] = subject
    setting = _setting(case)
    if setting:
        row["setting"] = {"parameter": setting[0], "value": setting[1]}
    if case.get("kind") == "correction":
        evidence = _fix(case).get("evidence")
        row["evidence"] = evidence if isinstance(evidence, list) else []
        row["evidence_missing"] = not row["evidence"]
    return row


def load_cases(folder):
    """(cases by id, warnings): every readable case of the memory. Reads only: nothing is rewritten, version 1 cases included."""
    cases, warnings = {}, []
    if not folder.is_dir():
        return cases, warnings
    for path in sorted(folder.glob("*.json")):
        try:
            case = read_json(path, direction.MAX_DOCUMENT * 2)
        except (OSError, ValueError, ToolError) as error:
            warnings.append(f"{path.name}: skipped ({error if isinstance(error, ToolError) else type(error).__name__}).")
            continue
        if not isinstance(case, dict):
            warnings.append(f"{path.name}: skipped (not a JSON object).")
            continue
        header = case.get("cutbridge_doc")
        version = header.get("version", 1) if isinstance(header, dict) else 1
        if not isinstance(version, int) or version > 2:
            warnings.append(f"{path.name}: skipped (case version {version} is not read by this CutBridge; update it).")
            continue
        cases[path.stem] = case
    for old, new in replacements(cases).items():
        cases[old] = {**cases[old], "status": "superseded", "superseded_by": new}
    return cases, warnings


def replacements(cases):
    """old id -> the newer case that names it in supersedes (the newest, if two do). One write records a replacement, so this is the record."""
    found = {}
    for case_id, case in sorted(cases.items(), key=lambda item: (str(item[1].get("created_utc", "")), item[0])):
        old = case.get("supersedes")
        if isinstance(old, str) and old in cases and old != case_id:
            found[old] = case_id
    return found


@contextmanager
def _lock(folder):
    """One writer at a time for the whole memory; a busy memory refuses with nothing changed."""
    folder.mkdir(parents=True, exist_ok=True)
    try:
        with file_lock(folder / "memory.lock", timeout=10):
            yield
    except TimeoutError as error:
        raise ToolError("The memory is busy (another write holds it). Nothing was changed; try again.") from error


def _survey(cases, context, instruction=None, keywords=()):
    """(rows, left out by reason, contradictions, question): the applicable cases ranked, with why each applies."""
    context = {key: value for key, value in (context or {}).items() if value is not None}
    words = [direction.fold(word) for word in keywords]
    left, found = {reason: 0 for reason in REASONS}, []
    for case_id, case in cases.items():
        if words and not all(word in direction.searchable(case) for word in words):
            continue
        reason, why = _judge(case, context)
        if reason:
            left[reason] += 1
            continue
        found.append((_rank(_subject(case))[0], str(case.get("created_utc", "")), case_id, _describe(case_id, case, why)))
    found.sort(key=lambda item: item[2])
    found.sort(key=lambda item: item[1], reverse=True)   # newest first, as the listing shows them
    found.sort(key=lambda item: item[0])
    rows = [item[3] for item in found]
    contests, question = _contest(rows, instruction)
    return rows, left, contests, question


def _contest(rows, instruction):
    """Settings of one parameter that disagree. An explicit current instruction beats an exception, an exception beats a standing rule,
    and within a tier the narrower rule wins. Equal standing rules stay unresolved: one question is returned, for the first of them."""
    groups = {}
    for row in rows:
        if "setting" in row:
            groups.setdefault(row["setting"]["parameter"], []).append(row)
    found, question = [], None
    for parameter in sorted(groups):
        members = groups[parameter]
        if instruction and instruction.get("topic") == parameter:
            want = _key(instruction["value"])
            losers = [row for row in members if _key(row["setting"]["value"]) != want]
            for row in losers:
                row["overridden_by"] = "instruction"
            if losers:
                found.append({"parameter": parameter, "winner": {"by": "instruction", "value": instruction["value"]}, "reason": "instruction",
                              "overridden": [row["id"] for row in losers]})
            continue
        if len({_key(row["setting"]["value"]) for row in members}) < 2:
            continue
        best = min(_tier(row) for row in members)
        top = [row for row in members if _tier(row) == best]
        closest = min(_rank(row.get("scope", {}))[0] for row in top)
        tied = [row for row in top if _rank(row.get("scope", {}))[0] == closest]
        values = {_key(row["setting"]["value"]): row["setting"]["value"] for row in tied}
        if len(values) > 1:
            if question is None:
                question = (f"Two {'exceptions' if best == 1 else 'standing rules'} set {parameter} differently "
                            f"({' or '.join(str(values[key]) for key in sorted(values))}): which one applies here?")
            found.append({"parameter": parameter, "unresolved": True, "values": [values[key] for key in sorted(values)],
                          "cases": sorted(row["id"] for row in tied)})
            continue
        winner = tied[0]
        losers = [row for row in members if _key(row["setting"]["value"]) != _key(winner["setting"]["value"])]
        for row in losers:
            row["overridden_by"] = winner["id"]
        found.append({"parameter": parameter, "winner": {"case": winner["id"], "value": winner["setting"]["value"]},
                      "reason": "exception" if best == 1 else "more_specific", "overridden": sorted(row["id"] for row in losers)})
    return found, question


def resolve(bridge, context, instruction=None, keywords=()):
    """Applicable cases for a context: ranked, each with why it applies; the counts left out and why; contradictions; at most one question."""
    cases, warnings = load_cases(direction.memory_folder(bridge, create=False))
    rows, left, found, question = _survey(cases, context, instruction, keywords)
    result = {"applicable": rows, "total": len(rows), "left_out": left, "contradictions": found, "compared": NOTE}
    if question:
        result["question"] = question
    if warnings:
        result["warnings"] = warnings
    return result


def _patterns(cases):
    """Candidate preferences from accepted corrections repeated across projects, grouped by parameter and context. Nothing is stored."""
    groups = {}
    for case_id, case in cases.items():
        if case.get("kind") != "correction" or case.get("status", "active") != "active" or case.get("outcome") not in ("accepted", "rejected"):
            continue
        fix, subject = _fix(case), _subject(case)
        if "parameter" not in fix or "after" not in fix:
            continue
        group = groups.setdefault((fix["parameter"], tuple(subject.get(key, "") for key in CONTEXT_KEYS)), {"accepted": {}, "contrary": []})
        if case["outcome"] == "accepted":
            group["accepted"].setdefault(_key(fix["after"]), []).append((subject.get("project", ""), case_id, fix["after"]))   # "" is no project
        else:
            group["contrary"].append(case_id)
    found = []
    for parameter, context in sorted(groups):
        group = groups[(parameter, context)]
        for value_key in sorted(group["accepted"]):
            hits = group["accepted"][value_key]
            projects = {project for project, _, _ in hits if project}   # retries on one project count once; no project is no project
            if len(projects) < 2:
                continue
            found.append({"parameter": parameter, "value": hits[0][2], "context": {key: value for key, value in zip(CONTEXT_KEYS, context) if value},
                          "projects": len(projects), "supporting": sorted(case_id for _, case_id, _ in hits), "contrary": len(group["contrary"]),
                          "inferred": True})
    return found


def _case_at(folder, case_id, label):
    if not (folder / f"{case_id}.json").is_file():
        raise ToolError(f"{label}: no case {case_id} in the memory.")
    return direction._case(folder, case_id)


def _record(folder, case_id, fields, note):
    """Change a case in place and keep the change in its history (the words stay as the user gave them)."""
    case = direction._case(folder, case_id)
    case.update(fields)
    case["history"] = [*case.get("history", []), {"utc": timestamp(utc_now()), **note}]
    write_json(folder / f"{case_id}.json", case)


def _reach(value, label):
    if value not in direction.REACH:
        raise ToolError(f"{label}: unknown reach {value!r}.")
    return direction.REACH.index(value)


def check_case(case):
    """Rules between the fields of a new case, checked before anything is written."""
    server = [key for key in SERVER_KEYS if key in case]
    if server:
        raise ToolError(f"arguments.case: {', '.join(server)} are written by the server; leave them out.")
    subject, kind = case.get("subject", {}), case.get("kind", "preference")
    if ("sequence" in subject or "effect" in subject) and "project" not in subject:
        raise ToolError("arguments.case.subject: a sequence or effect name belongs to one project: give project too.")
    if kind == "exception" and "project" not in subject:
        raise ToolError("arguments.case: an exception is local: give subject.project, the project it applies to.")
    if ("parameter" in case) != ("value" in case):
        raise ToolError("arguments.case: parameter and value go together.")
    if "value" in case:
        _scalar(case["value"], "arguments.case.value")
    if kind == "correction":
        fix = case.get("correction")
        if not isinstance(fix, dict) or "parameter" not in fix or "after" not in fix:
            raise ToolError("arguments.case.correction: a correction needs parameter and after (the value the user asked for).")
        if case.get("outcome", "pending") != "pending":
            raise ToolError("arguments.case.outcome: a new correction is pending; the outcome action records what the user decided.")
        for name in ("before", "after"):
            if name in fix:
                _scalar(fix[name], f"arguments.case.correction.{name}")
    elif "correction" in case or "outcome" in case:
        raise ToolError("arguments.case: correction and outcome belong to kind correction.")


def _live(folder, case_id, label):
    """The case as the memory holds it now: a supersession a newer case records shows as its status. Raises when missing or unreadable."""
    cases, _ = load_cases(folder)
    if case_id in cases:
        return cases[case_id]
    _case_at(folder, case_id, label)   # missing: no case
    raise ToolError(f"{label}: case {case_id} is not readable by this CutBridge; nothing was changed.")


def current(folder, case_id):
    """A case for reading: its status and superseded_by as the memory holds them now."""
    case = _case_at(folder, case_id, "arguments.id")
    return load_cases(folder)[0].get(case_id, case)


def add(folder, case, case_id):
    """Store a new case after the checks. A case that names supersedes replaces the one it names: that newer case is the only record, so
    one write makes the replacement and a crash before it changes nothing."""
    check_case(case)
    replaced = case.get("supersedes")
    old = _case_at(folder, replaced, "arguments.case.supersedes") if replaced is not None else None   # reads first: a refusal creates nothing
    with _lock(folder):
        if old is not None:
            live = load_cases(folder)[0].get(replaced, old)
            if live.get("status") == "superseded":
                raise ToolError(f"arguments.case.supersedes: that case is superseded by {live.get('superseded_by')}; supersede that one.")
            if _reach(case.get("applies_to", "this_video"), "arguments.case.applies_to") > _reach(old.get("applies_to", "this_video"), "arguments.case.supersedes"):
                raise ToolError("arguments.case.supersedes: a replacement cannot widen the reach of the case it replaces; create a new case in the user's words.")
            subject = _subject(case)
            for key, value in _subject(old).items():
                if subject.get(key) != value:
                    raise ToolError(f"arguments.case.subject: a replacement keeps every selector of the case it replaces ({key} {value}); "
                                    "a different or wider case is a new case.")
        if case["cutbridge_doc"]["version"] >= 2:
            case["status"] = "active"
        if replaced is not None:
            case["history"] = [{"utc": timestamp(utc_now()), "action": "supersedes", "case": replaced}]
        write_json(folder / f"{case_id}.json", case, replace=False)
    return {"superseded": replaced} if replaced is not None else {}


def change(folder, case_id, action):
    """disable or enable one case. A superseded case cannot be changed this way."""
    _live(folder, case_id, "arguments.id")   # reads first: a refusal changes nothing
    with _lock(folder):
        status = _live(folder, case_id, "arguments.id").get("status", "active")
        if action == "disable":
            if status != "active":
                raise ToolError(f"Case {case_id} is {status}: only an active case can be disabled.")
            new = "disabled"
        else:
            if status != "disabled":
                raise ToolError(f"Case {case_id} is {status}: only a disabled case can be enabled.")
            new = "active"
        _record(folder, case_id, {"status": new}, {"action": action})
    return {"id": case_id, "status": new}


def record_outcome(folder, fields):
    """Close a correction with the user's own outcome. A new attempt is a new correction."""
    case_id = fields["id"]
    _live(folder, case_id, "arguments.outcome.id")   # reads first: a refusal changes nothing
    with _lock(folder):
        case = _live(folder, case_id, "arguments.outcome.id")
        status = case.get("status", "active")
        if case.get("kind") != "correction":
            raise ToolError(f"arguments.outcome.id: {case_id} is not a correction; only a correction has an outcome.")
        if status != "active":
            raise ToolError(f"arguments.outcome.id: case {case_id} is {status}; only an active correction takes an outcome.")
        if case.get("outcome", "pending") != "pending":
            raise ToolError(f"arguments.outcome.id: {case_id} already has the outcome {case['outcome']}; a new attempt is a new correction.")
        _record(folder, case_id, {"outcome": fields["outcome"], "outcome_words": fields["user_words"]}, {"action": "outcome", "outcome": fields["outcome"]})
    return {"id": case_id, "outcome": fields["outcome"]}


def narrow(folder, case_id, applies_to):
    """Narrow a case towards this_video. A wider case is a new one, in the user's words."""
    _case_at(folder, case_id, "arguments.id")
    with _lock(folder):
        case = _case_at(folder, case_id, "arguments.id")
        if _reach(applies_to, "arguments.applies_to") > _reach(case.get("applies_to", "this_video"), "arguments.id"):
            raise ToolError(f"Case {case_id} applies to {case.get('applies_to')}; narrow only goes towards this_video. "
                            "A wider case is a new one, in the user's words.")
        if applies_to == "this_video" and "project" not in _subject(case):   # it would never apply: name the project first
            raise ToolError(f"Case {case_id} names no project, so it cannot narrow to this_video. Nothing was changed.")
        case.update(applies_to=applies_to, narrowed_utc=timestamp(utc_now()))
        write_json(folder / f"{case_id}.json", case)
    return {"id": case_id, "applies_to": applies_to}


def delete(folder, case_id):
    """Delete a case. A case it replaced stays replaced: that record is written before the newer case goes."""
    old = _case_at(folder, case_id, "arguments.id")
    result = {"id": case_id, "deleted": True}
    with _lock(folder):
        named = old.get("supersedes")
        if isinstance(named, str) and replacements(load_cases(folder)[0]).get(named) == case_id and (folder / f"{named}.json").is_file():
            _record(folder, named, {"status": "superseded", "superseded_by": case_id}, {"action": "superseded", "by": case_id})
            # A superseded case cannot be enabled, so the older words come back only as a new case the person states again.
            result["stays_replaced"] = {"case": named, "status": "superseded",
                                        "how_to_restore": f"Case {named} stays superseded. To bring its words back, store them again as a new case "
                                                          "with cutbridge_memory add (no supersedes); the old case keeps its record."}
        (folder / f"{case_id}.json").unlink()
    return result


def _references(case, known, cases):
    """The ids a case names (proposal, evidence, the case it replaces) with whether each still exists."""
    fix = _fix(case)
    named = [("proposal", fix.get("proposal"))] if isinstance(fix.get("proposal"), str) else []
    named += [("evidence", value) for value in (fix["evidence"] if isinstance(fix.get("evidence"), list) else [])]
    if isinstance(case.get("supersedes"), str):
        named.append(("case", case["supersedes"]))
    return [{"id": value, "kind": kind, "status": "found" if isinstance(value, str) and (value in known or value in cases) else "missing"}
            for kind, value in named if isinstance(value, str)]


def _traced(row, case, known, cases, words):
    """A library row with its origin, its references and, for a correction, whether any evidence is found."""
    item = {**row, "origin": "user", "references": _references(case, known, cases)}
    if "evidence_missing" in item:
        item["evidence_missing"] = not any(ref["kind"] == "evidence" and ref["status"] == "found" for ref in item["references"])
    if words:
        item["user_words"] = str(case.get("user_words", ""))
    return item


def library(bridge, ws, context=None, words=False):
    """What the memory does for one workspace: applied, set aside, contradictory and disabled guidance, each with its case, evidence and
    scope. Candidate patterns are listed apart and never applied. Words only when asked (the local report)."""
    cases, warnings = load_cases(direction.memory_folder(bridge, create=False))
    context = {**(context or {}), "project": ws.id}
    rows, left, found, question = _survey(cases, context)
    docs = ws.index()
    known = docs.keys() | ws.items(docs).keys()
    applied, set_aside = [], []
    for row in rows:
        item = _traced(row, cases[row["id"]], known, cases, words)
        overridden = item.pop("overridden_by", None)
        if overridden:
            item["reason"] = f"overridden by {overridden}"
            set_aside.append(item)
        else:
            applied.append(item)
    current = direction.current_intention(ws)
    if current:
        for item in current[1].get("cases", []):
            if item["treatment"] == "sets_aside":
                set_aside.append({"id": item["case"], "reason": item["reason"], "by": "intention",
                                  "references": [{"id": item["case"], "kind": "case", "status": "found" if item["case"] in cases else "missing"}]})
    for case_id, case in sorted(cases.items()):   # a correction without an accepted outcome is set aside, with its evidence state
        if case.get("kind") == "correction" and case.get("status", "active") == "active" and case.get("outcome", "pending") != "accepted" \
                and _judge({**case, "outcome": "accepted"}, context)[0] is None:
            why = "no outcome yet: not applied" if case.get("outcome", "pending") == "pending" else "the user rejected this correction"
            item = _traced(_describe(case_id, case, why), case, known, cases, words)
            item["reason"] = item.pop("why")
            set_aside.append(item)
    disabled = []
    for case_id, case in sorted(cases.items()):
        if case.get("status") == "disabled" and _judge(case, context, live=False)[0] is None:
            disabled.append(_traced(_describe(case_id, case, "disabled: it would apply here if it were active"), case, known, cases, words))
    result = {"workspace": ws.id, "context": context, "cases": len(cases), "applied": applied, "set_aside": set_aside, "contradictory": found,
              "disabled": disabled, "inferred": _patterns(cases), "left_out": left}
    if question:
        result["question"] = question
    if warnings:
        result["warnings"] = warnings
    return result


def call(bridge, action, arguments):
    """The version 2 actions of cutbridge_memory (direction.memory_call routes them here after its own name check)."""
    folder = direction.memory_folder(bridge, create=False)
    if action == "resolve":
        instruction = None
        if arguments.get("instruction") is not None:
            instruction = validate(arguments["instruction"], INSTRUCTION, "arguments.instruction")
            if "topic" in instruction and "value" not in instruction:
                raise ToolError("arguments.instruction: a topic needs a value, the setting the current instruction asks for.")
            if "value" in instruction and "topic" not in instruction:   # an unnamed setting would be silently ignored
                raise ToolError("arguments.instruction: a value needs a topic, the parameter it sets.")
            if "value" in instruction:
                _scalar(instruction["value"], "arguments.instruction.value")
        result = resolve(bridge, validate(arguments.get("context", {}), SUBJECT, "arguments.context"), instruction, arguments.get("keywords", []))
        rows, offset, limit = result.pop("applicable"), arguments.get("offset", 0), arguments.get("limit", 20)
        result["applicable"] = rows[offset:offset + limit]
        if offset + limit < len(rows):
            result["next"] = f"offset {offset + limit} gives the rest of the {len(rows)} applicable cases"
        return result
    if action == "outcome":
        return record_outcome(folder, validate(arguments["outcome"], OUTCOME, "arguments.outcome"))
    if action in ("disable", "enable"):
        return change(folder, arguments["id"], action)
    if action == "patterns":
        cases, warnings = load_cases(folder)
        return {"candidates": _patterns(cases), "stored": False, **({"warnings": warnings} if warnings else {})}
    ws = direction.Workspace(direction.workspace_folder(arguments["workspace"], bridge), bridge.home)
    return library(bridge, ws, validate(arguments.get("context", {}), SUBJECT, "arguments.context"))
