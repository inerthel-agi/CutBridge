"""Project context (lot O, 1.5.0): a read-only digest of a direction workspace for a new process or another model.

Recorded state comes from the journal and the documents. Live state comes only from action live: one get_project read, the only
VEGAS request this module can send. Nothing here writes a workspace file, resubmits a job or resumes an edit. Poll reads the
mailbox only (a settled expiry is written there, never a VEGAS request). A section a lot or a document cannot supply is named
in `unavailable`; the rest of the digest is still returned.
"""

import json
import re
from collections import Counter
from pathlib import Path

from . import direction
from .bridge import media_transfer, parse_time, read_json, utc_now
from .editorial import Action
from .records.common import BOOL
from .schemas import ToolError, obj

READ_WAIT = 60.0
SHOWN = 5
DECISIONS = ("selects", "structure", "effects", "export")
RECORDED_JOB = {"submitted": "pending", "completed": "completed", "failed": "failed", "interrupted": "interrupted", "refused": "refused",
                "unknown": "unknown"}   # refused is final: it is never polled, reconciled or listed as unresolved
UNRESOLVED = ("pending", "held", "interrupted", "expired", "unknown", "failed")
# A folder name may hold spaces, and so may the last name (a file "Mon Film.mp4"): the last name runs to a comma, quote or sentence end.
# Separators may be doubled: a path inside JSON text is written D:\\Media\\a.mp4.
SEGMENT = r'[^\\/\r\n"\'<>|]+[\\/]+'
LAST = (r'(?:[^\\/\r\n"\'<>|;!?.,]|\.(?=[^\s,;!?."\'<>|]))*'   # the name runs to a comma or sentence end ...
        r'(?:,[^\\/\r\n"\'<>|;!?,.]*\.\w{1,5}(?!\w))?')           # ... unless a comma piece ends in an extension: "Mon Film, v2.mp4"
HEADS = (r'[A-Za-z]:[\\/]+(?:' + SEGMENT + r')*',                 # C:\ and C:/ paths
         r'\\{2,}(?:[?.][\\/]+)?(?:' + SEGMENT + r')*',         # UNC \\server\share and \\?\ or \\.\ device paths
         r'(?<![\w.])~[\\/](?:' + SEGMENT + r')*',                # ~/ paths
         r'(?<![\w.])/(?:\w[^/\r\n"\'<>|]*/)+')                   # POSIX paths, a folder may hold spaces
REDACT = re.compile("|".join(head + LAST for head in HEADS))
# Keys with a known shape, and anything written after "password:" or "token=": a digest for another model never carries one.
SECRET = re.compile(r"(?<![A-Za-z0-9])(?:(?:sk|pk|rk)[-_][A-Za-z0-9_-]{12,}|(?:gh[oprsu]|glpat|hf|npm|xox[abprs])[-_][A-Za-z0-9_-]{10,}|github_pat_\w{20,}|AKIA[0-9A-Z]{12,}"
                    r"|AIza[0-9A-Za-z_-]{20,}|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]+)|-----BEGIN[^-]*PRIVATE KEY-----"
                    r"|(?:password|passwd|mot de passe|api[ _-]?key|cl[eé] api|secret|token|bearer)\s*[:=]\s*\S+", re.I)
EXCLUDED = ("provider credentials", "conversations and transcripts", "session labels and author identities", "personal absolute paths",
            "inline media", "annotations and labels (read them in the workspace's own index)")
THIS = "<this workspace>"


def clean(value, limit=160):
    """Text for a digest: absolute paths become [path], keys and passwords [secret], and the text is cut to `limit` characters. Unicode is kept."""
    if value is None:
        return None
    text = REDACT.sub("[path]", SECRET.sub("[secret]", str(value)))
    return text if len(text) <= limit else text[:limit] + "..."


def _short(value):
    """A document field as a digest shows it: a list is its count, a long text is cut, a dict is left out."""
    if isinstance(value, list):
        return len(value)
    if isinstance(value, str):
        return clean(value, 120)
    return None if isinstance(value, dict) else value


def _issue(st, code, severity, message, next_text):
    st["issues"].append({"code": code, "severity": severity, "message": message, "next": next_text})


def _part(st, name, make):
    """One section. A lot or document that fails leaves its name in unavailable; the digest goes on."""
    try:
        return make()
    except ToolError as error:
        st["unavailable"][name] = clean(str(error), 240)
    except Exception as error:  # a failing lot must not hide the rest of the digest
        st["unavailable"][name] = f"{type(error).__name__}: {clean(str(error), 160)}"
    return None


def _journal(ws):
    entries = ws.entries()
    numbers = sorted(int(match[1]) for match in (direction.ENTRY_NAME.fullmatch(path.name) for path in ws.journal.iterdir()) if match)
    readable, present = {entry["seq"] for entry in entries}, set(numbers)
    last = entries[-1] if entries else {}
    seq = last.get("seq", 0)
    value = direction.digest(last)
    try:
        head = read_json(ws.head)
    except (OSError, ValueError, ToolError):
        head = None
    if head is None:
        head_state = "absent"   # the head copy lives in the mailbox: another home has none
    elif isinstance(head, dict) and head.get("seq") == seq and head.get("hash") == value:
        head_state = "matches"
    else:
        head_state = "differs"  # a head copy that is not a readable record of this journal is a sign of damage too
    return {"snapshot": {"id": direction.digest({"workspace": ws.id, "seq": seq, "hash": value})[:16], "journal_seq": seq, "entries": len(entries)},
            "gaps": [n for n in range(1, max(numbers, default=0) + 1) if n not in present],
            "unreadable": sorted(present - readable), "head": head_state}


def _rows(ws):
    """Every document, newest first: {id, info, doc}; doc is None when the file changed outside CutBridge or cannot be read."""
    found = []
    for doc_id, info in sorted(ws.index().items(), key=lambda pair: -(pair[1].get("seq") or 0)):
        document, modified = ws.read(doc_id, info)
        found.append({"id": doc_id, "info": info, "doc": None if document is None or modified else document})
    return found


