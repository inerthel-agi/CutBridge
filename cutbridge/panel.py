"""The VEGAS review panel's read model and decisions (1.5.0, lots N1 and N3 to N9).

publish() writes <home>/panel/state.json: a versioned, bounded snapshot of one workspace that the connector reads off its UI thread.
Its `views` hold the rows the six panel views draw, so the connector needs no logic of its own. editorial.call publishes after a change
to a workspace (best effort). Nothing here launches work, sends a VEGAS request or writes a workspace file other than through a
module's own action.

Decisions run the other way: the connector writes a person's typed answer to <home>/panel/decisions/<id>.json while a live owner and
the matching project exist; decisions() reads them and accepts only an answer to a decision the current snapshot still asks, for the
same workspace and project revision and the same state digest (the digest of what the person was shown). route() applies an accepted
answer through the owning module's action; a plan unit or a repair is only recorded as the approval an agent cites.
"""

import copy
import hashlib
import json
import os
import re
import time
from collections import Counter, defaultdict
from fractions import Fraction
from pathlib import Path

from .bridge import parse_time, read_json, timestamp, utc_now, write_json
from .context import clean
from .schemas import ToolError

VERSION = 1
MAX_BYTES = 256 * 1024                # the connector refuses a larger state.json
QUESTIONS, ACTIVITY, MAX_DECISIONS, SHOWN = 8, 20, 64, 5
PICKS, VIEW_ROWS, SHORTLIST, FINDINGS = 3, 200, 20, 10
WANTED = {"question": QUESTIONS, "pick": PICKS, "plan_unit": 6, "repair": 6}   # each kind keeps its own cap; the count left out is published
STALL_SECONDS = 120                   # an analysis job whose response file has not changed for this long is shown as stalled
ANSWERS = ("accept", "refuse", "defer")
DECISION_FIELDS = {"id", "workspace", "proposal", "revision", "state", "answer", "utc"}
DECISION_ID = re.compile(r"^dec_[0-9a-f]{12}$")
DECISION_FILE = re.compile(r"^(dec_[0-9a-f]{12})(\.[2-9])?\.json$")   # the first answer is <id>.json; a refused one is re-answered as <id>.2.json .. .9.json
MAX_REFUSALS = 8                      # refused answers to decisions still asked, published so the panel shows the reason
REVISION = re.compile(r"^[0-9a-f]{16}$")
STATE_DIGEST = re.compile(r"^[0-9a-f]{64}$")
STATE_DIGEST_KEYS = ("workspace", "project", "direction", "next", "questions", "decisions_wanted")   # what a person answers; not times or counts
MAX_DECISION_BYTES = 2048
FUTURE_SECONDS = 5                    # a decision written by a clock this far ahead is malformed
SESSION_STALE = 120                   # an MCP client record not rewritten for this long is stale (the presence heartbeat rewrites it every 5 s)
CLI_RECENT = 3600                     # a journal entry the CLI wrote this long ago or less is shown as recent activity
SHORTLIST_ROWS = 100                  # the shortlist kept in the snapshot: the connector pages through it SHORTLIST rows at a time
MAX_CLIENTS = 16                      # session files read, newest first
CHAT_ONLY = ("rights", "irreversible")  # a default is no answer to these: only the person's own words close them
DEFAULT_NONE = "no default"           # clean text of a question that has no proposed default (brief.DEFAULT)
TONE = {"blocker": "bad", "problem": "attention", "note": "neutral"}
FRESH_TONE = {"current": "good", "changed": "attention", "missing": "bad"}
STATE_TONE = {"completed": "good", "ready": "neutral", "submitted": "attention", "pending": "attention", "failed": "bad", "refused": "bad",
              "interrupted": "bad", "unknown": "bad", "blocked": "bad", "provisional": "attention", "held": "attention"}
REPAIR_TONE = {"ready": "good", "review": "attention", "ambiguous": "attention", "unresolved": "attention", "blocked": "bad", "refused": "bad"}
SERVER_FIELDS = ("id", "workspace", "created_utc", "author", "media_transfer")


def _text(value, limit=200):
    """A string from a document, redacted and bounded for the panel; None when the document holds no text."""
    return clean(value, limit) if isinstance(value, str) and value.strip() else None


def _txt(value, limit):
    """Any value as panel text: redacted, never longer than `limit` characters."""
    text = clean(str(value), limit)
    return text if len(text) <= limit else text[:limit]


def _digest(*parts):
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


def state_digest(state):
    """Digest of the answerable part of a snapshot: a publication time, generation or activity row does not change it."""
    return _digest(json.dumps({key: state.get(key) for key in STATE_DIGEST_KEYS}, sort_keys=True, ensure_ascii=False, separators=(",", ":")))


def _recorded_project(digest):
    """(token, revision) of the project as the workspace last recorded it, by the handoff's own rule (context._recorded_vegas); (None, None) without one."""
    found = digest.get("recorded_vegas") or {}
    revision = found.get("revision")
    return found.get("project_token"), revision if isinstance(revision, str) and REVISION.fullmatch(revision) else None


def _questions(rows, workspace_id):
    """Open questions as typed decisions: each carries the decision id the panel answers with. An equal question is listed once.

    A question a click cannot settle (rights, irreversible work, no proposed default) has no options: it is shown, and answered in chat."""
    found, seen = [], set()
    for item in rows:
        question = _text(item.get("question"), 300) or _text(item.get("topic"), 120)
        if question is None:
            continue
        topic = _text(item.get("topic"), 120) or question
        decision = "dec_" + _digest(workspace_id, topic, question)[:12]   # two questions on one topic get two ids
        if decision in seen:
            continue
        seen.add(decision)
        found.append({"id": decision, "kind": "question", "target": topic, "question": question, "proposal": _digest(question, str(item.get("default")))[:16],
                      "default": _text(item.get("default"), 200), "origin": "agent",
                      "options": list(ANSWERS) if item.get("default") and item.get("effect") not in CHAT_ONLY else []})
    return found


def _open_questions(call):
    """The brief's open questions with their proposed default (brief.py's own list), or [] without a brief."""
    from . import brief as briefs
    if call.latest("brief")[0] is None:
        return []
    found = briefs.ACTIONS["questions"].run(call, {})
    rows = []
    for group in found["questions"]:
        for item in group["questions"]:
            value = (item.get("default") or {}).get("value")
            rows.append({"topic": item["topic"], "question": item["question"], "effect": group["effect"],
                         "default": None if value is None or str(value).startswith(DEFAULT_NONE) else str(value)})
    return rows


def _picks(call, workspace_id):
    from . import highlights
    if call.latest("selection")[1] is None:   # no ranking yet: there is nothing to pick, and that is not an unavailable section
        return []
    out = []
    for row in highlights._shortlist(call, {"count": SHORTLIST})["picks"][:PICKS]:
        out.append({"id": "dec_" + _digest(workspace_id, "pick", row["id"])[:12], "kind": "pick", "target": row["id"],
                    "question": f"Keep this pick ({row['start']:.2f}-{row['end']:.2f} s)?", "proposal": _digest(row["id"], str(row["start"]), str(row["end"]))[:16],
                    "origin": "measured", "options": list(ANSWERS)})
    return out


def _plan_units(call, workspace_id):
    """Units whose latest preview is ready or partial and that nothing has executed: each waits for the person's approval."""
    from . import edit_plan
    ws, out = call.ws, []
    docs = ws.index()
    previews = {}
    for doc_id, info in sorted(docs.items(), key=lambda pair: -(pair[1].get("seq") or 0)):
        if info.get("type") != "preview":
            continue
        doc, modified = ws.read(doc_id, info)
        if doc is not None and not modified:
            previews.setdefault((edit_plan._lineage(ws, doc["plan"]), doc["unit"]), (doc_id, doc))
    for plan_id, body in _current_plans(ws):
        root = edit_plan._lineage(ws, plan_id)
        units = edit_plan._lineage_units(ws, root, body)
        for row in edit_plan._states(ws, root, units):
            hit = previews.get((root, row["index"]))
            if row["state"] != "ready" or hit is None or hit[1]["verdict"] not in ("ready", "partial"):
                continue
            target = f"{root}#{row['index']}"
            out.append({"id": "dec_" + _digest(workspace_id, "plan_unit", target)[:12], "kind": "plan_unit", "target": target,
                        "question": _txt(f"Apply unit {row['index']} of plan {body.get('title') or root}? Preview {hit[1]['verdict']}, {len(units[row['index']]['steps'])} steps", 300),
                        "proposal": _digest(hit[0], hit[1]["steps_sha256"])[:16], "origin": "measured", "options": list(ANSWERS)})
    return out


