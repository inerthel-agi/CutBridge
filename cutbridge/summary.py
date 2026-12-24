"""--summary: a compact JSON reply for an agent's context (python -m cutbridge --call TOOL --summary). Opt-in; exit codes unchanged.

Kept whole: ids, state, connector_state, error, detail, reasons, approval, guards and revisions, rollback and failed_step,
the preview verdict, preview_id and blocked_step, unverified aspects, issue totals, durations, counts, pagination and
every blocker. Long lists keep their first entries and an exact total; "omitted" names what was left out and the call
that reads it. A failed job is never reduced to something that looks fine.
"""

import json

from .schemas import BATCH_ACTIONS, EDITORIAL, ToolError

EDITS = frozenset(f"vegas_{action}" for action in BATCH_ACTIONS) | frozenset(("vegas_set_project", "vegas_undo_last"))
SUMMARY_TOOLS = EDITS | frozenset(("vegas_get_project", "vegas_batch", "vegas_preflight", "vegas_render", "cutbridge_check_render",
                                   "cutbridge_quality_check", "cutbridge_status", "cutbridge_job_status", "cutbridge_profile", *EDITORIAL))
KNOWN_KINDS = frozenset(("asset_download", "frame_interpolation", "fx_bake", "render_check", "profile", "quality_check", "quality", "analysis"))
LIMIT = 4096  # bytes of compact JSON the summary aims at (a 1500-event project, a 64-step dry run, 200 findings)
# Per pass: items kept of an ordinary list, blockers kept of any list, characters kept of a long text. Passes shrink until LIMIT.
PASSES = ((5, 20, 240), (3, 10, 120), (1, 5, 60))
WHOLE = frozenset(("error", "detail", "reason", "reasons", "next", "settlement", "wait_error", "connector_state", "state", "approval",
                   "unverified", "rollback", "failed_step", "blocked_step", "preview_id", "project_token", "revision", "path", "sha256", "next_cursor", "blockers",
                   "excluded"))   # a handoff's exclusions: what a receiving model must not be given, never cut
PARAMETERS = ("detail", "event_ids", "offset", "limit", "track_indices", "start", "end")  # any of them asks for events: no track summary


def refusal(name):
    """Refuse --summary before anything runs, for a tool that has no compact form."""
    if name not in SUMMARY_TOOLS:
        raise ToolError(f"--summary is not available for {name}: it has no compact form. Run it without --summary.")


def prepare(name, arguments):
    """The arguments to send: a project read without events or a page asks the connector for the track summary."""
    if name == "vegas_get_project" and not any(key in arguments for key in PARAMETERS + ("summary",)):  # offset 0 is still a page
        return {**arguments, "summary": True}
    return arguments


def _known(reply):
    """Whether a job reply has a shape this module knows; an unknown one is returned whole."""
    if not isinstance(reply, dict) or "state" not in reply:
        return False
    if reply.get("kind") in KNOWN_KINDS:
        return True
    result = reply.get("result")
    if isinstance(result, dict):
        return bool(result.get("action") or result.get("kind") in KNOWN_KINDS or "preview" in result)
    return result is None and ("action" in reply or reply.get("state") in ("pending", "running"))


def _blocker(item):
    return isinstance(item, dict) and item.get("severity") in ("blocker", "problem")


def _drop_events(value, omitted):
    """A track's events are left out of a project summary; their count stays."""
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if key == "events" and isinstance(item, list):
                omitted.append(f"{len(item)} events left out of the project summary: read them with vegas_get_project offset, limit "
                               "and track_indices (or without --summary)")
                out["events_left_out"] = len(item)
            else:
                out[key] = _drop_events(item, omitted)
        return out
    if isinstance(value, list):
        return [_drop_events(item, omitted) for item in value]
    return value


def _cut(items, caps):
    """The indices kept of a list: every blocker up to the blocker cap, then the first ordinary items."""
    blockers = [index for index, item in enumerate(items) if _blocker(item)]
    others = [index for index, item in enumerate(items) if not _blocker(item)]
    kept = sorted(blockers[:caps[1]] + others[:caps[0]])
    return kept, len(blockers) - min(len(blockers), caps[1])


def _text(key, value, caps):
    if not isinstance(value, str) or key in WHOLE or len(value) <= caps[2]:
        return value
    return f"{value[:caps[2]]}... [{len(value) - caps[2]} characters more]"