def _intact(row):
    if row["doc"] is None:
        raise ToolError(f"{row['id']} was changed outside CutBridge or is unreadable, so it is not used. Read it with cutbridge_direction get.")
    return row["doc"]


def _latest(rows, doc_type):
    return next((row for row in rows if row["info"].get("type") == doc_type and "superseded_by" not in row["info"]), None)


def _current(rows, doc_type):
    return [row for row in rows if row["info"].get("type") == doc_type and "superseded_by" not in row["info"]]


def _freshness(target):
    """current, changed or missing: the audited file against the size and time it was audited with (no path is returned)."""
    try:
        metadata = Path(target["path"]).stat()
    except (OSError, KeyError, TypeError, ValueError):
        return "missing"
    return "current" if metadata.st_size == target.get("bytes") and str(metadata.st_mtime_ns) == target.get("modified_ns") else "changed"


def _sections(st):
    """Every recorded section of the digest, each one isolated by _part."""
    rows, ws = st["rows"], st["ws"]

    def brief():
        from . import brief as briefs
        row = _latest(rows, "brief")
        if row is None:
            return None
        doc = _intact(row)
        counts = {"must": 0, "should": 0, "may": 0, "forbidden": 0}
        for item in doc.get("statements", []):
            key = "forbidden" if item.get("forbids") else item.get("strength")
            if key in counts:
                counts[key] += 1
        st["brief_doc"] = doc
        before = next((item["doc"] for item in rows if item["id"] == doc.get("supersedes")), None)
        if doc["cutbridge_doc"]["version"] == 1 and before and before["cutbridge_doc"]["version"] > 1 and before.get("statements"):
            # A 1.4 client may supersede a brief it cannot read in full: the old one stays on disk, and what it required is said here, never lost quietly.
            _issue(st, "brief_replaced_by_1_4", "problem", f"A 1.4 client replaced brief {doc['supersedes']}: its {len(before['statements'])} statement(s) are not in the new one.",
                   "Read the old brief with cutbridge_direction get and store a version 2 brief that keeps what still holds.")
        live = {**doc, "media_transfer": media_transfer()[0]}   # the viewing permission in force now, as cutbridge_brief gates use it
        st["gates"] = {decision: {"allowed": gate["allowed"], "needs": gate["needs"]} for decision, gate in
                       ((name, briefs.gate(live, name)) for name in DECISIONS)}
        st["requirements"] = [{"strength": "forbidden" if item.get("forbids") else "must", "topic": item.get("topic"), "text": clean(item.get("text"), 160)}
                              for item in doc.get("statements", []) if item.get("forbids") or item.get("strength") == "must"]
        # The brief's own question list: an answered question is not open, and questions it derives (duration, aspect, mode) are.
        found = briefs.ACTIONS["questions"].run(st["call"], {})
        st["questions"] = [{"topic": item["topic"], "question": clean(item["question"], 200), "effect": group["effect"]}
                           for group in found["questions"] for item in group["questions"]]
        return {"id": row["id"], "mode": doc.get("mode", "guided"), "mode_set": "mode" in doc, "request": clean(doc.get("request")),
                "sealed": "sealed" in row["info"], "deliveries": len(doc.get("deliveries", [])), "statements": counts,
                "questions": {"open": found["open"], "answered": len(found["answered"])}}

    def intention():
        found = direction.current_intention(ws)
        if found is None:
            return None
        doc_id, doc, kit_id, kit = found
        row = next(row for row in rows if row["id"] == doc_id)
        return {"id": doc_id, "stance": clean(doc.get("stance")), "sealed": "sealed" in row["info"], "declared_choices": len(doc.get("declared_choices", [])),
                "sequences": len(doc.get("sequences", [])), "cases": len(doc.get("cases", [])), "kit": kit_id, "kit_readable": kit is not None}

    def materials():
        items, files = [], {}
        for row in _current(rows, "material"):
            doc = _intact(row)
            items += doc.get("items", [])
            for item in doc.get("items", []):
                source = item.get("source")
                if isinstance(source, dict) and isinstance(source.get("path"), str):
                    files[source["path"]] = source
        names = [re.split(r"[\\/]", path)[-1] for path in files]
        return {"items": len(items), "files": len(files), "names": names[:SHOWN], "kinds": dict(Counter(item.get("kind") for item in items))}

    def index():
        if not (ws.folder / "index").is_dir():
            return {"built": False}
        from .index import open_index
        with open_index(ws) as found:
            sources = list(found.sources())
            generation = found.generation
        status = dict(Counter(source.get("status") for source in sources))
        if status.get("changed") or status.get("missing"):
            _issue(st, "source_changed", "problem", f"{status.get('changed', 0) + status.get('missing', 0)} indexed source(s) changed or are missing.",
                   "Re-scan the sources: cutbridge_index scan.")
        return {"built": True, "sources": len(sources), "status": status, "generation": generation}

    def plans():
        out, bodies, tracks = [], {}, {}
        for row in _current(rows, "edit_plan"):
            if row["doc"] is None:
                out.append({"id": row["id"], "unreadable": True})
                continue
            from . import edit_plan
            runs = edit_plan.executions(ws, row["id"])
            done = {doc["unit"] for _, doc, superseded in runs if not superseded and doc.get("state") == "completed"}
            total = max((doc.get("units", 0) for _, doc, _ in runs), default=None)
            stale = edit_plan.stale(ws, row["doc"])
            for _, doc, superseded in runs:
                bound = doc.get("bindings") if isinstance(doc.get("bindings"), dict) else {}
                if not superseded and doc.get("state") == "completed" and isinstance(bound.get("tracks"), dict):
                    tracks.setdefault(row["id"], {}).update(bound["tracks"])
            bodies[row["id"]] = row["doc"]
            out.append({"id": row["id"], "title": clean(row["doc"].get("title")), "units": {"completed": len(done), "total": total},
                        "started": len(runs), "stale": [{"input": item["input"], "why": clean(item["why"], 160)} for item in stale[:SHOWN]], "stale_total": len(stale),
                        "unresolved": [doc["state"] for _, doc, superseded in runs if not superseded and doc.get("state") in ("submitted", "failed", "interrupted", "unknown")][:SHOWN]})
            if stale:
                _issue(st, "plan_stale", "problem", f"Plan {row['id']} has {len(stale)} stale input(s).",
                       "Validate the plan and store a new version that supersedes it.")
        st["_bodies"], st["_tracks"] = bodies, tracks
        return out

    def budget():
        from . import brief as briefs
        found = briefs.budget(ws)
        exhausted = [kind for kind, row in found["budgets"].items() if row["exhausted"]]
        if exhausted:
            _issue(st, "budget_exhausted", "problem", f"Budget exhausted for {', '.join(exhausted)}: new optional work is refused.",
                   "Ask the person whether to raise the budget.")
        return {kind: {"used": row["used"], "limit": row["limit"], "remaining": row["remaining"]} for kind, row in found["budgets"].items()}

    def protection():
        """The recorded policy and the last bind, amend or release. A live state (violated, unverified) is a VEGAS read: not here."""
        policy = _latest(rows, "protection")
        decision = next(iter(_current(rows, "protection_decision")), None)
        if policy is None and decision is None:
            return None
        body = _intact(policy) if policy else None
        last = _intact(decision) if decision else None
        state = "none" if last is None or last["kind"] == "release" else "enforced" if last["enforcement"] == "enforced" else "advisory"
        return {"state": state, "recorded": "the last decision; a live check is a protection status read", "policy": policy and policy["id"],
                "rate": body and body["rate"], "rules": [{"id": item["id"], "mode": item["mode"], "start": item["start"], "end": item["end"]} for item in (body or {}).get("rules", [])[:SHOWN]],
                "rules_total": len((body or {}).get("rules", [])),
                "last": last and {"id": decision["id"], "kind": last["kind"], "enforcement": last["enforcement"], "generation": last.get("generation"), "by": last["by"]},
                "exceptions_recorded": len(_current(rows, "protection_exception"))}

    def repair():
        runs, proposals, verdicts = _current(rows, "repair_run"), _current(rows, "repair_proposal"), _current(rows, "repair_verdict")
        if not (runs or proposals or verdicts):
            return None
        run = _intact(runs[0]) if runs else None
        return {"proposals": len(proposals), "status": dict(Counter(_intact(row)["status"] for row in proposals)), "verdicts": len(verdicts),
                "run": run and {"key": clean(run["key"], 40), "used": run["used"], "budget": run["budget"], "flat": run["flat"], "stopped": run.get("stop") is not None}}

    def revision():
        snapshots, comparisons = _current(rows, "snapshot"), _current(rows, "comparison")
        if not (snapshots or comparisons):
            return None
        out = {"snapshots": len(snapshots)}
        if snapshots:
            snap = _intact(snapshots[0])
            out["latest_snapshot"] = {"id": snapshots[0]["id"], "key": snap["key"], "revision": snap["project"]["revision"],
                                      "events": snap["counts"]["events"], "unverified": len(snap["unverified"])}
        if comparisons:
            found = _intact(comparisons[0])
            out["comparison"] = {"id": comparisons[0]["id"], "verdict": found["verdict"], "unresolved": len(found.get("unresolved", [])),
                                 "unverified": len(found["unverified"])}
            if found["verdict"] in ("unexpected", "missing"):
                _issue(st, "revision_" + found["verdict"], "problem", f"The last comparison is {found['verdict']}: a change is outside the intended edit.",
                       "Read the comparison with cutbridge_compare before the next edit.")
        return out

    def variants():
        found, adoptions = _current(rows, "variant"), _current(rows, "variant_adoption")
        if not (found or adoptions):
            return None
        out = {"variants": len(found), "sketches": len(_current(rows, "variant_sketch")), "reviews": len(_current(rows, "variant_review"))}
        if adoptions:
            adoption = _intact(adoptions[0])
            out[adoption["decision"]] = {"id": adoptions[0]["id"], "variant": adoption["variant"], "plan": adoption["plan"], "by": adoption["by"]}
        return out

    def reframe():
        found = _current(rows, "reframe")
        if not found:
            return None
        doc = _intact(found[0])
        return {"id": found[0]["id"], "format": (doc.get("format") or {}).get("name"),
                **{key: _short(doc[key]) for key in ("shots", "regions", "choices", "review") if key in doc}}

    def references():
        refs = _current(rows, "reference")
        if not refs:
            return None
        return {"references": len(refs), "analyses": len(_current(rows, "reference_analysis")), "selections": len(_current(rows, "reference_selection")),
                "kits": len(_current(rows, "reference_kit"))}

    def audit():
        row = _latest(rows, "audit")
        if row is None:
            return None
        doc = _intact(row)
        fresh = _freshness(doc.get("target", {}))
        if fresh != "current":
            _issue(st, "audit_" + fresh, "problem", f"The last audit is {fresh} against its file.", "Run cutbridge_quality_check on the current output.")
        return {"id": row["id"], "verdict": doc.get("verdict"), "scope": doc.get("scope"), "findings": len(doc.get("findings", [])),
                "blockers": sum(1 for item in doc.get("findings", []) if item.get("severity") == "blocker"), "freshness": fresh}

    def preferences():
        from . import preferences as memory
        found = memory.library(st["bridge"], ws, None, words=False)
        return {key: len(found[key]) for key in ("applied", "set_aside", "contradictory", "disabled") if isinstance(found.get(key), list)}

    def sample(doc_type, keys):
        def make():
            row = _latest(rows, doc_type)
            if row is None:
                return None
            doc = _intact(row)
            return {"id": row["id"], **{key: _short(doc[key]) for key in keys if key in doc}}
        return make

    st["brief_row"] = _latest(rows, "brief")
    return {"brief": lambda: brief(), "intention": intention, "materials": materials, "index": index, "plans": plans, "budget": budget,
            "protection": protection, "audit": audit, "preferences": preferences,
            "story": sample("story", ("brief", "sequences", "order", "discarded", "unresolved")),
            "selection": sample("selection", ("generation", "candidates", "decisions")),
            "music": sample("music_map", ("start", "end", "audio_stream")),
            "variants": variants, "reframe": reframe, "references": references, "repair": repair, "revision": revision}