def _repairs(call, workspace_id):
    ws, out = call.ws, []
    for doc_id, info in sorted(ws.index().items(), key=lambda pair: -(pair[1].get("seq") or 0)):
        if info.get("type") != "repair_proposal" or "superseded_by" in info:
            continue
        doc, modified = ws.read(doc_id, info)
        if doc is None or modified or doc.get("status") != "ready":
            continue
        out.append({"id": "dec_" + _digest(workspace_id, "repair", doc_id)[:12], "kind": "repair", "target": doc_id,
                    "question": _txt(f"Apply repair {doc.get('code')} ({doc.get('class')})?", 300), "proposal": str(doc.get("digest"))[:16],
                    "origin": "measured", "options": list(ANSWERS)})
    return out


def _current_plans(ws):
    """(id, body) of every plan version nothing supersedes, newest first and intact."""
    found = []
    for doc_id, info in sorted(ws.index().items(), key=lambda pair: -(pair[1].get("seq") or 0)):
        if info.get("type") == "edit_plan" and "superseded_by" not in info:
            doc, modified = ws.read(doc_id, info)
            if doc is not None and not modified:
                found.append((doc_id, doc))
    return found


def _recorded(call):
    """context's summary: journal and documents only, no VEGAS read, no file written. A failure is kept as {error}, never a default."""
    from . import context
    try:
        return context.ACTIONS["summary"].run(call, {})
    except (OSError, ValueError) as error:
        return {"error": clean(str(error), 160)}


def _asked(call, workspace_id, unavailable):
    """Every open question of the brief, those for the chat included."""
    try:
        return _questions(_open_questions(call), workspace_id)
    except Exception as error:  # a brief that cannot be read is named, not hidden
        unavailable["questions"] = f"{type(error).__name__}: {_txt(error, 160)}"
        return []


def _wanted(call, workspace_id, unavailable, asked=(), settled=()):
    """Every decision a click can settle now: the questions of `asked` that have options, picks, previewed plan units and ready repairs.
    One already answered (`settled`, from recorded) is not asked again; a new proposal for the same target is.

    Returns (kept, left_out): each kind keeps its own WANTED cap, and left_out counts what each cap dropped."""
    out = [item for item in asked if item["options"]]
    ws = call.ws
    for name, make, needs in (("picks", lambda: _picks(call, workspace_id), (ws.folder / "index").is_dir()),
                              ("plan_units", lambda: _plan_units(call, workspace_id), True), ("repairs", lambda: _repairs(call, workspace_id), True)):
        if not needs:
            continue
        try:
            out += make()
        except Exception as error:  # the other kinds still count
            unavailable[name] = f"{type(error).__name__}: {_txt(error, 160)}"
    kept, left_out = [], {}
    for kind, cap in WANTED.items():
        rows = [item for item in out if item["kind"] == kind and (item["id"], item["proposal"]) not in settled]
        kept += rows[:cap]
        if len(rows) > cap:
            left_out[kind] = len(rows) - cap
    return kept, left_out


class _Memo:
    """A workspace whose journal index and entries are read once per snapshot: every section asks for them, and each read lists the journal."""

    def __init__(self, ws):
        self._ws, self._index, self._entries = ws, None, None

    def index(self):
        if self._index is None:
            self._index = self._ws.index()
        return self._index

    def entries(self):
        if self._entries is None:
            self._entries = self._ws.entries()
        return self._entries

    def __getattr__(self, name):
        return getattr(self._ws, name)


def snapshot(call):
    """The read model of the call's workspace (see the module docstring). Reads only: no document is written.

    A section whose recorded source cannot be read says so ("unknown"); it is never shown as absent or safe.
    """
    call = copy.copy(call)              # the caller's call keeps its own workspace; this snapshot reads through one memo
    call._ws = _Memo(call.ws)
    ws = call.ws
    docs = ws.index()
    entries = ws.entries()
    _, brief = call.latest("brief")
    brief = brief if isinstance(brief, dict) else {}
    digest = _recorded(call)
    token, revision = _recorded_project(digest)
    counts = {}
    for info in docs.values():
        counts[info.get("type") or "unknown"] = counts.get(info.get("type") or "unknown", 0) + 1
    author = call.author if isinstance(call.author, dict) else {}
    ok = "error" not in digest
    unavailable = digest.get("unavailable") if ok and isinstance(digest.get("unavailable"), dict) else ({} if ok else {"summary": digest["error"]})
    unavailable = dict(unavailable)
    asked = _asked(call, ws.id, unavailable)
    wanted, left_out = _wanted(call, ws.id, unavailable, asked, recorded(ws))
    state = {
        "v": VERSION,
        "generation": entries[-1]["seq"] if entries else 0,
        "workspace": {"id": ws.id, "name": _text(ws.folder.name, 120) or ""},
        "project": {"token": token, "revision": revision},
        "published_utc": timestamp(utc_now()),
        "owner": {"pid": os.getpid(), "kind": "cli" if author.get("agent") == "cli" else "mcp"},
        "digest": "ok" if ok else "unavailable",
        "unavailable": {str(name)[:40]: _text(text, 160) for name, text in list(unavailable.items())[:16]},
        "overview": {"title": _text(brief.get("title"), 160), "documents": dict(sorted(counts.items())[:16]), "journal_entries": len(entries),
                     "urgent": _urgent_view(digest.get("urgent") if ok else None)},
        "media": _media_view(ws, digest.get("sources") if ok and isinstance(digest.get("sources"), dict) else None),
        "sessions": _sessions_view(call.bridge.home, entries),
        "shortlist": {"size": SHORTLIST, "total": 0, "rows": []},   # _media fills it: the connector pages through the rows
        "offline": None,                                              # _media fills it: sources missing or changed on disk; None until read
        "direction": {"mode": _text(brief.get("mode"), 40), "request": _text(brief.get("request"), 600), "source": "user"} if brief else {"state": "absent"},
        "plan": _plan_view(digest),
        "review": _review_view(digest),
        "jobs": _jobs_view(digest),
        "protection": _protection_view(digest),
        "activity": [{"seq": entry["seq"], "kind": _text(entry.get("kind"), 40), "utc": _text(entry.get("utc"), 40)} for entry in entries[-ACTIVITY:]],
        "next": _next_view(digest),
        "questions": asked[:SHOWN * 4],
        "decisions_wanted": wanted,
        "left_out": left_out,                                        # per kind: decisions the caps dropped (the panel shows the count)
    }
    state["views"] = _views(call, digest, state)
    state["state_digest"] = state_digest(state)
    return state


def _urgent_view(urgent):
    if urgent is None:
        return None
    return {"total": urgent.get("total"), "first": [{"severity": item.get("severity"), "message": _text(item.get("message"), 200)}
                                                    for item in (urgent.get("first") or [])[:SHOWN] if isinstance(item, dict)]}


def _media_view(ws, sources):
    state = "present" if (ws.folder / "index").is_dir() else "absent"
    if sources is None:
        return {"state": state, "materials": None, "index": None}
    materials, index = sources.get("materials") or {}, sources.get("index") or {}
    return {"state": state, "materials": {key: materials.get(key) for key in ("items", "files")} if materials else None,
            "index": {key: index.get(key) for key in ("built", "sources", "status")} if index else None}


def _plan_view(digest):
    if "error" in digest:
        return {"state": "unknown"}
    plans = digest.get("plans") or []
    if not plans:
        return {"state": "absent"}
    return {"state": "present", "count": digest.get("plans_total", len(plans)),
            "first": [{"id": plan.get("id"), "title": _text(plan.get("title"), 160), "units": plan.get("units"), "stale": len(plan.get("stale") or [])}
                      for plan in plans[:SHOWN] if isinstance(plan, dict)]}


def _review_view(digest):
    if "error" in digest:
        return {"state": "unknown"}
    audit = digest.get("audit")
    if not isinstance(audit, dict):
        return {"state": "absent"}
    return {"state": "present", "id": audit.get("id"), "verdict": _text(audit.get("verdict"), 40), "scope": _text(audit.get("scope"), 40),
            "findings": audit.get("findings"), "blockers": audit.get("blockers"), "freshness": audit.get("freshness")}