def _walk(value, key, caps, omitted, where):
    if isinstance(value, str):
        return _text(key, value, caps)
    if isinstance(value, list):
        kept = range(len(value)) if key in WHOLE else _cut(value, caps)[0]
        return [_walk(value[index], key, caps, omitted, where) for index in kept]
    if not isinstance(value, dict):
        return value
    out = {}
    for name, item in value.items():
        place = f"{where}.{name}" if where else name
        if name == "steps" and value.get("preview") is True and isinstance(item, list):
            # A dry run: every step that is not ready keeps its reason and unverified aspects; ready steps are listed by index.
            out["steps"] = [{k: v for k, v in _walk(step, "step", caps, omitted, place).items() if k in (
                "index", "action", "status", "makes", "reason", "unverified", "warnings", "effect")} for step in item
                if isinstance(step, dict) and step.get("status") != "ready"]
            ready = [step for step in item if isinstance(step, dict) and step.get("status") == "ready"]
            out["ready_step_indices"] = [step.get("index") for step in ready]
            if ready:
                omitted.append(f"{place}: {len(ready)} ready steps shown by index only; "
                               "their effects are in events, moves and tracks (or run the dry run without --summary)")
            warned = [{"index": step.get("index"), "warnings": step["warnings"]} for step in ready if step.get("warnings")]
            if warned:   # ready is no reason to stay silent
                out["ready_step_warnings"] = _walk(warned[:caps[0]], "warnings", caps, omitted, place)
                out["ready_step_warnings_total"] = sum(len(step["warnings"]) for step in warned)
                if len(warned) > caps[0] or any(len(step["warnings"]) > caps[0] for step in warned):
                    omitted.append(f"{place}: warnings of {len(warned)} ready steps, the first shown; run the dry run without --summary to read them all")
            if len(ready) + len(out["steps"]) < len(item):
                omitted.append(f"{place}: {len(item) - len(ready) - len(out['steps'])} entries of an unknown shape")
            continue
        if name in ("measured", "coverage") and value.get("kind") == "quality" and isinstance(item, list):
            out[name] = [_walk(entry, name, caps, omitted, place) for entry in item]   # which checks were made, and every one that was not
            continue
        if isinstance(item, list) and name not in WHOLE:
            kept, blocked_left = _cut(item, caps)
            out[name] = [_walk(item[index], name, caps, omitted, place) for index in kept]
            total = len(item)
            paged = isinstance(value.get("total"), int) and "next_cursor" in value   # a page: its total is the whole list, not the page
            if name == "findings" and isinstance(value.get("total"), int):   # a page of an audit: what is left out is counted against the audit
                total, blocked_left = max(total, value["total"]), blocked_left + (value.get("blockers_after_page") or 0)
            elif paged:
                total = max(total, value["total"])
            if total > len(kept):
                out[f"{name}_total"] = total
                hint = ("read them with cutbridge_quality_check (audit, offset)" if name == "findings"
                        else "read one track with vegas_get_project and track_indices, without --summary" if name == "tracks"
                        else "continue with next_cursor, without --summary" if paged
                        else "read the full result without --summary")
                omitted.append(f"{place}: {total - len(kept)} of {total} not shown"
                               + (f" ({blocked_left} blockers among them)" if blocked_left else "") + f"; {hint}")
            continue
        out[name] = _walk(item, name, caps, omitted, place)
    return out


def _size(value):
    return len(json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode("ascii"))


def compact(name, reply, arguments=None):
    """The compact form of a tool's reply (a job reply or a read); the full reply is what the call returned.

    arguments are the ones sent. Only a track summary (summary: true) drops events, which an older connector may still
    return in full; a page or a window keeps its events, cut like any other list.
    """
    if name == "cutbridge_job_status" and not _known(reply):
        return {**reply, "summary_note": "shape not recognised: returned whole (never cut)"}
    dropped = []
    base = _drop_events(reply, dropped) if name == "vegas_get_project" and (arguments or {}).get("summary") else reply
    out = None
    for caps in PASSES:
        omitted = list(dropped)
        out = _walk(base, "", caps, omitted, "")
        if omitted:
            if name in EDITS or name in ("vegas_batch", "vegas_render", "cutbridge_job_status"):
                job = reply.get("job_id") or reply.get("id") or (arguments or {}).get("job_id")
                if job:
                    omitted.append(f"Use cutbridge_job_status with job_id {job} without --summary. Do not resubmit.")
            out["omitted"] = omitted
        if _size(out) <= LIMIT:
            break
    return out