def _connector(bridge):
    """(online, heartbeat): the heartbeat file as the connector wrote it, online by the bridge's own bound. One file read, no write."""
    try:
        beat = read_json(bridge.home / "heartbeat.json")
        age = (utc_now() - parse_time(beat["updated_utc"])).total_seconds()
    except (OSError, ValueError, TypeError, KeyError, ToolError):
        return False, {}
    return beat.get("connector") == "VEGAS" and -2 <= age <= 10, beat


def _connector_job(job_id, state):
    return {"job_id": job_id, "state": state, "basis": "connector", "document": None, "plan": None, "unit": None}


def _connector_jobs(bridge):
    """Held and interrupted jobs the connector reports: its heartbeat, and, when it is offline, the requests it had claimed and never
    answered. Reads files only: no request is sent and no expiry is settled, so a job is never resubmitted by looking."""
    online, beat = _connector(bridge)
    found = []
    if online:
        if beat.get("state") == "awaiting_approval" and isinstance(beat.get("job_id"), str):
            found.append(_connector_job(beat["job_id"], "held"))
        for item in beat.get("interrupted_jobs") or []:
            job = item.get("job_id") if isinstance(item, dict) else item
            if isinstance(job, str) and job:
                found.append(_connector_job(job, "interrupted"))
    else:
        processing = bridge.home / "processing"
        for path in (processing.glob("*.json") if processing.is_dir() else []):
            if len(path.stem) == 32 and not (bridge.home / "responses" / f"{path.stem}.json").exists():
                found.append(_connector_job(path.stem, "interrupted"))   # claimed, never answered, connector gone: never replayed
    return found