def _jobs_view(digest):
    if "error" in digest or not isinstance(digest.get("jobs"), dict):
        return {"state": "unknown"}
    jobs = digest["jobs"]
    return {"state": "present", "unresolved": jobs.get("unresolved"),
            "first": [{"job_id": job.get("job_id"), "state": job.get("state"), "unit": job.get("unit")} for job in jobs.get("first") or [] if isinstance(job, dict)]}


def _protection_view(digest):
    if "error" in digest:
        return {"state": "unknown"}
    found = digest.get("protection")
    if not isinstance(found, dict):
        return {"state": "absent"}
    return {"state": _text(found.get("state"), 40) or "unknown", "rules": found.get("rules") if isinstance(found.get("rules"), int) else None}


def _next_view(digest):
    if "error" in digest:
        return {"who": "none", "action": "The recorded state could not be read: nothing is shown as safe.", "why": "unknown"}
    step = digest.get("next") if isinstance(digest.get("next"), dict) else {}
    return {"who": _text(step.get("who"), 16) or "none", "action": _text(step.get("why"), 240) or "No step.", "why": _text(step.get("action"), 40) or "none"}


def _seconds_since(utc):
    """Seconds since a UTC text (never negative), or None when the text is not a time."""
    try:
        return max(0.0, (utc_now() - parse_time(utc)).total_seconds())
    except (TypeError, ValueError):
        return None


def _sessions_view(home, entries):
    """MCP clients from <home>/sessions (a live server rewrites its record every 5 s) and the newest CLI journal entry.
    A record not rewritten for SESSION_STALE seconds is shown as stale: a client that vanished is never called connected."""
    folder, clients = home / "sessions", []
    if folder.is_dir():
        paths = []
        for path in folder.glob("*.json"):
            try:
                paths.append((path.stat().st_mtime, path))
            except OSError:
                continue
        for _mtime, path in sorted(paths, key=lambda pair: pair[0], reverse=True)[:MAX_CLIENTS]:
            try:
                item = read_json(path)
            except (OSError, ValueError, TypeError):
                continue
            if not isinstance(item, dict):
                continue
            age = _seconds_since(item.get("updated_utc"))
            fresh = age is not None and age <= SESSION_STALE
            clients.append({"name": _text(item.get("client_name"), 80) or "MCP client", "state": _text(item.get("state"), 24) or "unknown",
                            "fresh": fresh, "age": None if age is None else round(age), "model": _text(item.get("model"), 80),
                            "model_source": _text(item.get("model_source"), 24) or "not_reported"})
    cli = next((entry for entry in reversed(entries) if isinstance(entry.get("author"), dict) and entry["author"].get("agent") == "cli"), None)
    age = _seconds_since(cli.get("utc")) if cli else None
    return {"clients": clients, "cli": None if cli is None else {"utc": _text(cli.get("utc"), 40), "kind": _text(cli.get("kind"), 40),
                                                                  "recent": age is not None and age <= CLI_RECENT}}


def _queued(home):
    """VEGAS jobs waiting in requests/ or running in processing/: (job id, action, state, created utc, elapsed seconds), newest first."""
    found = []
    for directory, state in (("requests", "pending"), ("processing", "running")):
        folder = home / directory
        if not folder.is_dir():
            continue
        for path in folder.glob("*.json"):
            if len(path.stem) != 32:
                continue
            try:
                item = read_json(path)
            except (OSError, ValueError, TypeError):
                continue
            if not isinstance(item, dict) or item.get("id") != path.stem:
                continue
            created = item.get("created_utc")
            # past its time limit: settling, not waiting for a connector that may never take it
            shown = "expired" if state == "pending" and ((folder / f"{path.stem}.expired").exists() or _expired(item)) else state
            found.append({"job_id": path.stem, "action": _text(item.get("action"), 40) or "job", "state": shown, "created": _text(created, 40),
                          "elapsed": None if _seconds_since(created) is None else round(_seconds_since(created))})
    return sorted(found, key=lambda job: job["created"] or "", reverse=True)[:10]


# --- the six views: rows only; every builder gets the same call, the recorded summary and the snapshot so far -------------------

def _row(text, detail=None, tag=None, tone=None, open=None, revision=None):
    row = {"k": "row", "text": _txt(text, 400)}
    if detail is not None:
        row["detail"] = _txt(detail, 400)
    if tag:
        row["tag"] = _txt(tag, 24)
    if tone:
        row["tone"] = tone
    if open:
        row["open"] = str(open)   # an absolute local path, checked by the caller; never redacted
    if revision is not None:
        row["revision"] = _txt(revision, 64)   # a preview's forecast revision: the connector shows it stale unless the live one is the same
    return row


def _head(text):
    return {"k": "head", "text": _txt(text, 400)}


def _secs(frames, rate):
    """Seconds of a frame count at a rate text ("30000/1001"): exact, then a float for people."""
    return float(Fraction(frames) / Fraction(rate))


def _overview(call, digest, state):
    if "error" in digest:
        return [_row("Recorded state could not be read", detail=digest["error"], tag="unknown", tone="bad")]
    rows = [_head("Editor")]
    vegas = digest.get("vegas") or {}
    if vegas.get("online"):
        rows.append(_row("VEGAS was connected when this was published", detail=f"connector state then: {vegas.get('state') or 'not reported'}; the live row above is current",
                         tag="at publish", tone="neutral"))
    else:
        rows.append(_row("VEGAS was disconnected when this was published: nothing here is live", detail="Ask the person to open Tools > Extensions > CutBridge.",
                         tag="at publish", tone="attention"))
    rows.append(_head("MCP clients and CLI activity"))
    sessions = state["sessions"]
    for client in sessions["clients"][:SHOWN]:
        tag = client["state"] if client["fresh"] else "stale"
        tone = "good" if tag == "connected" else "attention" if tag == "stale" else "neutral"
        rows.append(_row(client["name"], detail=f"{tag}; last update {client['age'] if client['age'] is not None else 'unknown'} s ago; "
                                                 f"model {client['model'] or 'not reported'} ({client['model_source']})", tag=tag, tone=tone))
    if not sessions["clients"]:
        rows.append(_row("No MCP client seen", tag="absent"))
    if sum(1 for client in sessions["clients"] if client["fresh"] and client["state"] != "disconnected") > 1:
        rows.append(_row("Several clients share one editor: VEGAS still runs one job at a time", tag="shared", tone="neutral"))
    cli = sessions["cli"]
    if cli is None:
        rows.append(_row("No CLI activity recorded", tag="absent"))
    else:
        rows.append(_row(f"CLI: last journal entry {cli['utc']} ({cli['kind']})", tag="recent" if cli["recent"] else "earlier", tone="neutral"))
    rows.append(_head("Project and presence"))
    project = state["project"]
    if project["revision"]:
        rows.append(_row(f"Recorded revision {project['revision']}", detail=f"project {(project['token'] or 'token not recorded')[:8]}", tag="recorded"))
    else:
        rows.append(_row("No project revision recorded", tag="absent"))
    rows.append(_row(f"Last written by the {state['owner']['kind']} client", tag="recorded"))
    jobs = (digest.get("jobs") or {}).get("unresolved") or 0
    rows.append(_row(f"Unresolved jobs: {jobs}", detail="One VEGAS job at a time: other clients wait for it.", tag="jobs", tone="attention" if jobs else "neutral"))
    rows.append(_head("Freshness"))
    plans = digest.get("plans") or []
    total = digest.get("plans_total", len(plans))
    stale = sum(1 for plan in plans if plan.get("stale_total"))
    if not total:
        rows.append(_row("No edit plan recorded", tag="absent"))
    elif stale:
        rows.append(_row(f"{total} plan(s) recorded; {stale} of the first {min(total, SHOWN)} with stale inputs", tag="stale", tone="attention"))
    else:
        rows.append(_row(f"{total} plan(s) recorded; inputs current", tag="current", tone="good"))
    audit = digest.get("audit")
    if not isinstance(audit, dict):
        rows.append(_row("No audit recorded", tag="absent"))
    else:
        rows.append(_row(f"Last audit: {audit.get('verdict')}", detail=f"{audit.get('findings')} finding(s), {audit.get('blockers')} blocker(s)",
                         tag=audit.get("freshness") or "unknown", tone=FRESH_TONE.get(audit.get("freshness"), "attention")))
    offline = state["offline"]
    if offline is None:   # the media view could not be read: the count is unknown, never zero
        rows.append(_row("Offline sources unknown: the media view could not be read", tag="unknown", tone="bad"))
    else:
        rows.append(_row(f"{len(offline)} source(s) left offline or changed on disk", detail="Listed under Media. Nothing about them is measured now.",
                         tag="offline" if offline else "none", tone="attention" if offline else "good"))
    rows.append(_head("Urgent"))
    urgent = digest.get("urgent") or {}
    first = urgent.get("first") or []
    if not urgent.get("total"):
        rows.append(_row("No urgent item recorded", tag="none", tone="good"))
    for issue in first:
        rows.append(_row(issue.get("message") or "Unnamed issue", detail=issue.get("next"), tag=issue.get("severity"), tone=TONE.get(issue.get("severity"), "attention")))
    if (urgent.get("total") or 0) > len(first):
        rows.append(_row(f"{urgent['total'] - len(first)} more urgent item(s) not shown", tag="cut"))
    rows.append(_head("Next step"))
    step = digest.get("next") if isinstance(digest.get("next"), dict) else {}
    who = step.get("who") or "none"
    rows.append(_row(step.get("why") or "No step.", detail=f"Eligible step: {step.get('action') or 'none'}.", tag=who, tone="attention" if who == "user" else "neutral"))
    if digest.get("missing") and digest["missing"] != "none":
        rows.append(_row(digest["missing"], tag="absent"))
    for name, message in (digest.get("unavailable") or {}).items():
        rows.append(_row(f"{name} unavailable", detail=message, tag="unknown", tone="bad"))
    return rows