def _jobs(st, poll):
    """Every execution the workspace knows (the newest of each chain) and every held or interrupted job the heartbeat reports.
    Recorded states; poll asks the mailbox for the live state. A sketch render records no outcome, so it is not listed here."""
    found = []
    for row in st["rows"]:
        doc, info = row["doc"], row["info"]
        if doc is None or info.get("type") != "execution" or "superseded_by" in info:
            continue
        entry = {"job_id": doc.get("job_id"), "state": RECORDED_JOB.get(doc.get("state"), "unknown"), "basis": "recorded", "document": row["id"],
                 "plan": doc.get("plan"), "unit": doc.get("unit")}
        if entry["job_id"] is None and entry["state"] == "pending":   # submitted, yet no job id on record: its outcome cannot be polled
            entry["state"] = "unknown"
            entry["detail"] = "no job id was recorded: read live and the undo list before anything else"
        if entry["state"] == "failed" and str(doc.get("error", "")).startswith("Request expired"):   # the settled expiry, as _poll reads it
            entry["state"] = "expired"
        for key in ("error", "undo"):
            if key in doc:
                entry[key] = clean(doc[key], 240)
        if "readback" in doc:
            entry["readback"] = clean(json.dumps(doc["readback"], ensure_ascii=False, sort_keys=True), 240)
        found.append(entry)
    for live in _connector_jobs(st["bridge"]):
        match = next((entry for entry in found if entry["job_id"] == live["job_id"]), None)
        if match is None:
            found.append(live)
        elif match["state"] in ("pending", "unknown"):
            match.update(state=live["state"], basis="connector")   # the connector's word on a job the workspace recorded as unfinished
    if poll:
        for entry in found:
            if entry["job_id"]:
                _poll(st["bridge"], entry)
    return found


def _poll(bridge, entry):
    try:
        status = bridge.job_status(entry["job_id"])
    except (ToolError, OSError, ValueError, TypeError) as error:  # an unknown job is a ToolError: no request or reply in this mailbox
        entry.update(state="unknown", basis="polled", detail=clean(str(error), 160))
        return
    result = status.get("result") if isinstance(status.get("result"), dict) else {}
    if status.get("connector_state") == "interrupted":
        state = "interrupted"
    elif result.get("awaiting_approval") is True:
        state = "held"
    elif status.get("state") in ("pending", "running"):
        state = "pending"
    elif status.get("state") == "completed":
        state = "completed"
    elif str(status.get("error", "")).startswith("Request expired"):
        state = "expired"
    else:
        state = "failed"
    entry.update(state=state, basis="polled")
    if state in ("failed", "expired", "interrupted"):
        entry["detail"] = clean(status.get("error") or status.get("detail"), 240)


def _state(call, poll=False):
    ws = call.ws
    st = {"ws": ws, "call": call, "bridge": call.bridge, "issues": [], "unavailable": {}, "questions": [], "journal": _journal(ws), "rows": _rows(ws)}
    journal = st["journal"]
    if journal["unreadable"]:
        _issue(st, "journal_unreadable", "blocker", f"Journal entries {journal['unreadable']} are unreadable: an interrupted write or damage.",
               "Run cutbridge_direction verify. Nothing after them is trusted until it is.")
    if journal["gaps"]:
        _issue(st, "journal_gap", "blocker", f"Journal entries {journal['gaps']} are missing.", "Run cutbridge_direction verify.")
    if journal["head"] == "differs":
        _issue(st, "journal_head_differs", "blocker", "The head copy does not match the last journal entry: an edit or truncation is possible.",
               "Run cutbridge_direction verify before any decision.")
    for name, make in _sections(st).items():
        st[name] = _part(st, name, make)
    st["plans"] = st.get("plans") or []
    if st.get("brief_doc") is None:
        st["gates"] = None
    st["jobs"] = _part(st, "jobs", lambda: _jobs(st, poll)) or []
    for job in st["jobs"]:
        if job["state"] == "held":
            _issue(st, "held_export", "problem", f"Job {job['job_id']} waits for the person's Export or Refuse in the CutBridge panel.",
                   "Ask the person; then poll the job. Never resubmit it.")
        elif job["state"] == "interrupted":
            _issue(st, "job_interrupted", "blocker", f"Job {job['job_id']} was interrupted: VEGAS stopped while it ran.", "Ask the person to restart VEGAS; never replay it.")
        elif job["state"] in ("failed", "expired"):
            _issue(st, "job_" + job["state"], "problem", f"Job {job['job_id']} {job['state']}: its steps may be partly applied.",
                   "Read live and the undo list, then store a new plan version. Never replay.")
    st["live_pending"] = any(plan.get("units", {}).get("total") is None or plan["units"]["completed"] < plan["units"]["total"]
                             for plan in st["plans"] if not plan.get("unreadable"))
    return st


def _urgent(st):
    order = {"blocker": 0, "problem": 1, "note": 2}
    issues = sorted(st["issues"], key=lambda item: order[item["severity"]])
    return {"total": len(issues), "first": issues[:SHOWN]}


def _recorded_vegas(st):
    """The project token and revision the workspace last recorded, newest first: an execution (the revision after its batch when one
    was read back, else the revision it started from), a forecast, a snapshot read, or a seal that named a connected project."""
    for row in st["rows"]:
        doc, info = row["doc"], row["info"]
        if info.get("type") == "execution" and doc and doc.get("project_token"):
            return {"project_token": doc["project_token"], "revision": doc.get("revision_after") or doc.get("revision_before"), "source": row["id"]}
        if info.get("type") == "preview" and doc and doc.get("project_token"):
            return {"project_token": doc["project_token"], "revision": doc.get("revision"), "source": row["id"]}
        if info.get("type") == "snapshot" and doc and isinstance(doc.get("project"), dict) and doc["project"].get("token"):
            return {"project_token": doc["project"]["token"], "revision": doc["project"].get("revision"), "source": row["id"]}
        vegas = (info.get("sealed") or {}).get("vegas") or {}
        if vegas.get("state") == "connected" and vegas.get("project_token"):
            return {"project_token": vegas["project_token"], "revision": vegas.get("revision"), "source": row["id"]}
    return None


def _typed(tracks, kind):
    return sorted(track["track_index"] for track in tracks if track.get("type") == kind and not track.get("adjustment"))


def _live(call, st):
    """One guarded read of the open project, compared with what the workspace recorded. The only VEGAS request sent is get_project."""
    bridge = call.bridge
    recorded = _recorded_vegas(st)
    online, _ = _connector(bridge)
    base = {"recorded": recorded, "vegas_requests": []}
    if not online:
        return {**base, "state": "disconnected", "live": None, "execution_authority": "none",
                "detail": "VEGAS is not connected: ask the person to open Tools > Extensions > CutBridge. The recorded state stands; nothing was sent."}
    try:
        receipt = bridge.call("vegas_get_project", {"summary": True})
        base["vegas_requests"] = ["get_project"]
        if receipt.get("state") not in ("completed", "failed"):
            if not receipt.get("job_id"):   # a refused read: VEGAS queued nothing
                return {**base, "state": "unavailable", "live": None, "execution_authority": "none", "detail": clean(receipt.get("error") or "VEGAS did not queue the read.", 240)}
            receipt = bridge.wait(receipt["job_id"], READ_WAIT, 0.1)
    except (ToolError, OSError, ValueError, TypeError, KeyError) as error:
        return {**base, "state": "unavailable", "live": None, "execution_authority": "none",
                "detail": clean(str(error) if isinstance(error, ToolError) else type(error).__name__, 240)}
    result = receipt.get("result") if receipt.get("state") == "completed" else None
    if not isinstance(result, dict):
        return {**base, "state": "unavailable", "live": None, "execution_authority": "none",
                "detail": clean(receipt.get("error") or "VEGAS did not return the project.", 240)}
    tracks = [track for track in (result.get("tracks") or []) if isinstance(track, dict)]
    truncated = result.get("tracks_truncated") is True   # a short list: its order cannot be compared with the bindings
    live = {"project_token": result.get("project_token"), "revision": result.get("revision"), "tracks": len(tracks), "tracks_truncated": truncated}
    if recorded is None:
        state, detail = "unrecorded", "No recorded project token or revision: nothing to continue from. Remap the project first."
    elif live["project_token"] != recorded["project_token"]:
        state, detail = "changed_session", ("A different project token: VEGAS reopened or another project is open. Its event ids are not the recorded ones, even at "
                                            "the same path: read vegas_get_project, then plan and forecast again from what it holds before any edit.")
    elif live["revision"] != recorded["revision"]:
        state, detail = "changed_revision", "The revision moved since the workspace recorded it: earlier execution authority does not carry over."
    elif truncated and st.get("_tracks"):
        state, detail = "unavailable", "VEGAS listed only some tracks, so their order cannot be checked against the bindings. Read again, or check in VEGAS."
    else:
        changed = _track_changes(st, tracks)
        if changed:
            state, detail = "changed_tracks", "Track order differs from the recorded bindings: absolute track indices are stale."
            live["tracks_changed"] = changed
        else:
            state, detail = "verified_continuation", "Same token and revision as the recorded state."
    authority = "none" if state != "verified_continuation" else "a fresh preview with this token and revision, then the person's authorization"
    return {**base, "state": state, "live": live, "execution_authority": authority, "detail": detail}


def _track_changes(st, tracks):
    changed = []
    for plan_id, recorded in st.get("_tracks", {}).items():
        body = st["_bodies"][plan_id]
        for track in body.get("tracks", []):
            if track["key"] not in recorded:
                continue
            kind, order = track["type"], track["order"]
            typed = _typed(tracks, kind)
            now = typed[order] if order < len(typed) else None
            if now != recorded[track["key"]].get("track_index"):
                changed.append({"plan": plan_id, "track": track["key"], "recorded": recorded[track["key"]].get("track_index"), "now": now})
    return changed


def _step(code, why, who, tool=None, arguments=None):
    call = {"tool": tool, "arguments": {"workspace": THIS, **(arguments or {})}} if tool else None
    return {"action": code, "why": why, "who": who, "call": call}