def _media(call, digest, state):
    from . import highlights
    from . import index as indexing
    ws = call.ws
    if not (ws.folder / "index").is_dir():
        state["offline"] = []
        return [_head("Sources"), _row("No media index: nothing is analysed yet", tag="absent"), *_media_jobs(call), _head(f"Shortlist (first {SHORTLIST})"),
                _row("No selection: the index is absent", tag="absent")]
    rows = [_head("Sources")]
    with indexing.open_index(ws) as idx:
        sources = list(idx.sources())
        coverage = idx.coverage()
        unreadable = idx.observations(kinds=["unreadable"])
    names = {item["id"]: _txt(Path(item["path"]).name, 80) for item in sources}
    for status, count in sorted(Counter(item["status"] for item in sources).items()):
        rows.append(_row(f"{count} source(s) {status}", tag=status, tone=FRESH_TONE.get(status, "attention")))
    rows.append(_head("Coverage by level"))
    levels = {}
    for item in coverage:
        agg = levels.setdefault(item["level"], {"covered": 0.0, "missing": 0.0, "measured": set()})
        agg["covered"] += sum(end - start for start, end in item["covered"])
        agg["missing"] += sum(end - start for start, end in item["missing"])
        if item["covered"]:
            agg["measured"].add(item["source"])
    for level in ("metadata", "signal", "evidence", "semantic"):
        agg = levels.get(level, {"covered": 0.0, "missing": 0.0, "measured": set()})
        unmeasured = len(names) - len(agg["measured"])
        rows.append(_row(f"{level}: {agg['covered']:.1f} s covered, {agg['missing']:.1f} s missing; {unmeasured} source(s) without a measured span",
                         detail="Summed over sources and kinds. A source with nothing measured is not a zero-second source.",
                         tag="measured" if agg["measured"] else "not measured", tone="attention" if agg["missing"] or unmeasured else "good"))
    rows.append(_head("Failed or unreadable spans"))
    failed = defaultdict(list)
    for item in coverage:
        for span in item.get("failed") or []:
            failed[item["source"]].append(span)
    for item in unreadable:
        failed[item["source"]].append({"start": item.get("start"), "end": item.get("end"), "why": (item.get("value") or {}).get("reason")})
    status = {item["id"]: item["status"] for item in sources}
    for source, spans in sorted(failed.items(), key=lambda pair: names.get(pair[0], "")):
        first = spans[0] if isinstance(spans[0], dict) else {}
        # a span is retried by analysing its source again: only a current source can be analysed; a missing or changed one is scanned first
        retry = ("retry eligible: analyse this source again" if status.get(source) == "current"
                 else f"retry not eligible: source is {status.get(source, 'missing')}; scan it first")
        rows.append(_row(f"{names.get(source, 'source')}: {len(spans)} failed or unreadable span(s)",
                         detail=f"first: {first.get('start')}-{first.get('end')} s {first.get('why') or ''}; {retry}", tag="failed", tone="bad"))
    state["offline"] = [{"source": names[item["id"]], "status": item["status"]} for item in sources if item["status"] != "current"][:50]
    for item in state["offline"][:SHOWN * 4]:
        rows.append(_row(f"{item['source']}: left offline ({item['status']})" if item["status"] == "missing" else f"{item['source']}: changed on disk",
                         detail="Not measured now. Scan the folder again, or restore the file, before relying on it.", tag=item["status"], tone="bad"))
    measured = {item["source"] for item in coverage if item["covered"]}
    # the index keeps a probe failure only in the analysis reply: such a file shows as nothing measured. The running work comes before
    # this long list, and the list is bounded, so a large folder cannot push the analysis jobs out of the view.
    unmeasured = [sid for sid in sorted((sid for sid in names if sid not in measured), key=lambda sid: names[sid]) if sid not in failed]
    if not failed and len(measured) == len(names):
        rows.append(_row("No failed or unmeasured source recorded", tag="none", tone="good"))
    rows += _media_jobs(call)
    for source in unmeasured[:SHOWN * 4]:
        rows.append(_row(f"{names[source]}: nothing measured", detail="Its analysis recorded no span: it failed or was not analysed. The reason is in the analysis reply, not in the index.",
                         tag="unmeasured", tone="attention"))
    if len(unmeasured) > SHOWN * 4:
        rows.append(_row(f"{len(unmeasured) - SHOWN * 4} more source(s) nothing measured", detail="Listed by count only: the Media view of the review window shows the same index.",
                         tag="unmeasured", tone="attention"))
    try:
        found = highlights._shortlist(call, {"count": SHORTLIST_ROWS})
    except ToolError as error:
        rows.append(_head(f"Shortlist (first {SHORTLIST})"))
        rows.append(_row("Shortlist not available", detail=str(error), tag="absent"))
        return rows
    latest = call.latest("selection")[1] or {}
    cands = {item["id"]: item for item in latest.get("candidates", [])}
    shown = []
    for row in (found["mandatory"] + found["picks"])[:SHORTLIST_ROWS]:
        reasons = "; ".join(str(item) for item in (cands.get(row["id"], {}).get("reasons") or [])[:2])
        shown.append(_row(f"{row['start']:.2f}-{row['end']:.2f} s in {names.get(row['source'], 'source')}",
                          detail=f"score {row['score']}; {reasons or 'no reason recorded'}", tag="pinned" if row.get("pinned") else "pick",
                          tone="you" if row.get("pinned") else "neutral"))
    # the snapshot keeps every row (capped) in state["shortlist"]; the window shows one page of SHORTLIST rows at a time, so the view lists none
    state["shortlist"] = {"size": SHORTLIST, "total": len(shown), "rows": shown}
    pages = max(1, -(-len(shown) // SHORTLIST))
    rows.append(_head(f"Shortlist: {len(shown)} row(s) in all, {pages} page(s) of {SHORTLIST}, paged in the review window"))
    if not shown:
        rows.append(_row("No shortlisted moment", tag="none", tone="neutral"))
    for miss in found["misses"][:SHOWN]:
        rows.append(_row(miss.get("why") or "A pinned moment is missing", tag="miss", tone="attention"))
    return rows


def _expired(reply):
    try:
        return utc_now() >= parse_time(reply["expires_utc"])
    except (KeyError, TypeError, ValueError):
        return False


def _media_jobs(call):
    """Running or cancelled analysis jobs of this home, read from the connector's response files; a job's state is the bridge's, never assumed."""
    from . import index as indexing
    folder = call.bridge.home / "responses"
    candidates = sorted(folder.glob("*.json"), key=lambda path: path.stat().st_mtime, reverse=True)[:50] if folder.is_dir() else []
    rows = [_head("Analysis jobs")]
    for path in candidates:
        try:
            reply = read_json(path)
        except (OSError, ValueError, TypeError):
            continue
        if not isinstance(reply, dict) or reply.get("kind") != "analysis" or not (reply.get("state") == "running" or reply.get("cancelled")):
            continue
        if len(rows) > 10:
            break
        job = indexing._job_view(call, reply["id"])
        tag, note = ("cancelled" if job.get("cancelled") else job.get("state")), ""
        if job.get("state") == "running":   # the bridge reports an analysis as running whatever its owner: progress age tells the rest
            if _expired(reply):
                tag, note = "expired", "; its time limit passed"
            elif time.time() - path.stat().st_mtime > STALL_SECONDS:
                tag, note = "stalled", f"; no progress for over {STALL_SECONDS} s: its owner may have stopped"
        rows.append(_row(f"{job.get('task') or 'analysis'}: {job.get('state')}", tag=tag, tone="attention",
                         detail=f"units done {job.get('units_done')} of {job.get('units_total') or 'unknown'}; stage {job.get('stage') or 'not reported'}{note}"))
    if len(rows) == 1:
        rows.append(_row("No running or cancelled analysis", tag="none", tone="neutral"))
    return rows


def _direction(call, digest, state):
    from . import preferences
    ws = call.ws
    rows = [_head("Your words")]
    _, doc = call.latest("brief")
    if doc is None:
        rows.append(_row("No brief yet", tag="absent"))
    else:
        rows.append(_row(doc.get("request") or "No request text", tag="your words", tone="you"))
        rows.append(_row(f"Mode: {doc.get('mode', 'guided')}", tag="your words" if "mode" in doc else "default", tone="you" if "mode" in doc else "neutral"))
        for item in (doc.get("statements") or [])[:50]:
            origin = item.get("origin")
            tag, tone = {"quoted": ("your words", "you"), "preference": ("preference", "neutral")}.get(origin, ("inferred", "inferred"))
            rows.append(_row(item.get("text") or item.get("topic") or "statement", detail=f"{item.get('strength')} {item.get('topic')}", tag=tag, tone=tone))
        for answer in (doc.get("answers") or [])[:50]:
            by_user = answer.get("by") == "user"
            rows.append(_row(f"{answer.get('question')}: {answer.get('text')}", tag="your words" if by_user else "inferred", tone="you" if by_user else "inferred"))
    rows.append(_head("Open questions"))
    for item in state["questions"]:
        detail = f"Default, not authorization: {item['default']}" if item["default"] else "No default"
        rows.append(_row(item["question"], detail=detail if item["options"] else f"Answer it in chat: a click cannot settle it. {detail}", tag="open", tone="attention"))
    if not state["questions"]:
        rows.append(_row("No open question", tag="none", tone="good"))
    rows.append(_head("References and traits"))
    references = 0
    for doc_id, info in ws.index().items():
        if info.get("type") != "reference" or "superseded_by" in info:
            continue
        references += 1
        found, modified = ws.read(doc_id, info)
        if found is None or modified:
            rows.append(_row(f"Reference {doc_id} unreadable", tag="unknown", tone="bad"))
            continue
        present = Path(found["target"]["path"]).is_file() if isinstance(found.get("target"), dict) and isinstance(found["target"].get("path"), str) else False
        rows.append(_row(found.get("title") or doc_id, detail=f"allowed use: {found.get('allowed_use')}", tag="present" if present else "missing",
                         tone="good" if present else "bad"))
    if not references:
        rows.append(_row("No reference recorded", tag="absent"))
    for doc_id, info in ws.index().items():
        if info.get("type") != "reference_selection" or "superseded_by" in info:
            continue
        found, modified = ws.read(doc_id, info)
        if found is not None and not modified:
            for trait in found.get("traits", [])[:SHOWN * 4]:
                rows.append(_row(_txt(json.dumps(trait, ensure_ascii=False, sort_keys=True), 300), tag="chosen", tone="neutral"))
    rows.append(_head("Preferences in force"))
    found = preferences.library(call.bridge, ws, None, words=False)
    listed = 0
    for key, tag, tone in (("applied", "applied", "good"), ("set_aside", "set aside", "neutral"), ("contradictory", "conflict", "attention"), ("disabled", "disabled", "neutral")):
        for item in found.get(key) if isinstance(found.get(key), list) else []:
            listed += 1
            if not isinstance(item, dict):
                rows.append(_row(str(item), tag=tag, tone=tone))
                continue
            setting = item.get("setting") if isinstance(item.get("setting"), dict) else None   # words are not in the panel: the case id and its setting are
            text = f"{setting.get('parameter')} = {setting.get('value')}" if setting else _txt(json.dumps(item, ensure_ascii=False, sort_keys=True, default=str), 300)
            rows.append(_row(text, detail=f"case {item.get('id', 'not recorded')}: {item.get('reason') or item.get('why') or 'no reason recorded'}", tag=tag, tone=tone))
    if not listed:
        rows.append(_row("No preference in force", tag="none", tone="neutral"))
    return rows


def _plan(call, digest, state):
    from . import edit_plan
    ws = call.ws
    plans = _current_plans(ws)
    if not plans:
        return [_head("Edit plan"), _row("No edit plan recorded", tag="absent"), *_protected(call)]
    rows = []
    for plan_id, body in plans[:3]:
        root = edit_plan._lineage(ws, plan_id)
        timeline = body["timeline"]
        rate = timeline["rate"]
        rows.append(_head(f"Plan {_txt(body.get('title') or root, 120)}"))
        rows.append(_row(f"Duration {_secs(timeline['length'], rate):.2f} s at {rate} fps, {timeline['width']}x{timeline['height']}", tag="recorded"))
        for seq in (body.get("sequences") or [])[:SHOWN * 4]:
            rows.append(_row(f"{seq['id']}: {seq.get('role') or 'no role'}, {_secs(seq['start'], rate):.2f}-{_secs(seq['end'], rate):.2f} s",
                             detail=seq.get("purpose"), tag="recorded"))
        units = edit_plan._lineage_units(ws, root, body)
        preview = next((doc for _, doc in _previews(ws, root)), None)
        blocked = ((preview or {}).get("forecast") or {}).get("blocked") or {}
        for row in edit_plan._states(ws, root, units):
            steps = units[row["index"]]["steps"]
            rows.append(_row(f"Unit {row['index']}: {row['state']}", detail=f"{len(steps)} step(s)", tag=row["state"], tone=STATE_TONE.get(row["state"], "neutral")))
            for number, step in enumerate(steps):
                hit = row["index"] == (preview or {}).get("unit") and number == blocked.get("step")
                rest = {key: value for key, value in step.items() if key != "action"} if isinstance(step, dict) else {}
                rows.append(_row(f"Step {number} of unit {row['index']}: {step.get('action') if isinstance(step, dict) else 'step'}",
                                 detail=json.dumps(rest, ensure_ascii=False, sort_keys=True, default=str), tag="blocked" if hit else "step",
                                 tone="bad" if hit else "neutral"))
        if preview is None:
            rows.append(_row("No preview recorded for this plan", tag="absent"))
            continue
        # the displayed action is stale once the project moved on from the revision the preview was forecast at; with no recorded revision it cannot be checked
        current = state["project"]["revision"]
        stale = current is not None and preview.get("revision") != current
        basis = f"recorded forecast at revision {str(preview.get('revision'))[:8]}: not a claim of safety; local preview document {str(preview.get('preview_id') or 'none')[:32]}"
        if stale:
            basis += f"; the project is now at revision {current[:8]}: preview again before any action"
        rows.append(_row(f"Last preview: unit {preview['unit']} {preview['verdict']}", detail=basis, tag="stale" if stale else "recorded",
                         tone="attention" if stale else {"ready": "neutral", "partial": "attention"}.get(preview["verdict"], "bad"),
                         revision=str(preview.get("revision") or "")))   # "" when none was recorded: never current
        if stale:
            rows.append(_row("The displayed action is stale: it no longer matches the project", tag="stale", tone="attention"))
        forecast = preview.get("forecast") or {}
        steps = preview.get("steps") if isinstance(preview.get("steps"), int) else 0
        unready = sum(1 for note in forecast.get("steps") or [] if isinstance(note, dict) and note.get("status") != "ready")
        verified = max(0, steps - unready)
        unverified = forecast.get("unverified_total") or 0
        caution = preview["verdict"] != "ready" or verified < steps or unverified
        rows.append(_row(f"Forecast coverage: {verified} of {steps} step(s) ready in VEGAS; {unverified} unverified check(s)",
                         detail="A partial forecast is never a safe projection." if caution else "Forecast only: not a claim of safety.",
                         tag="recorded", tone="attention" if caution else "neutral"))
        if forecast.get("blocked"):
            blocked = forecast["blocked"]
            rows.append(_row(f"First blocked step: {blocked.get('step')}", detail=blocked.get("why") or "no reason recorded", tag="blocked", tone="bad"))
        for item in (forecast.get("changes") or [])[:20]:
            rows.append(_row(f"Changed {item.get('item')}: {item.get('change')}", detail=f"{item.get('start')}-{item.get('end')} s on track {item.get('track')}", tag="recorded"))
    return rows + _protected(call)


def _protected(call):
    """The recorded protection rules and the state of the last decision. A live check is a VEGAS read, so it is not made here."""
    protection = call.latest("protection")[1]
    if protection is None:
        return []
    decision = call.latest("protection_decision")[1] or {}
    enforcement = decision.get("enforcement") if decision.get("kind") != "release" else None
    rows = [_head("Protected ranges")]
    for rule in (protection.get("rules") or [])[:SHOWN * 4]:
        rows.append(_row(f"{rule['id']}: {rule['mode']}, frames {rule['start']}-{rule['end']}", detail="Recorded, not verified as safe.",
                         tag=f"recorded {enforcement}" if enforcement else "recorded", tone="neutral"))
    return rows


def _previews(ws, root):
    """Preview documents of one plan lineage, newest first."""
    from . import edit_plan
    found = []
    for doc_id, info in sorted(ws.index().items(), key=lambda pair: -(pair[1].get("seq") or 0)):
        if info.get("type") == "preview":
            doc, modified = ws.read(doc_id, info)
            if doc is not None and not modified and edit_plan._lineage(ws, doc["plan"]) == root:
                found.append((doc_id, doc))
    return found


def _review(call, digest, state):
    ws = call.ws
    rows = []
    audit_id, audit = call.latest("audit")
    if audit is None:
        rows.append(_head("Audit"))
        rows.append(_row("No audit recorded: nothing is verified", tag="absent"))
    else:
        rows.append(_head(f"Audit {audit_id}"))
        rows.append(_row(f"Verdict: {audit.get('verdict')}", detail=f"scope {audit.get('scope')}; the verdict is not the person's approval",
                         tag=audit.get("verdict") or "unknown", tone={"pass": "good", "review": "attention"}.get(audit.get("verdict"), "bad")))
        found = list(audit.get("findings") or [])
        pages = audit.get("pages") or []
        unread = max(0, len(pages) - 20)   # pages past the twentieth are not read at all
        for page in pages[:20]:
            info = ws.index().get(page)
            doc, modified = ws.read(page, info) if info else (None, True)
            if doc is not None and not modified:
                found += doc.get("findings") or []
            else:
                unread += 1
        counts = Counter((item.get("domain"), item.get("severity")) for item in found)
        # an audit is historical once the file it read changed or an evidence page is gone: its counts describe the old state
        historical = _target_changed(audit.get("target")) or unread > 0
        if historical:
            rows.append(_row("Historical: the audited file or its evidence changed since this audit; audit again before relying on it", tag="historical", tone="attention"))
        if unread:
            rows.append(_row(f"{unread} finding page(s) unreadable or not read: the counts below are incomplete", tag="unknown", tone="bad"))
        for domain in sorted({key[0] for key in counts}, key=str):
            parts = ", ".join(f"{sev} {counts[(d, sev)]}" for d, sev in sorted(counts, key=str) if d == domain)
            rows.append(_row(f"{domain}: {sum(v for (d, _), v in counts.items() if d == domain)} finding(s)", detail=parts, tag="measured", tone="attention"))
        rows.append(_head("First findings"))
        for item in found[:FINDINGS]:
            rows.append(_row(f"#{item.get('n')} {item.get('message') or item.get('code')}", detail=f"{item.get('domain')}/{item.get('code')} {item.get('severity')}",
                             tag=item.get("certainty") or "unknown", tone=TONE.get(item.get("severity"), "attention")))
        rows.append(_head("Not measured and human checks"))
        for item in audit.get("coverage") or []:
            if item.get("status") == "measured":
                continue
            human = item.get("status") == "human_required"
            rows.append(_row(f"{item.get('domain')}: {item.get('check')}", detail=item.get("detail") or f"status {item.get('status')}",
                             tag="human check" if human else item.get("status"), tone="attention" if human else "neutral"))
    rows.append(_head("Last comparison"))
    comparison = call.latest("comparison")[1]
    if comparison is None:
        rows.append(_row("No comparison recorded", tag="absent"))
    else:
        rows.append(_row(f"Comparison: {comparison.get('verdict')}", tag="recorded", tone="good" if comparison.get("verdict") == "no_change" else "attention"))
        for key, value in sorted((comparison.get("counts") or {}).items())[:SHOWN * 4]:
            rows.append(_row(f"{key}: {value}", tag="recorded"))
        for item in (comparison.get("unresolved") or [])[:SHOWN]:
            rows.append(_row(_txt(json.dumps(item, ensure_ascii=False, sort_keys=True), 300), tag="unresolved", tone="attention"))
    rows.append(_head("Repair proposals"))
    for doc_id, info in sorted(ws.index().items(), key=lambda pair: -(pair[1].get("seq") or 0)):
        if info.get("type") != "repair_proposal" or "superseded_by" in info:
            continue
        doc, modified = ws.read(doc_id, info)
        if doc is None or modified:
            continue
        rows.append(_row(f"{doc.get('code')}: {doc.get('kind')}", detail=f"class {doc.get('class')}; audit {doc.get('audit')}", tag=doc.get("status"),
                         tone=REPAIR_TONE.get(doc.get("status"), "attention")))
    rows.append(_head("Local report"))
    path = _report_for(ws.folder, audit_id)
    if path is None:
        rows.append(_row("No local report for the audit shown" if audit_id else "No audit recorded: no report to open", tag="absent",
                         detail="Write a report for this audit; an older report is not offered for it." if audit_id else None))
    elif path.is_relative_to(ws.folder.resolve()) and path.is_file():
        rows.append(_row(f"Local report for audit {audit_id}", detail="Written for this audit; it is the user's view, not an approval.", tag="present", tone="good", open=path))
    else:
        rows.append(_row("Local report file missing", tag="absent", tone="bad"))
    return rows


def _target_changed(target):
    """True when the file an audit read is gone or differs in size or modified time (its hash is not re-read on every publication)."""
    if not isinstance(target, dict):
        return True
    try:
        status = Path(target["path"]).stat()
    except (KeyError, TypeError, OSError):
        return True
    return status.st_size != target.get("bytes") or str(status.st_mtime_ns) != str(target.get("modified_ns"))


def _report_for(folder, audit_id):
    """The newest report whose page names this audit (its cutbridge-audits tag, written by report.py), or None. A page without the tag predates it."""
    if not audit_id or not (folder / "reports").is_dir():
        return None
    for page in sorted((folder / "reports").glob("*/report.html"), key=lambda path: path.parent.name, reverse=True):
        try:
            head = page.read_bytes()[:4096].decode("utf-8", "replace")
        except OSError:
            continue
        tag = re.search(r'<meta name="cutbridge-audits" content="([^"]*)"', head)
        if tag and audit_id in tag.group(1).split(","):
            return page.resolve()
    return None


# An execution's own time is the journal time of its versions: the first version starts it and the head's time ends it. Only a
# missing time makes the elapsed time unknown; an index entry has no time of its own.
TERMINAL_STATES = ("completed", "failed", "refused", "unknown", "interrupted")


def _elapsed(index, times, doc_id, info, state_name, now):
    """(journal time of the first version or None, seconds or None) for one execution head; a running one counts to now."""
    first = info
    for _ in range(100):
        prior = index.get(doc_id, {}).get("supersedes")
        if not isinstance(prior, str) or prior not in index:
            break
        doc_id, first = prior, index[prior]
    start = _instant(times.get(first.get("seq")))
    end = _instant(times.get(info.get("seq"))) if state_name in TERMINAL_STATES else now
    if start is None or end is None:
        return (None, None)
    return (times.get(first.get("seq")), max(0.0, (end - start).total_seconds()))


def _instant(text):
    try:
        return parse_time(text) if isinstance(text, str) else None
    except (TypeError, ValueError):
        return None


def _activity(call, digest, state):
    ws = call.ws
    rows = [_head("Executions")]
    executions = []
    index = ws.index()
    times = {entry.get("seq"): entry.get("utc") for entry in ws.entries()}
    now = utc_now()
    for doc_id, info in sorted(index.items(), key=lambda pair: -(pair[1].get("seq") or 0)):
        if info.get("type") != "execution" or "superseded_by" in info:
            continue
        doc, modified = ws.read(doc_id, info)
        if doc is not None and not modified:
            executions.append((doc_id, info, doc))
    if not executions:
        rows.append(_row("No execution recorded", tag="none", tone="neutral"))
    for doc_id, info, doc in executions[:SHOWN * 4]:
        state_name = doc.get("state")
        after = doc.get("revision_after") or "not read"
        started, seconds = _elapsed(index, times, doc_id, info, state_name, now)
        detail = (f"revision before {str(doc.get('revision_before'))[:8]}, after {str(after)[:8]}; started {started or 'not recorded'}; "
                  f"elapsed {'unknown: a journal time is missing' if seconds is None else f'{seconds:.0f} s'}")
        if doc.get("error"):
            detail += f"; failure: {_txt(doc['error'], 200)}"   # redacted: a path in an error stays out of the panel
        if doc.get("undo"):
            detail += f"; rollback {doc['undo']}"
        rows.append(_row(f"Unit {doc.get('unit')} of plan {doc.get('plan')}: {state_name}", detail=detail, tag=state_name, tone=STATE_TONE.get(state_name, "neutral")))
        rows.append(_row(_next_for(state_name), tag="next", tone="attention" if state_name in ("submitted", "interrupted", "unknown", "failed") else "neutral"))
    rows.append(_head("Jobs and last verified revision"))
    recorded = digest.get("recorded_vegas") or {}
    rows.append(_row(f"Last verified revision: {recorded.get('revision') or 'none recorded'}", tag="recorded"))
    for job in ((digest.get("jobs") or {}).get("first") or [])[:SHOWN]:
        rows.append(_row(f"Job {str(job.get('job_id'))[:8]}: {job.get('state')}", detail="Never resubmitted by the panel.", tag=job.get("state"),
                         tone=STATE_TONE.get(job.get("state"), "attention")))
    rows.append(_head("Queued and running VEGAS jobs"))
    queued = _queued(call.bridge.home)
    if not queued:
        rows.append(_row("No queued or running VEGAS job", tag="none", tone="neutral"))
    for job in queued:
        # a pending job stays pending until its reply: the elapsed time is measured when the snapshot was published
        rows.append(_row(f"{job['action']} {job['job_id'][:8]}: {job['state']}", detail=f"started {job['created'] or 'not recorded'}; elapsed "
                         f"{job['elapsed'] if job['elapsed'] is not None else 'not recorded'} s at publication; never resubmitted by the panel",
                         tag=job["state"], tone="attention"))
    rows.append(_head("Unreadable replies"))
    truncated = _truncated_replies(call.bridge.home)
    if not truncated:
        rows.append(_row("No unreadable reply", tag="none", tone="neutral"))
    for job_id in truncated:
        rows.append(_row(f"Reply of job {job_id} is truncated or unreadable", detail="Its outcome is not read here: ask its status by this job id; never resubmit the unit.",
                         tag="unreadable", tone="bad"))
    rows.append(_head("Last journal entries"))
    for entry in ws.entries()[-10:]:
        rows.append(_row(f"#{entry.get('seq')} {entry.get('kind')}", detail=f"refs {len(entry.get('refs') or [])}", tag="journal"))
    return rows


def _truncated_replies(home):
    """Job ids of the newest reply files that are not whole JSON (a write cut short): the job id is the file name, never the path."""
    folder = home / "responses"
    if not folder.is_dir():
        return []
    found = []
    for path in sorted(folder.glob("*.json"), key=lambda item: item.stat().st_mtime, reverse=True)[:50]:
        if len(path.stem) != 32:
            continue
        try:
            read_json(path)
        except (ValueError, ToolError):   # a cut-short reply, or one over the size limit
            found.append(path.stem)
        except (OSError, TypeError):
            continue
    return found[:SHOWN]


def _next_for(state_name):
    return {"submitted": "Reconcile the execution; never resubmit the unit.", "interrupted": "Ask the person to restart VEGAS, then reconcile; never replay.",
            "unknown": "Read live and the undo list before anything else; never resent.", "failed": "Read live, then store a new plan version. Failed steps are never replayed.",
            "refused": "Nothing ran: preview the unit again, then apply it.", "completed": "Read back done: nothing to do."}.get(state_name, "No safe step recorded.")


def _views(call, digest, state):
    """The six views' rows. A view whose source cannot be read says so in its own list; the others are still built."""
    out = {}
    # media runs first: overview counts the sources it left offline
    builders = {"media": _media, "overview": _overview, "direction": _direction, "plan": _plan, "review": _review, "activity": _activity}
    for name, make in builders.items():
        try:
            out[name] = make(call, digest, state)
        except Exception as error:  # a failing source is named in its view, never shown as absent or safe
            out[name] = [_row(f"{name.capitalize()} cannot be read", detail=f"{type(error).__name__}: {_txt(error, 200)}", tag="unknown", tone="bad")]
    return _fit(out)


def _cap(rows, limit):
    """At most `limit` rows; a cut list ends with the exact count left out."""
    if len(rows) <= limit:
        return rows
    return rows[:limit - 1] + [_row(f"{len(rows) - (limit - 1)} more row(s) not shown", tag="cut")]


def _fit(views):
    """Every list is capped at VIEW_ROWS and the file stays under MAX_BYTES: lists are halved until it does."""
    limit = VIEW_ROWS
    while True:
        capped = {name: _cap(rows, limit) for name, rows in views.items()}
        if len(json.dumps(capped, ensure_ascii=False).encode("utf-8")) <= MAX_BYTES // 2 or limit <= 4:
            return capped
        limit //= 2


# --- decisions: the person's typed answers ---------------------------------------------------------------------------------------

def publish(call):
    """Write the snapshot atomically to <home>/panel/state.json and return its generation and size."""
    state = snapshot(call)
    state["refused"] = _refused_answers(call.bridge.home, state)   # the window shows why an answer did not apply, and lets it be given again
    path = call.bridge.home / "panel" / "state.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, state, max_bytes=MAX_BYTES)
    return {"generation": state["generation"], "bytes": path.stat().st_size}


def publish_quietly(call):
    """publish for editorial.call: a failure leaves the previous state.json (shown stale) and never fails the call."""
    try:
        result = publish(call)
    except Exception:  # best effort: a bug in the view must not fail the store that already happened
        return None
    try:
        LIVE["written"] = (call.bridge.home / "panel" / "state.json").stat().st_mtime   # refresh_due: this process's last write
    except OSError:
        LIVE.pop("written", None)
    return result


FRESH_SECONDS = 60   # the connector shows a state older than 120 s as stale and refuses its answers
LIVE = {}            # the last call with a workspace in this process: the heartbeat keeps its state published


def remember(call):
    """Record the call whose workspace this process works on (editorial.call); refresh_due keeps that state published."""
    LIVE["call"] = call


def refresh_due():
    """For the presence heartbeat: republish the remembered workspace when its journal gained an entry or its state is FRESH_SECONDS old.
    Only a directory listing and a file time when nothing is due."""
    made = LIVE.get("call")
    if made is None:
        return None
    path = made.bridge.home / "panel" / "state.json"
    try:
        mtime = path.stat().st_mtime
    except OSError:
        mtime = None
    if mtime is not None and mtime != LIVE.get("written"):   # written or touched since our last write: a different workspace means another process published
        try:
            owner = read_json(path, MAX_BYTES)["workspace"]["id"]
        except (OSError, ValueError, KeyError, TypeError):
            owner = None
        if owner != made.ws.id:
            LIVE.clear()
            return None
        LIVE["written"] = mtime
    try:
        names = sorted(os.listdir(made.ws.journal))
    except (OSError, ToolError):
        return None
    stamp = (len(names), names[-1] if names else "")
    age = FRESH_SECONDS if mtime is None else time.time() - mtime
    if stamp == LIVE.get("stamp") and age < FRESH_SECONDS:
        return None
    LIVE["stamp"] = stamp
    return publish_quietly(made)


def _decision_base(name):
    """The decision id an answer file is for: <id>.json and its re-answers <id>.2.json .. <id>.9.json."""
    match = DECISION_FILE.fullmatch(name)
    return match.group(1) if match else name


def _refused_answers(home, state):
    """Answers on disk that this state refuses for a decision it still asks: the panel shows each reason (decisions() still decides)."""
    folder = home / "panel" / "decisions"
    if not folder.is_dir():
        return []
    pending = {item["id"]: item for item in state["decisions_wanted"]}
    revision = (state.get("project") or {}).get("revision")
    found = []
    for name in sorted(os.listdir(folder)):
        base = _decision_base(name)
        if DECISION_FILE.fullmatch(name) is None or base not in pending:
            continue
        try:
            reason = _refusal(read_json(folder / name, MAX_DECISION_BYTES), base, state["workspace"]["id"], pending, revision, state["state_digest"])
        except (OSError, ValueError):
            reason = "unreadable"
        if reason:
            found.append({"id": base, "file": name, "reason": reason})
    return found[-MAX_REFUSALS:]


def _refusal(item, stem, workspace, pending, revision, digest):
    """Why a decision file does not answer the current snapshot; None when it does."""
    if not isinstance(item, dict) or set(item) != DECISION_FIELDS or item.get("id") != stem or not DECISION_ID.fullmatch(stem):
        return "malformed"
    if item["workspace"] != workspace:
        return "another workspace"
    if item["id"] not in pending:
        return "not pending: answered, withdrawn or no longer asked"
    if item["proposal"] != pending[item["id"]]["proposal"]:
        return "proposal changed since the question was asked"
    if revision is None:
        return "no project revision is recorded; read the project again"
    if item["revision"] != revision:
        return "project revision changed since the answer was written"
    if item["state"] != digest:
        return "state changed since the answer was written: the person answered another panel state"
    if item["answer"] not in ANSWERS:
        return "unknown answer"
    try:
        written = parse_time(item["utc"])
    except (TypeError, ValueError):
        return "malformed"
    if (written - utc_now()).total_seconds() > FUTURE_SECONDS:
        return "written in the future"
    return None


def _window_wrote(bridge):
    """The SHA-256 of the answer files that the window of the running VEGAS wrote, from its heartbeat. None are known without a live connector."""
    status = bridge.status()
    listed = (status.get("connector") or {}).get("panel_answers") if status.get("online") else None
    return set(listed) if isinstance(listed, list) else set()


def decisions(bridge, ws):
    """{accepted: [{id, kind, target, answer, proposal, utc}], refused: [{file, reason}], state, not_read?}: the typed answers that answer the current snapshot.

    A missing, unreadable or foreign snapshot accepts nothing. Refused answers stay on disk; nothing is deleted or applied here.
    """
    home = bridge.home / "panel"
    try:
        state = read_json(home / "state.json", MAX_BYTES)
    except FileNotFoundError:
        return {"accepted": [], "refused": [], "state": "absent"}
    except (OSError, ValueError):
        return {"accepted": [], "refused": [], "state": "malformed"}
    if not isinstance(state, dict) or state.get("v") != VERSION or not isinstance(state.get("workspace"), dict):
        return {"accepted": [], "refused": [], "state": "malformed"}
    if state["workspace"].get("id") != ws.id:
        return {"accepted": [], "refused": [], "state": "another workspace"}
    digest = state_digest(state)
    if state.get("state_digest") != digest:      # the stored digest must describe the stored content
        return {"accepted": [], "refused": [], "state": "malformed"}
    wanted = state.get("decisions_wanted") if isinstance(state.get("decisions_wanted"), list) else []
    pending = {item["id"]: item for item in wanted if isinstance(item, dict) and isinstance(item.get("id"), str) and isinstance(item.get("proposal"), str)}
    revision = (state.get("project") or {}).get("revision")
    folder = home / "decisions"
    accepted, refused = [], []
    if not folder.is_dir():
        return {"accepted": [], "refused": [], "state": "present"}
    names = sorted(name for name in os.listdir(folder) if name.endswith(".json"))
    names.sort(key=lambda name: _decision_base(name) not in pending)   # answers to the current questions are read first: old files never push them out
    valid, written = [], _window_wrote(bridge)
    for name in names[:MAX_DECISIONS]:
        base = _decision_base(name)
        if DECISION_FILE.fullmatch(name) is None:
            refused.append({"file": name, "reason": "malformed file name"})
            continue
        try:
            item, sha = read_json(folder / name, MAX_DECISION_BYTES), hashlib.sha256((folder / name).read_bytes()).hexdigest()
        except (OSError, ValueError):
            refused.append({"file": name, "reason": "unreadable"})
            continue
        reason = _refusal(item, base, ws.id, pending, revision, digest)
        if reason is None and sha not in written:   # a file alone is no click: any program of this account can write one
            reason = ("not confirmed: the CutBridge window that is open now did not write this answer (VEGAS was closed since, or another program wrote "
                      "the file). Ask the person again")
        if reason:
            refused.append({"file": name, "reason": reason})
        else:
            valid.append((parse_time(item["utc"]), name, item))
    answered = {}
    for _, name, item in sorted(valid, key=lambda row: row[0]):       # two clicks before the agent read either: the person's last word counts
        if item["id"] in answered:
            refused.append({"file": answered[item["id"]][0], "reason": "replaced by a later answer to the same decision"})
        answered[item["id"]] = (name, item)
    for _, item in answered.values():
        asked = pending[item["id"]]
        accepted.append({"id": item["id"], "kind": asked.get("kind"), "target": asked.get("target"), "answer": item["answer"],
                         "proposal": item["proposal"], "utc": item["utc"], "state": digest})
    return {"accepted": accepted, "refused": refused[:MAX_DECISIONS], "state": "present", **({"not_read": len(names) - MAX_DECISIONS} if len(names) > MAX_DECISIONS else {})}


def recorded(ws):
    """(decision id, proposal) -> the panel_answer document that settled it. "Later" settles nothing."""
    found = {}
    for doc_id, info in sorted(ws.index().items(), key=lambda pair: -(pair[1].get("seq") or 0)):
        if info.get("type") == "panel_answer" and "superseded_by" not in info:
            doc, modified = ws.read(doc_id, info)
            if doc is not None and not modified and doc["answer"] != "defer":
                found.setdefault((doc["decision"], doc.get("proposal")), doc_id)
    return found


def route(call, item):
    """Applies one accepted answer through the module that owns it. Returns what was routed; a refusal raises ToolError and nothing is recorded.

    A plan unit or a repair is never applied here: its accepted answer is the approval an agent cites, and the owning apply checks the rest.
    """
    kind, answer, target = item["kind"], item["answer"], item["target"]
    if kind == "pick" and answer in ("accept", "refuse"):
        from . import highlights
        decision = "pin" if answer == "accept" else "reject"
        result = highlights._decide(call, {"candidate": target, "decision": decision, "by": "user", "reason": f"Answered in the review panel ({item['id']}): {answer}."})
        return {"routed": "highlights decide", "candidate": target, "marked": decision, "selection": result["selection"]}
    if kind == "question" and answer == "accept":
        return _route_question(call, target)
    if kind in ("plan_unit", "repair") and answer == "accept":
        return {"routed": "none", "approval": f"Panel answer {item['id']} (accept): {kind} {target}. Cite it in the authorization text; apply still checks everything."}
    return {"routed": "none", "why": "recorded only: nothing changed"}


def _route_question(call, topic):
    """The accepted default becomes the person's answer in a new brief version: amend when the brief is sealed, store otherwise."""
    from . import brief as briefs
    from . import records
    open_now = {row["topic"]: row for row in _open_questions(call)}
    row = open_now.get(topic)
    if row is None or row["default"] is None:
        raise ToolError(f"Question {topic} has no proposed default to accept: answer it in chat with brief amend. Nothing was recorded.")
    if row["effect"] in CHAT_ONLY:
        raise ToolError(f"Question {topic} concerns {row['effect']}: a default is not an answer. Answer it in chat. Nothing was recorded.")
    brief_id, doc = call.latest("brief")
    body = {key: value for key, value in doc.items() if key not in SERVER_FIELDS}
    for collection in records.SUB_ITEMS["brief"]:     # the server's item ids are not part of a brief version
        body[collection] = [{key: value for key, value in item.items() if key != "id"} for item in body.get(collection, [])]
    body["supersedes"] = brief_id
    # the click is the person's act; the text is CutBridge's proposal, labelled as such so it is not read as the person's words
    body["answers"] = [*body.get("answers", []), {"question": topic, "text": f"Clicked accept on CutBridge's proposed default (not the person's words): {row['default']}",
                                                  "by": "user"}]
    if "sealed" in call.ws.index()[brief_id]:
        result = briefs._amend_action(call, {"document": body})
        return {"routed": "brief amend", "brief": result["id"], "question": topic, "revision_seq": result["revision_seq"]}
    return {"routed": "brief store", "brief": call.put("brief", body)["id"], "question": topic}