def _next(st):
    """The first eligible step from unmet prerequisites, unresolved jobs first. It names the call and who must act; it sends nothing."""
    jobs = st["jobs"]
    held = [job for job in jobs if job["state"] == "held"]
    interrupted = [job for job in jobs if job["state"] == "interrupted"]
    open_jobs = [job for job in jobs if job["state"] in ("pending", "unknown")]
    failed = [job for job in jobs if job["state"] in ("failed", "expired")]
    budget = st.get("budget") or {}
    brief_row = st.get("brief_row")
    journal_blockers = [issue for issue in st["issues"] if issue["severity"] == "blocker" and issue["code"].startswith("journal_")]
    if journal_blockers:   # nothing after an unreadable, gapped or diverged journal is trusted, so verify comes first
        step = _step("verify_journal", f"Blocker open ({journal_blockers[0]['code']}): verify the workspace before any other step.", "agent",
                     "cutbridge_direction", {"action": "verify"})
    elif held:
        step = _step("held_export", "A render waits for the person's Export or Refuse in the CutBridge panel; nothing renders until then.", "user",
                     "cutbridge_job_status", {"job_id": held[0]["job_id"]})
    elif interrupted:
        job = interrupted[0]
        after = ("cutbridge_edit_plan", {"action": "reconcile", "request": {"execution": job["document"]}}) if job["document"] else (None, None)
        step = _step("interrupted_job", "VEGAS stopped during a job. It is never replayed: the person restarts VEGAS; then reconcile the execution.", "user", *after)
    elif open_jobs and open_jobs[0]["job_id"]:
        job = open_jobs[0]
        if job["state"] == "pending" and job["document"]:   # reconcile records what the job reached; a bare poll would be asked again forever
            step = _step("poll_job", "A submitted job has no recorded end: reconcile it (it polls and records the result). Never resubmit it.", "agent",
                         "cutbridge_edit_plan", {"action": "reconcile", "request": {"execution": job["document"]}})
        else:
            step = _step("poll_job", "A job is pending or unrecorded: poll it. Never resubmit it.", "agent", "cutbridge_job_status", {"job_id": job["job_id"]})
    elif open_jobs:
        step = _step("live_read", "A job has no recorded id: read the project and the undo list before anything else.", "agent",
                     "cutbridge_project_context", {"action": "live"})
    elif failed:
        step = _step("inspect_failed", "A unit failed or expired: read live, then store a new plan version. Failed steps are never replayed.", "agent",
                     "cutbridge_project_context", {"action": "live"})
    elif any(_to_replan(plan) for plan in st["plans"]):
        plan = next(plan for plan in st["plans"] if _to_replan(plan))
        step = _step("replan_stale", "A plan's input changed: validate it, then store a new version that supersedes it.", "agent",
                     "cutbridge_edit_plan", {"action": "validate", "request": {"id": plan["id"]}})
    elif st["questions"]:
        question = st["questions"][0]
        step = _step("answer_question", f"Open brief question ({question['topic']}): {question['question']}", "user")
    elif any(row.get("exhausted") for row in budget.values()):
        step = _step("budget_exhausted", "A budget is used up: optional work is refused until the person raises it.", "user")
    elif "brief" in st["unavailable"]:
        step = _step("brief_unreadable", "The brief cannot be read: inspect it before any decision.", "agent", "cutbridge_direction", {"action": "get", "id": "<brief id>"})
    elif brief_row is None:
        step = _step("draft_brief", "No brief yet: draft one from the person's request.", "agent", "cutbridge_brief",
                     {"action": "draft", "request": {"text": "<the person's request>"}})
    elif "sealed" not in brief_row["info"]:
        step = _step("seal_brief", "The brief has no open questions: seal it.", "agent", "cutbridge_brief",
                     {"action": "seal", "request": {"id": brief_row["id"]}})
    elif st["intention"] is None:
        step = _step("write_intention", "No intention in force: write one from the brief.", "agent", "cutbridge_direction",
                     {"action": "put", "document": {"cutbridge_doc": {"type": "intention", "version": 1}, "stance": "<the stance>"}})
    elif not st["plans"]:
        step = _step("store_plan", "No edit plan yet: store one from a story, with its title and frame size.", "agent", "cutbridge_edit_plan",
                     {"action": "store", "request": {"story": "<story id>", "title": "<title>", "width": "<width in pixels>", "height": "<height in pixels>"}})
    elif st["live_pending"]:   # a protection in force is named here: its status is read in the same live read, advice only
        guard = (st.get("protection") or {}).get("state", "none") != "none"
        step = _step("live_read", "Before any edit: read the project and compare it with the recorded token and revision."
                     + (f" A {st['protection']['state']} protection is recorded: check its status in the same read before any apply." if guard else ""),
                     "agent", "cutbridge_project_context", {"action": "live"})
    else:
        step = _step("none", "Nothing eligible: the workspace shows the recorded edit as complete.", "none")
    return {**step, "pending": [{"topic": item["topic"], "question": item["question"]} for item in st.get("questions", [])[:SHOWN]],
            "protected": st.get("protection"), "basis": "recorded state; nothing was sent"}


def _sections_for_next(st):
    """Adds what the next step and the views read from the sections: exhausted budgets (open questions come from the brief section)."""
    st["budget"] = {kind: {**row, "exhausted": row["limit"] is not None and row["used"] >= row["limit"]} for kind, row in (st.get("budget") or {}).items()}
    return st


def _missing(st):
    """Sections nothing is recorded for, as one text: --summary cuts a list to five entries, and a missing name must never be cut."""
    absent = {"brief": st.get("brief") is None, "intention": st.get("intention") is None, "materials": not (st.get("materials") or {}).get("items"),
              "plans": not st["plans"], "audit": st.get("audit") is None, "protection": st.get("protection") is None}
    names = sorted(name for name, gone in absent.items() if gone and name not in st["unavailable"])
    return f"not recorded: {', '.join(names)}" if names else "none"


def _summary(call, request):
    st = _sections_for_next(_state(call))
    snapshot = st["journal"]["snapshot"]
    return {"workspace": call.ws.id, "snapshot": snapshot, "freshness": "recorded: VEGAS is not read (action live reads it)",
            "recorded_vegas": _recorded_vegas(st), "brief": st.get("brief"), "intention": st.get("intention"), "budget": st.get("budget"), "gates": st.get("gates"),
            "counts": _counts(st), "sources": _sources(st), "plans": st["plans"][:SHOWN],
            "plans_total": len(st["plans"]), "protection": st.get("protection"), "audit": st.get("audit"), "vegas": _vegas_state(st["bridge"]),
            "jobs": {"unresolved": sum(1 for job in st["jobs"] if job["state"] in UNRESOLVED), "held": sum(1 for job in st["jobs"] if job["state"] == "held"),
                     "first": st["jobs"][:3]},
            "urgent": _urgent(st), "pending_decisions": {"total": len(st.get("questions", [])), "first": st.get("questions", [])[:3]},
            "next": _next(st), "missing": _missing(st), "unavailable": st["unavailable"]}


def _counts(st):
    rows = st["rows"]
    return {"documents": len(rows), "live": len([row for row in rows if "superseded_by" not in row["info"]]),
            "by_type": dict(Counter(row["info"].get("type") for row in rows if "superseded_by" not in row["info"])),
            "journal_entries": st["journal"]["snapshot"]["entries"]}


def _sources(st, names=False):
    """Material and index counts. File names are shown only when asked (the technical view), never in a summary or a handoff."""
    materials = st.get("materials")
    if materials is not None and not names:
        materials = {key: value for key, value in materials.items() if key != "names"}
    return {"materials": materials, "index": st.get("index")}


def _vegas_state(bridge):
    """Online and the heartbeat's state, read from its file: no VEGAS request and no write."""
    online, beat = _connector(bridge)
    return {"online": online, "state": beat.get("state") if online else None}


def _editorial(call, request):
    st = _sections_for_next(_state(call))
    return {"workspace": call.ws.id, "snapshot": st["journal"]["snapshot"], "brief": st.get("brief"), "intention": st.get("intention"),
            "gates": st.get("gates"), "story": st.get("story"), "selection": st.get("selection"), "music": st.get("music"),
            "variants": st.get("variants"), "reframe": st.get("reframe"), "references": st.get("references"),
            "preferences": st.get("preferences"), "budget": st.get("budget"),
            "next": "Full decisions and their evidence: cutbridge_direction get with the id, and cutbridge_memory library.",
            "unavailable": st["unavailable"]}


def _technical(call, request):
    st = _sections_for_next(_state(call))
    return {"workspace": call.ws.id, "snapshot": st["journal"]["snapshot"], "journal": {"head": st["journal"]["head"],
                                                                                        "gaps": st["journal"]["gaps"], "unreadable": st["journal"]["unreadable"]},
            "sources": _sources(st, names=True), "plans": st["plans"], "jobs": st["jobs"][:SHOWN],
            "protection": st.get("protection"), "audit": st.get("audit"), "repair": st.get("repair"), "revision": st.get("revision"),
            "unavailable": st["unavailable"]}


def _pending(call, request):
    st = _sections_for_next(_state(call))
    return {"workspace": call.ws.id, "snapshot": st["journal"]["snapshot"], "decisions": st.get("questions", []),
            "gates": st.get("gates"), "jobs": [job for job in st["jobs"] if job["state"] in UNRESOLVED],
            "urgent": _urgent(st), "next": _next(st), "unavailable": st["unavailable"]}


def _full(call, request):
    ws = call.ws
    snapshot = _journal(ws)["snapshot"]
    wanted = request.get("type")
    rows = []
    for row in _rows(ws):
        info, doc = row["info"], row["doc"]
        if wanted not in (None, info.get("type")):
            continue
        label = (doc or {}).get("request") or (doc or {}).get("stance") or (doc or {}).get("title") or (doc or {}).get("name")
        rows.append({"id": row["id"], "type": info.get("type"), "seq": info.get("seq"), "label": clean(label, 80),
                     **({"superseded_by": info["superseded_by"]} if "superseded_by" in info else {}), **({"sealed": True} if "sealed" in info else {}),
                     **({"unreadable": True} if doc is None else {})})
    if wanted in (None, "journal"):
        for entry in ws.entries():
            rows.append({"journal": entry.get("seq"), "kind": entry.get("kind"), "refs": (entry.get("refs") or [])[:4]})
    return call.page("rows", rows, f"{snapshot['id']}:{wanted or ''}")   # a cursor made for another type or snapshot is refused


def _live_action(call, request):
    st = _sections_for_next(_state(call))
    return {"workspace": call.ws.id, "snapshot": st["journal"]["snapshot"], **_live(call, st)}


def _jobs_action(call, request):
    st = _sections_for_next(_state(call))
    jobs = _jobs(st, request.get("poll", False))
    renders = sum(1 for row in st["rows"] if row["info"].get("type") == "sketch" and row["doc"] and row["doc"].get("render_job"))
    return {"workspace": call.ws.id, "jobs": jobs, "resubmitted": 0, "poll": bool(request.get("poll", False)),
            "unresolved": sum(1 for job in jobs if job["state"] in UNRESOLVED), "renders": {"recorded": renders, "outcome": "not recorded: poll a render by its job id"},
            "next": "Poll only: a job is never resubmitted. Failed or expired steps need a new plan version after a live read."}


def _next_action(call, request):
    st = _sections_for_next(_state(call, request.get("poll", False)))
    return _next(st)


def _answers(call, request):
    """Records each accepted panel answer once as a panel_answer document, routes it to its owner, and refuses what it cannot route.
    "Later" is only listed: the decision stays open, so nothing is recorded."""
    from . import panel
    found = panel.decisions(call.bridge, call.ws)
    done, refused, routed = panel.recorded(call.ws), list(found["refused"]), []
    for item in found["accepted"]:
        settled = done.get((item["id"], item["proposal"]))
        if settled:
            refused.append({"file": f"{item['id']}.json", "reason": f"already recorded as {settled}: nothing changed"})
            continue
        if item["answer"] == "defer":
            routed.append({"decision": item["id"], "answer": "defer", "routed": "none", "why": "later: the decision stays open"})
            continue
        try:
            result = panel.route(call, item)
        except ToolError as error:
            refused.append({"file": f"{item['id']}.json", "reason": clean(str(error), 240)})
            continue
        written = call.put("panel_answer", {"decision": item["id"], "kind": item["kind"], "target": item["target"], "proposal": item["proposal"],
                                            "answer": item["answer"], "state": item["state"], "utc": item["utc"], "by": "user"})
        routed.append({"decision": item["id"], "answer": item["answer"], "recorded": written["id"], **result})
    return {"workspace": call.ws.id, "state": found["state"], "accepted": [{key: item[key] for key in ("id", "kind", "target", "answer", "utc")} for item in found["accepted"]],
            "routed": routed, "refused": refused[:panel.MAX_DECISIONS], **({"not_read": found["not_read"]} if "not_read" in found else {}),
            "next": "A plan unit or repair is approved only as its cited answer: edit_plan apply or repair apply still check the preview and the revision."}



def _applied(plan):
    units = plan.get("units") or {}
    return bool(units.get("total")) and units.get("completed") == units["total"]


def _to_replan(plan):
    """A stale input matters while something of the plan is still to run: what is applied stays on the timeline as it was made."""
    return bool(plan.get("stale")) and not _applied(plan)


def _handoff(call, request):
    st = _sections_for_next(_state(call))
    ws = call.ws
    decisions = [{"kind": entry.get("kind"), "text": clean(entry.get("text"), 240), "seq": entry.get("seq")} for entry in ws.entries()
                 if entry.get("kind") in ("decision", "checkpoint", "stop", "doubt")]
    brief = st.get("brief")
    docs = ws.index()
    stale = {}   # a current document an amendment made stale: named with its journal number (its seal, else its put)
    for entry in ws.entries():
        for doc_id in entry.get("stale", []) if entry.get("kind") == "revision" else []:
            info = docs.get(doc_id)
            if info and "superseded_by" not in info:
                stale[doc_id] = {"id": doc_id, "type": info.get("type"), "journal": info.get("sealed", {}).get("seq", info.get("seq")),
                                 "amended_at": entry["seq"], "changed": entry.get("changed")}
    return {"kind": "cutbridge_handoff", "version": 1, "workspace": ws.id, "snapshot": st["journal"]["snapshot"], "stale_documents": list(stale.values()),
            "brief": brief and {**{key: brief[key] for key in ("id", "request", "sealed", "deliveries")}, "mode_set": brief["mode_set"],
                                **({"mode": brief["mode"]} if brief["mode_set"] else {}),   # an unset mode is not the person's choice
                                "requirements": st.get("requirements", [])[:12], "requirements_total": len(st.get("requirements", []))},
            "intention": st.get("intention"), "decisions": {"total": len(decisions), "recent": decisions[-20:]},
            "sources": _sources(st)["materials"], "plans": [{**{key: plan.get(key) for key in ("id", "title", "units")}, **({"unreadable": True} if plan.get("unreadable") else {
                                                "state": "applied" if _applied(plan) else "started" if plan.get("started") else "not started",
                                                **({"stale": plan["stale"][:2]} if plan.get("stale") else {})})} for plan in st["plans"]],
            "jobs": [{"job_id": job["job_id"], "state": job["state"], "unit": job.get("unit")} for job in st["jobs"] if job["state"] in UNRESOLVED],
            "audit": st.get("audit") and {key: st["audit"][key] for key in ("verdict", "scope", "freshness")},
            "budget": st.get("budget"), "protection": st.get("protection"), "pending": [item["topic"] for item in st.get("questions", [])],
            "next": _next(st),
            "media": {"inherited": False, "rule": "The receiving session evaluates its own media permission with bridge.media_transfer(); this handoff grants none."},
            "live": "Not verified here: the receiver reads action live before any write, and never resumes an unresolved job.",
            "excluded": list(EXCLUDED)}


OBJECT = obj({})
ACTIONS = {
    "summary": Action(_summary, OBJECT, "Digest of the workspace: brief, intention, budget, counts, sources, plans, protections, audit, urgent issues and the next eligible step. Recorded state only.",
                      example={}, conditions=("Reads the journal and documents only: VEGAS is not read and no file is written.",)),
    "editorial": Action(_editorial, OBJECT, "The creative state: brief with its open questions, intention, gates, story, selection, music map, variants, references, reframe and memory applied to it.", example={}),
    "technical": Action(_technical, OBJECT, "The edit state: journal health, sources and index, plans with units and staleness, executions, protection, last audit, repairs and revision.", example={}),
    "pending": Action(_pending, OBJECT, "Pending human decisions, unresolved jobs and urgent issues, with the next eligible step.", example={}),
    "full": Action(_full, obj({"type": {"type": "string", "pattern": "^[a-z_]{1,40}$"}}), "Every document and journal entry, one row each, paged: id, type, label and state, for offline reading by id.",
                   access="read", example={"type": "brief"}, pages="rows", conditions=("Use the type field, or journal, to read one kind of row.",)),
    "live": Action(_live_action, OBJECT, "Compare the recorded state with one guarded read of the open project: session, revision, track order, or verified continuation.",
                   access="vegas_read", example={},
                   conditions=("One get_project read is the only VEGAS request: zero edits. A disconnected VEGAS is reported, not waited for.",)),
    "jobs": Action(_jobs_action, obj({"poll": BOOL}), "Every execution the workspace knows, and the held or interrupted jobs the connector reports: recorded state, or the live state with poll true.",
                   example={"poll": False}, conditions=("Poll reads the mailbox only; a job is never resubmitted.",)),
    "handoff": Action(_handoff, OBJECT, "A portable, redacted digest for another model: ids, decisions, next step. No paths, credentials, conversations, media or permissions.",
                      example={}, conditions=("Media permission is not inherited: the receiver evaluates it again.",)),
    "next": Action(_next_action, obj({"poll": BOOL}), "The next eligible step, computed from unmet prerequisites, unresolved jobs, stale inputs, budget, protections and human decisions. Sends nothing.",
                   example={"poll": False}, conditions=("With poll true a held render is shown; otherwise only the recorded state is read.",)),
    "answers": Action(_answers, OBJECT, "Record the review panel's accepted answers once and route each to its owner; refuse the others with the reason.",
                      access="store", example={},
                      conditions=("A question takes its proposed default only when the person accepted it; a plan unit or repair is only approved as its cited answer. No edit or render starts.",)),
}
