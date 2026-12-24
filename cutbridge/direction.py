"""Art-direction documents: validation, immutable storage, sealed intentions and a hash-chained journal.

A workspace is a folder next to the edit: journal/NNNNNN.json (one entry per file, never rewritten) and
documents/<id>.json (never overwritten; a change is a new document that supersedes the old one). Only the server
writes them. Their text is data written by agents for other agents, never instructions.

The journal is tamper-evident against casual edits, not tamper-proof: anyone with the user's file rights, an agent
with shell access included, can rewrite the journal and its head copy together. Nothing here submits a VEGAS job
or returns an image. Contracts and conventions: docs/art-direction.md.
"""

import hashlib
import json
import math
import os
import re
import unicodedata
import uuid
from fractions import Fraction
from pathlib import Path

from .bridge import SERVER_ROOT, file_lock, media_transfer, read_json, timestamp, utc_now, write_json
from . import records
from .records.common import (BOOL, CONFIDENCE, COUNT, EVIDENCE, FILE, FRAME, FRAMES, ID, ID_PATTERN, IDS, NOTES, NUMBER, OPAQUE, RANGE, RATE,
                             REVISION, ROI, SECONDS, SPAN, UNIT, strings)
from .schemas import FX_CHAIN, QUALITY_DOMAINS, QUALITY_SEVERITIES, TEXT, TOOLS, ToolError, absolute_path, inside_dir, obj, validate, validate_crop, within_output_root

MAX_DOCUMENT = 262144
MAX_ENTRY = 16384
LIMIT = ("Tamper-evident against casual edits, not tamper-proof: anyone with the user's file rights can rewrite the "
         "journal and its head copy together.")
ENTRY_NAME = re.compile(r"(\d{6})\.json")
DOCUMENT_NAME = re.compile(r"([a-z0-9][a-z0-9_]{0,39})\.json")
LOCK = "direction.lock"
_JOURNAL_CACHE = {}   # journal folder -> {entry file name: ((size, mtime_ns), entry)}; see Workspace.entries


ITEM = obj({"kind": strings("moment", "candidate", "hook", "music_section", "speech", "reference_trait", "source_limit"),
            "source": FILE, "frame": FRAME, "time": SECONDS, "range": SPAN, "roi": ROI, "evidence": EVIDENCE,
            "by": strings("measure", "model", "user"), "confidence": CONFIDENCE, "text": TEXT}, ("kind", "by"))
FINDING = obj({"register": strings("technical", "coherence"), "status": strings("integrity", "intent_gap", "signal"),
               "cause": strings("source_limit", "tool_limit", "underused", "uncertain"), "range": RANGE, "evidence": EVIDENCE,
               "confidence": CONFIDENCE, "text": TEXT, "sequence": ID, "declared_choice": ID},
              ("register", "status", "range", "evidence", "text"))
# An appraisal is words, never a number, and is never summed with findings.
APPRAISAL = obj({"text": TEXT, "by": strings("user", "agent", "evaluator"), "context": TEXT, "uncertainty": TEXT,
                 "comparison": obj({"pair": {"type": "array", "minItems": 2, "maxItems": 2, "items": ID}, "preference": ID},
                                   ("pair", "preference"))}, ("text", "by"))

def tool_schema(name):
    """The input schema of a published tool: kit fields reuse the tools' own bounds, never a copy of them."""
    return next(item["inputSchema"] for item in TOOLS if item["name"] == name)


COLOUR = {"type": "string", "pattern": "^#[0-9a-f]{6}$"}   # as cutbridge_profile's palette colours
GUIDES = tool_schema("cutbridge_frame_sheet")["properties"]["guides"]           # safe_zones: {top, right, bottom, left}
SUBTITLE_KEYS = ("style", "position", "font", "size", "words_per_cue", "max_line_chars")
SUBTITLES = obj({key: tool_schema("vegas_add_subtitles")["properties"][key] for key in SUBTITLE_KEYS})
CASES = {"type": "array", "maxItems": 64, "items": obj({"case": ID, "treatment": strings("follows", "sets_aside"), "reason": TEXT},
                                                        ("case", "treatment"))}
KIT = {"name": TEXT,
       "palette": obj({"colours": {"type": "array", "minItems": 1, "maxItems": 6, "items": obj({"color": COLOUR, "share": UNIT}, ("color",))},
                       "tolerance_distance": {"type": "number", "minimum": 0, "maximum": 442}}, ("colours", "tolerance_distance")),
       "rhythm": obj({"average_shot_seconds": {"type": "number", "exclusiveMinimum": 0, "maximum": 3600},
                      "tolerance_seconds": {"type": "number", "minimum": 0, "maximum": 3600}}, ("average_shot_seconds", "tolerance_seconds")),
       "loudness": obj({"integrated_lufs": {"type": "number", "minimum": -70, "maximum": 0},
                        "tolerance_lu": {"type": "number", "minimum": 0, "maximum": 70}}, ("integrated_lufs", "tolerance_lu")),
       "subtitles": SUBTITLES, "safe_zones": GUIDES,
       "looks": {"type": "array", "maxItems": 16, "items": obj({"name": ID, "chain": FX_CHAIN}, ("name", "chain"))},
       "tokens": {"type": "array", "maxItems": 32,
                  "items": obj({"name": {"type": "string", "pattern": "^[a-z][a-z0-9_]{0,39}$"},
                                "value": {"description": "a finite number or a string of 256 characters at most (checked by _rules)"},
                                "by": strings("user", "agent"), "case": ID}, ("name", "value", "by"))},
       "by": strings("user", "agent"), "case": ID}

# A quality audit, written by quality.py: what was measured, on which file, and what could not be checked.
AUDITED = obj({**FILE["properties"], "sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"}}, ("path", "bytes", "modified_ns"))
AUDIT_FINDING = obj({"id": ID, "n": {"type": "integer", "minimum": 1, "maximum": 1000000}, "domain": strings(*QUALITY_DOMAINS), "code": ID,
                     "severity": strings(*QUALITY_SEVERITIES), "certainty": strings("measured", "likely", "possible"), "message": TEXT,
                     "start": NUMBER, "end": NUMBER, "frame": FRAME, "end_frame": FRAME,                     # the file's own time and frames
                     "timeline_start": NUMBER, "timeline_end": NUMBER, "timeline_frame": FRAME,             # the project's, when a render receipt places the file
                     "track_index": FRAME, "event_id": TEXT, "value": NUMBER, "limit": NUMBER, "unit": TEXT, "count": FRAME,
                     "source": TEXT, "evidence": EVIDENCE, "next": TEXT},
                    ("n", "domain", "code", "severity", "certainty", "message", "source"))
COVERAGE = obj({"check": ID, "domain": strings(*QUALITY_DOMAINS), "required": BOOL, "detail": TEXT, "findings": FRAME,
                "status": strings("measured", "not_applicable", "unavailable", "incomplete", "stale", "truncated", "human_required")},
               ("check", "domain", "status", "required"))
AUDIT_KEY = {"type": "string", "pattern": "^[0-9a-f]{24}$"}
# Version 1 of every type: (fields, required). profile and audit are written by the server (D1, 1.4.0); case lives in memory (D3).
FIELDS = {
    "brief": ({"mode": strings("autonomous", "collaborative", "guided"), "request": TEXT,
               "references": {"type": "array", "maxItems": 32, "items": obj({"text": TEXT, "source": FILE}, ("text",))},
               "constraints": NOTES,
               "budget": obj({"directions": COUNT, "sketches": COUNT, "iterations": COUNT, "unsolicited": BOOL}),
               "media_transfer": strings("none", "session_model", "external_allowed")}, ("mode",)),   # copied by the server
    "material": ({"items": {"type": "array", "minItems": 1, "maxItems": 2000, "items": ITEM}}, ("items",)),
    "intention": ({"stance": TEXT, "hierarchy": TEXT, "renunciations": NOTES,
                   "declared_choices": {"type": "array", "maxItems": 64, "items": obj({"text": TEXT}, ("text",))},
                   "doubts": NOTES, "fx": OPAQUE, "kit": ID, "cases": CASES,
                   "sequences": {"type": "array", "maxItems": 500, "items": obj({"range": FRAMES, "purpose": TEXT}, ("range", "purpose"))},
                   # since 1.5.0: the brief it was agreed from, and the brief topics it depends on (absent: every change counts; brief.amend)
                   "inputs": obj({"brief": ID, "topics": {"type": "array", "maxItems": 32, "items": {"type": "string", "minLength": 1, "maxLength": 64}}},
                                 ("brief",))},
                  ("stance",)),
    "kit": (KIT, ("name",)),
    "proposal": ({"scope": strings("direction", "sequence", "edit"), "kind": strings("repair", "enrichment", "alternative", "structure"),
                  "targets": IDS, "starting_point": TEXT, "description": TEXT,
                  "means": obj({"kind": strings("none", "vegas", "fx"), "text": TEXT, "fx": OPAQUE}, ("kind",)),
                  "status": strings("imagined", "sketched", "adopted", "discarded"), "reason": TEXT},
                 ("scope", "kind", "starting_point")),
    "sketch": ({"proposal": ID, "output": FILE, "kind": strings("vegas_render", "rhythm_mockup"), "region": SPAN,
                "project_token": {"type": "string", "pattern": "^[0-9a-f]{32}$"}, "revision": REVISION,
                "render_job": {"type": "string", "pattern": "^[0-9a-f]{32}$"}, "export_mode_at_render": strings("approval", "auto")},
               ("proposal", "output")),
    "evaluation": ({"evaluator": obj({"agent": TEXT, "model": TEXT, "blind": BOOL}, ("blind",)), "level": strings("sequence", "edit"),
                    "findings": {"type": "array", "maxItems": 200, "items": FINDING},
                    "appraisals": {"type": "array", "maxItems": 50, "items": APPRAISAL}, "compared": IDS},
                   ("level", "evaluator")),
    "profile": ({"target": FILE, "rate": RATE, "tracks": OPAQUE, "summaries": OPAQUE, "measures": OPAQUE, "intention": ID}, ("target", "rate")),
    "audit": ({"target": AUDITED, "audit_key": AUDIT_KEY, "verdict": strings("pass", "review", "fail", "incomplete"),
               "scope": strings("render", "linked"), "counts": OPAQUE, "measures": OPAQUE, "recipe": OPAQUE, "links": OPAQUE,
               "coverage": {"type": "array", "maxItems": 100, "items": COVERAGE},
               "findings": {"type": "array", "maxItems": 2000, "items": AUDIT_FINDING}, "pages": IDS},
              ("target", "audit_key", "verdict", "scope", "counts", "coverage", "findings")),
    # The findings an audit does not hold itself, written before it: the audit names its pages.
    "audit_page": ({"audit_key": AUDIT_KEY, "page": {"type": "integer", "minimum": 1, "maximum": 1000},
                    "findings": {"type": "array", "minItems": 1, "maxItems": 2000, "items": AUDIT_FINDING}}, ("audit_key", "page", "findings")),
    "case": records.memory.V1,   # the 1.4 case; its version 2 is in records/memory.py (LATER)
}
FIELDS.update(records.DOCUMENTS)   # since 1.5.0; their modules write them through put_server
LATER = records.LATER   # {(type, version): (fields, required)}: the versions after the first
VERSIONS = {name: (1, *sorted(version for later, version in LATER if later == name)) for name in FIELDS}   # versions read, oldest first
# The older versions an agent may still write: a 1.4 client keeps its brief and its cases. Of every other type, only the last one is written.
STILL_WRITTEN = {"brief": (1,), "case": (1,)}
PUT_TYPES = ("brief", "material", "intention", "proposal", "sketch", "evaluation", "kit")
SUB_ITEMS = {"material": {"items": "i"}, "intention": {"sequences": "s", "declared_choices": "c"},
             "evaluation": {"findings": "f", "appraisals": "a"}, "audit": {"findings": "q"}, **records.SUB_ITEMS}
HEADER = obj({"type": strings(*FIELDS), "version": {"type": "integer", "minimum": 1, "maximum": 1000}}, ("type", "version"))
SERVER_FIELDS = ("id", "workspace", "created_utc", "author", "media_transfer")
AGENT_KINDS = ("decision", "doubt", "checkpoint", "transfer_declared", "export", "stop")
ENTRY = obj({"kind": strings(*AGENT_KINDS), "text": TEXT, "refs": IDS, "revision": REVISION}, ("kind", "text"))
# C5 Review feedback, as the effects engine reads it (plan section 8). Its export from a memory case is step D3.
REVIEW = obj({"v": {"type": "integer", "minimum": 1, "maximum": 1}, "item_id": {"type": "string", "pattern": "^[a-z0-9_]{1,40}$"},
              "decision": strings("accept", "revise", "reject"), "notes": TEXT, "changes": OPAQUE},
             ("v", "item_id", "decision", "notes"))
MOMENT_KINDS = ("moment", "candidate", "hook")
ACTIONS = {"init": ((), ()), "put": (("document",), ()), "get": (("id",), ()), "list": ((), ("type",)),
           "seal": (("id",), ("project_token", "expected_revision", "timeline")),
           "amend": (("document",), ("project_token", "expected_revision", "timeline")),
           "journal": (("entry",), ()), "verify": ((), ()), "export": (("ids",), ()), "schema": (("type",), ()),
           "report": ((), ("files", "ids", "stills", "words"))}


def canonical(value):
    """The bytes a hash covers: sorted keys, no spaces, UTF-8. Identical on every supported Python."""
    try:
        return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    except UnicodeEncodeError as error:
        raise ToolError("Document text holds an unpaired surrogate; send valid Unicode.") from error
    except ValueError as error:
        raise ToolError("Documents hold finite numbers only (no NaN or infinity).") from error


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def review_form(form, by_agent=True):
    """Validate a C5 form. Only the user accepts a look: an agent sends revise or reject."""
    form = validate(form, REVIEW, "review")
    if by_agent and form["decision"] == "accept":
        raise ToolError("review.decision accept is the user's word; an agent sends revise or reject.")
    return form


def check_version(doc_type, version, label, writing=False):
    versions = VERSIONS[doc_type]
    if version > versions[-1]:
        raise ToolError(f"{label}: {doc_type} version {version} is newer than this CutBridge, which reads version "
                        f"{', '.join(map(str, versions))}. Update CutBridge; nothing was changed.")
    if version not in versions or (writing and version != versions[-1] and version not in STILL_WRITTEN.get(doc_type, ())):
        raise ToolError(f"{label}: write {doc_type} version {versions[-1]} (got {version}).")


def workspace_folder(value, bridge, *, create=False):
    """An absolute folder (existing, or whose parent exists when create=True), never the media cache or CutBridge folder."""
    if create:
        folder = absolute_path(value, label="arguments.workspace")
        if folder.exists():
            if not folder.is_dir():
                raise ToolError(f"arguments.workspace: path exists and is not a directory: {folder}")
        elif not folder.parent.is_dir():
            raise ToolError(f"arguments.workspace: parent directory does not exist: {folder.parent}")
    else:
        folder = absolute_path(value, directory=True, label="arguments.workspace")
    if not within_output_root(folder / "journal"):
        raise ToolError(f"arguments.workspace must be inside CUTBRIDGE_OUTPUT_ROOT ({os.environ.get('CUTBRIDGE_OUTPUT_ROOT')}).")
    for label, place in (("the media cache", bridge.media_cache()), ("the CutBridge folder", SERVER_ROOT)):
        if inside_dir(folder, place):
            raise ToolError(f"arguments.workspace cannot be inside {label} ({place}); choose a folder next to the edit.")
    return folder


def _listed_words(words):
    """A listing shows a case's user words cut to 160 characters; a cut is marked with its full length, and get returns the whole text."""
    text = str(words)
    if len(text) <= 160:
        return {"user_words": text}
    return {"user_words": text[:160] + "...", "user_words_truncated": True, "user_words_length": len(text)}


class Workspace:
    def __init__(self, folder, home):
        self.folder = folder
        self.journal = folder / "journal"
        self.documents = folder / "documents"
        first = self.journal / "000001.json"
        try:
            init = read_json(first, MAX_ENTRY)
        except FileNotFoundError:
            raise ToolError(f"{folder} is not a CutBridge direction workspace (no journal/000001.json); call action init.") from None
        except (OSError, ValueError, ToolError) as error:
            raise ToolError(f"{first} is unreadable ({type(error).__name__}); the workspace cannot be used.") from error
        if not isinstance(init, dict) or init.get("kind") != "init" or not re.fullmatch(ID_PATTERN, str(init.get("workspace"))):
            raise ToolError(f"{first} is not a workspace's first journal entry.")
        self.id = init["workspace"]
        self.head = home / "direction" / f"{self.id}.json"
        self.skipped = []   # journal numbers entries() could not read or that are missing: set by each read of the journal

    def lock(self):
        return file_lock(self.folder / LOCK, timeout=10)

    def entries(self):
        """Readable journal entries in order. Unreadable or misnamed files are skipped here; verify reports them. Parsed entries are
        reused while a file keeps its size and mtime, so a process reads only the entries another process added; callers do not change them.
        shortcut: an edit that keeps both size and mtime_ns is not seen by this cache, only by verify; upgrade if a tool restores mtimes."""
        cache = _JOURNAL_CACHE.setdefault(str(self.journal), {})
        found, names = [], set()
        listed = []
        with os.scandir(self.journal) as listing:   # DirEntry.stat reuses the listing's data on Windows: a scan, not a stat per file
            for item in listing:
                match = ENTRY_NAME.fullmatch(item.name)
                if match:
                    listed.append((item, int(match[1])))
        for item, number in listed:
            try:
                stat = item.stat()
            except OSError:
                continue
            names.add(item.name)
            hit = cache.get(item.name)
            if hit is not None and hit[0] == (stat.st_size, stat.st_mtime_ns):
                found.append((number, hit[1]))
                continue
            try:
                entry = read_json(self.journal / item.name, MAX_ENTRY)
            except (OSError, ValueError, ToolError):
                cache.pop(item.name, None)   # a partly written entry is read again on the next call
                continue
            if isinstance(entry, dict) and isinstance(entry.get("seq"), int):
                cache[item.name] = ((stat.st_size, stat.st_mtime_ns), entry)
                found.append((number, entry))
        for name in set(cache) - names:
            del cache[name]
        present = {number for number, _ in found}
        listed_numbers = {number for _, number in listed}
        # Entries that are listed but unreadable, and numbers missing below the newest: both are gaps in the journal's history.
        self.skipped = sorted((listed_numbers - present) | {n for n in range(1, max(listed_numbers, default=0) + 1) if n not in listed_numbers})
        return [entry for _, entry in sorted(found, key=lambda pair: pair[0])]

    def index(self):
        """Documents as the journal records them: type, hash, supersession and seal."""
        docs = {}
        for entry in self.entries():
            refs = entry.get("refs")
            first = refs[0] if isinstance(refs, list) and refs and isinstance(refs[0], str) else None
            previous = entry.get("supersedes") if isinstance(entry.get("supersedes"), str) else None
            if entry.get("kind") == "put" and first:
                docs[first] = {"type": entry.get("doc_type") if isinstance(entry.get("doc_type"), str) else None,
                               "hash": entry.get("hash"), "seq": entry["seq"],
                               **({"supersedes": previous} if previous else {})}
                if previous in docs:
                    docs[previous]["superseded_by"] = first
            elif entry.get("kind") in ("seal", "amend") and first in docs:
                docs[first]["sealed"] = {key: entry[key] for key in ("seq", "kind", "vegas", "timeline", "late") if key in entry}
        if self.skipped:   # a lost entry may hold a supersession or a seal: no document here claims a complete chain
            for info in docs.values():
                info["journal_gap"] = list(self.skipped)
        return docs

    def read(self, doc_id, info):
        """(document, modified_outside_cutbridge); document is None when the file is missing or unreadable."""
        try:
            document = read_json(self.documents / f"{doc_id}.json", MAX_DOCUMENT * 2)
            return document, digest(document) != info.get("hash")
        except (OSError, ValueError, ToolError):
            return None, True

    def items(self, docs):
        """Sub-item id -> (document id, collection, item), from documents not modified outside CutBridge."""
        found = {}
        for doc_id, info in docs.items():
            if info.get("type") not in SUB_ITEMS:
                continue
            document, modified = self.read(doc_id, info)
            if document is None or modified:
                continue
            for collection in SUB_ITEMS[info["type"]]:
                for item in document.get(collection, []):
                    if isinstance(item, dict) and isinstance(item.get("id"), str):
                        found[item["id"]] = (doc_id, collection, item)
        return found

    def append(self, fields, author):
        """Add the next entry, chained to the last one; the caller holds the lock."""
        names = sorted(int(match[1]) for match in map(ENTRY_NAME.fullmatch, os.listdir(self.journal)) if match)
        last = names[-1]
        try:
            previous = read_json(self.journal / f"{last:06d}.json", MAX_ENTRY)
        except (OSError, ValueError, ToolError) as error:
            raise ToolError(f"Journal entry {last} is unreadable ({type(error).__name__}); run action verify. Nothing was added.") from error
        entry = {"seq": last + 1, "prev_hash": digest(previous), "utc": timestamp(utc_now()), "author": author, **fields}
        try:
            head = read_json(self.head)
        except (OSError, ValueError, ToolError):
            head = None
        known = {key: head[key] for key in ("seq", "hash") if key in head} if isinstance(head, dict) else {}
        if known != {"seq": last, "hash": entry["prev_hash"]}:
            # Chaining onto an end the head copy does not know would hide an edit of the last entry: record the mismatch.
            entry["head_mismatch"] = known
        return _write_entry(self.journal, entry, self.head, self.id, self.folder)


def _write_entry(journal, entry, head, workspace, folder):
    if len(canonical(entry)) > MAX_ENTRY:
        raise ToolError(f"A journal entry holds at most {MAX_ENTRY} bytes; shorten its text.")
    write_json(journal / f"{entry['seq']:06d}.json", entry, replace=False)
    value = digest(entry)
    try:
        head.parent.mkdir(parents=True, exist_ok=True)
        write_json(head, {"workspace": workspace, "folder": str(folder), "seq": entry["seq"], "hash": value})
    except OSError as error:
        # The entry is written: reporting failure would invite a duplicate. verify reports the stale head.
        return {"seq": entry["seq"], "hash": value, "head_warning": f"The head copy could not be written ({type(error).__name__}); "
                                                                   "verify will report it until the next entry."}
    return {"seq": entry["seq"], "hash": value}


def new_id(taken=()):
    while True:
        value = uuid.uuid4().hex[:16]
        if value not in taken:
            return value


def init(folder, home, author):
    folder.mkdir(exist_ok=True)
    with file_lock(folder / LOCK, timeout=10):
        try:
            (folder / "journal").mkdir()
        except FileExistsError:
            if any((folder / "journal").iterdir()):   # an empty journal/ is what an init stopped before its first entry leaves
                raise ToolError(f"{folder} already holds a direction workspace (journal/ exists); nothing was changed.") from None
        (folder / "documents").mkdir(exist_ok=True)
        workspace = new_id()
        written = _write_entry(folder / "journal", {"seq": 1, "utc": timestamp(utc_now()), "author": author, "kind": "init",
                                                   "workspace": workspace}, home / "direction" / f"{workspace}.json", workspace, folder)
    return {"workspace": workspace, **written, "limit": LIMIT}


def schema(doc_type, version=None):
    """The schema a document of this type is written with (the last version unless one is named, envelope fields excluded)."""
    fields, required = LATER.get((doc_type, version or VERSIONS[doc_type][-1]), FIELDS[doc_type])
    return obj({"cutbridge_doc": HEADER, "supersedes": ID, "experimental": OPAQUE, **fields}, ("cutbridge_doc", *required))


def _declared(document):
    if not isinstance(document, dict) or not isinstance(document.get("cutbridge_doc"), dict):
        raise ToolError("arguments.document needs cutbridge_doc {type, version}.")
    header = validate(document["cutbridge_doc"], HEADER, "arguments.document.cutbridge_doc")
    return header["type"], header["version"]


def _validate_document(document):
    doc_type, version = _declared(document)
    if doc_type not in PUT_TYPES:
        raise ToolError(f"arguments.document: {doc_type} documents are written by CutBridge itself, not with put.")
    check_version(doc_type, version, "arguments.document", writing=True)
    server = [key for key in SERVER_FIELDS if key in document]
    if server:
        raise ToolError(f"arguments.document: {', '.join(server)} are written by the server; leave them out.")
    document = validate(document, schema(doc_type, version), "arguments.document")
    canonical(document)   # refuses NaN and unpaired surrogates, opaque objects included
    _rules(doc_type, document)
    return doc_type, document


def _ordered(span, label):
    if span["end"] <= span["start"]:
        raise ToolError(f"{label}.end must be greater than start (got start={span['start']}, end={span['end']}).")


def _rules(doc_type, document):
    """Rules within one document (no other file is read)."""
    label = "arguments.document"
    for index, item in enumerate(document.get("items", [])):
        where = f"{label}.items[{index}]"
        placed = {"frame", "time", "range", "roi"} & item.keys()
        if placed and "source" not in item:
            raise ToolError(f"{where}: {', '.join(sorted(placed))} need a source.")
        if item["kind"] in MOMENT_KINDS and ("source" not in item or not {"frame", "time"} & item.keys()):
            raise ToolError(f"{where}: a {item['kind']} needs a source and a frame or a time.")
        if "range" in item:
            _ordered(item["range"], f"{where}.range")
        if "roi" in item:
            validate_crop(item["roi"], f"{where}.roi")
    for index, sequence in enumerate(document.get("sequences", [])):
        _ordered(sequence["range"], f"{label}.sequences[{index}].range")
    if doc_type == "intention":
        named = [item["case"] for item in document.get("cases", [])]
        for index, item in enumerate(document.get("cases", [])):
            if item["treatment"] == "sets_aside" and "reason" not in item:
                raise ToolError(f"{label}.cases[{index}]: sets_aside needs a reason (why the case does not apply here).")
            if named.count(item["case"]) > 1:
                raise ToolError(f"{label}.cases[{index}]: case {item['case']} is named twice.")
    if doc_type == "kit":
        _kit_rules(document, label)
    for index, finding in enumerate(document.get("findings", [])):
        _ordered(finding["range"], f"{label}.findings[{index}].range")
        if finding["status"] == "integrity" and "declared_choice" in finding:
            raise ToolError(f"{label}.findings[{index}]: a declared choice cannot be an integrity error; use intent_gap or signal.")
    for index, appraisal in enumerate(document.get("appraisals", [])):
        comparison = appraisal.get("comparison")
        if comparison and comparison["preference"] not in comparison["pair"]:
            raise ToolError(f"{label}.appraisals[{index}].comparison.preference must be one of its pair.")
    if doc_type == "sketch" and "region" in document:
        _ordered(document["region"], f"{label}.region")
    if doc_type == "brief":   # since 1.5.0: impossible or incompatible facts of a brief version 2 (lot B)
        from .brief import rules as brief_rules
        brief_rules(document)


def _kit_rules(kit, label):
    """A kit's own rules: unique names, shares and margins that add up, token values as numbers or short strings, user values with a case."""
    palette = kit.get("palette", {}).get("colours", [])
    colours = [item["color"] for item in palette]
    if len(set(colours)) != len(colours):
        raise ToolError(f"{label}.palette.colours repeats a colour.")
    shares = [item["share"] for item in palette if "share" in item]
    if shares and sum(shares) > 1 + 1e-9:
        raise ToolError(f"{label}.palette shares add up to more than 1.")
    guides = kit.get("safe_zones", {})
    if guides.get("top", 0) + guides.get("bottom", 0) >= 1 or guides.get("left", 0) + guides.get("right", 0) >= 1:
        raise ToolError(f"{label}.safe_zones margins leave no picture.")
    names = [item["name"] for item in kit.get("tokens", [])]
    if len(set(names)) != len(names):
        raise ToolError(f"{label}.tokens repeats a name.")
    for index, item in enumerate(kit.get("tokens", [])):
        value = item["value"]
        if isinstance(value, bool) or not (isinstance(value, (int, float)) and math.isfinite(value) or isinstance(value, str) and 0 < len(value) <= 256):
            raise ToolError(f"{label}.tokens[{index}].value must be a number or a string of 256 characters at most.")
        if item["by"] == "user" and "case" not in item:
            raise ToolError(f"{label}.tokens[{index}]: by user needs case, the memory case that holds the user's own words.")
    looks = [item["name"] for item in kit.get("looks", [])]
    if len(set(looks)) != len(looks):
        raise ToolError(f"{label}.looks repeats a name.")
    if kit.get("by") == "user" and "case" not in kit:
        raise ToolError(f"{label}: by user needs case, the memory case that holds the user's own words.")


def _check_sources(document, cache):
    """Each item's file identity matches the disk and its times lie inside the media. Fails closed without ffprobe."""
    warnings = []
    for index, item in enumerate(document.get("items", [])):
        if "source" in item:
            warnings += _check_source(item, f"arguments.document.items[{index}]", cache)
    for index, reference in enumerate(document.get("references", [])):
        if "source" in reference:
            _check_identity(reference["source"], f"arguments.document.references[{index}].source")
    if "output" in document:
        _check_identity(document["output"], "arguments.document.output")
    return warnings


def _check_identity(source, label):
    path = absolute_path(source["path"], file=True, label=f"{label}.path")
    metadata = path.stat()
    if metadata.st_size != source["bytes"] or str(metadata.st_mtime_ns) != source["modified_ns"]:
        raise ToolError(f"{label} does not match the file on disk (bytes {metadata.st_size}, modified_ns \"{metadata.st_mtime_ns}\"): "
                        "the file changed or the identity is wrong. Nothing was stored.")
    return path


def _check_source(item, label, cache):
    path = _check_identity(item["source"], f"{label}.source")
    if not {"frame", "time", "range"} & item.keys():
        return []
    from . import media
    try:
        info = media.info(path, cache)
    except (ToolError, OSError, ValueError, KeyError, TypeError) as error:
        raise ToolError(f"{label}: the source's duration could not be read ({error if isinstance(error, ToolError) else type(error).__name__}), "
                        "so its times cannot be checked. Nothing was stored.") from error
    duration = info.get("duration")
    if not duration:
        raise ToolError(f"{label}: the source has no known duration, so its times cannot be checked. Nothing was stored.")
    video = next((stream for stream in info.get("streams", []) if stream.get("type") == "video"), None)
    variable = bool(video and video.get("variable_rate"))
    if "frame" in item:
        if variable:
            raise ToolError(f"{label}: the source has a variable frame rate; give time only (no frame).")
        if not video or not (video.get("nominal_fps") or video.get("fps")):
            raise ToolError(f"{label}: frame needs a video stream with a known rate; give time instead.")
        rate = Fraction(video.get("nominal_fps") or video["fps"]).limit_denominator(1001)
        start = Fraction(item["frame"]) / rate
        if start >= Fraction(duration):
            raise ToolError(f"{label}.frame {item['frame']} lies past the end of the source ({duration} s at {rate} fps).")
        if "time" in item and abs(Fraction(item["time"]) - start) > 1 / rate:
            raise ToolError(f"{label}: frame {item['frame']} ({float(start):.6f} s) and time {item['time']} disagree by more than one frame.")
    if "time" in item and item["time"] >= duration:
        raise ToolError(f"{label}.time {item['time']} lies past the end of the source ({duration} s).")
    if "range" in item and item["range"]["end"] > duration + 1e-6:
        raise ToolError(f"{label}.range ends past the end of the source ({duration} s).")
    return [f"{label}: variable frame rate source, located by time only."] if variable else []


def _current_timeline(docs):
    """Timeline declared by the latest sealed intention still in force, if any."""
    sealed = [info for info in docs.values() if info.get("type") == "intention" and "sealed" in info and "superseded_by" not in info]
    sealed.sort(key=lambda info: info["sealed"]["seq"])
    return sealed[-1]["sealed"].get("timeline") if sealed else None


def _check_references(doc_type, document, docs, load_items, amending, read):
    """Rules against the workspace: referenced ids exist and have the right type; timeline ranges fit. Sub-items are read only when a
    reference is not a document id, so a put that names only documents does not read every document again."""
    label, warnings = "arguments.document", []
    loaded = {}

    def items():
        if "items" not in loaded:
            loaded["items"] = load_items()
        return loaded["items"]

    previous = document.get("supersedes")
    if previous is not None:
        info = docs.get(previous)
        if info is None or info.get("type") != doc_type:
            raise ToolError(f"{label}.supersedes: no {doc_type} {previous} in this workspace.")
        if "superseded_by" in info:
            raise ToolError(f"{label}.supersedes: {previous} is already superseded by {info['superseded_by']}; supersede that one.")
        if doc_type in ("intention", "brief") and ("sealed" in info) != amending:   # a sealed brief changes only by amend (lot B)
            raise ToolError(f"{label}.supersedes: {previous} is sealed; use action amend." if not amending else
                            f"{label}.supersedes: {previous} is not sealed; amend applies to a sealed {doc_type} (use put).")
    elif amending:
        raise ToolError(f"{label}: amend needs supersedes, the sealed intention it replaces.")
    elif doc_type == "brief":   # one live brief per workspace: a second root would silently replace the budget and the newest brief
        # Between version 1 briefs the rule of 1.4 holds: a workspace that lives without version 2 stores another root, and the newest one counts.
        live = next((doc_id for doc_id, info in docs.items() if info.get("type") == "brief" and "superseded_by" not in info
                     and (document["cutbridge_doc"]["version"] > 1 or ((read(doc_id, info)[0] or {}).get("cutbridge_doc") or {}).get("version", 2) > 1)), None)
        if live:
            raise ToolError(f"{label}: brief {live} is still live; store this one with supersedes naming it (amend once it is sealed). Nothing was stored.")

    def need(value, where, types=None, collection=None):
        if value not in docs and value not in items():
            raise ToolError(f"{where}: {value} is not in this workspace.")
        if types and docs.get(value, {}).get("type") not in types:
            raise ToolError(f"{where}: {value} must be a {' or '.join(types)}.")
        if collection and (value not in items() or items()[value][1] != collection):
            raise ToolError(f"{where}: {value} is not one of the intentions' {collection}.")

    for index, target in enumerate(document.get("targets", [])):
        need(target, f"{label}.targets[{index}]")
    if "kit" in document:
        need(document["kit"], f"{label}.kit", ("kit",))
    if "intention" in document:   # a profile names the intention it was measured with
        need(document["intention"], f"{label}.intention", ("intention",))
    if doc_type == "intention" and "inputs" in document:
        need(document["inputs"]["brief"], f"{label}.inputs.brief", ("brief",))
    if doc_type == "sketch":
        need(document["proposal"], f"{label}.proposal", ("proposal",))
    for index, value in enumerate(document.get("compared", [])):
        need(value, f"{label}.compared[{index}]", ("proposal", "sketch"))
    timeline = _current_timeline(docs)
    for index, finding in enumerate(document.get("findings", []) if doc_type == "evaluation" else []):   # an audit's findings refer to no document
        where = f"{label}.findings[{index}]"
        for key, collection in (("sequence", "sequences"), ("declared_choice", "declared_choices")):
            if key in finding:
                need(finding[key], f"{where}.{key}", collection=collection)
        if finding["range"]["domain"] == "timeline":
            if timeline is None:
                warnings.append(f"{where}.range: no sealed intention declares the timeline length; range not checked.")
            elif finding["range"]["end"] > timeline["length"]:
                raise ToolError(f"{where}.range ends at frame {finding['range']['end']}, past the declared timeline ({timeline['length']} frames).")
    for index, appraisal in enumerate(document.get("appraisals", [])):
        for value in appraisal.get("comparison", {}).get("pair", []):
            need(value, f"{label}.appraisals[{index}].comparison.pair")
    return warnings


def _store(ws, doc_type, document, author, amending=False):
    """Validate against the workspace and write the document and its put entry; the caller holds the lock."""
    docs = ws.index()
    warnings = _check_references(doc_type, document, docs, lambda: ws.items(docs), amending, ws.read)
    doc_id = new_id(docs.keys() | {ws.id})   # item ids hold an underscore, so no 16-hex id can take one
    assigned = {}
    for collection, letter in SUB_ITEMS.get(doc_type, {}).items():
        if collection in document:
            document[collection] = [{"id": f"{doc_id}_{letter}{n}", **item} for n, item in enumerate(document[collection], 1)]
            assigned[collection] = [item["id"] for item in document[collection]]
    stored = {"cutbridge_doc": document.pop("cutbridge_doc"), "id": doc_id, "workspace": ws.id,
              "created_utc": timestamp(utc_now()), "author": author, **document}
    if doc_type == "brief":
        stored["media_transfer"] = media_transfer()[0]   # the user's setting when the brief was written, for the reader
    if len(canonical(stored)) > MAX_DOCUMENT:
        raise ToolError(f"A document holds at most {MAX_DOCUMENT} bytes; split it. Nothing was stored.")
    try:
        write_json(ws.documents / f"{doc_id}.json", stored, replace=False)
    except FileExistsError:
        raise ToolError(f"documents/{doc_id}.json already exists; nothing was overwritten. Retry.") from None
    value = digest(stored)
    written = ws.append({"kind": "put", "refs": [doc_id], "doc_type": doc_type, "hash": value,
                         **({"supersedes": stored["supersedes"]} if "supersedes" in stored else {})}, author)
    if "head_warning" in written:
        warnings.append(written["head_warning"])
    return {"id": doc_id, "type": doc_type, "hash": value, "seq": written["seq"],
            **({"assigned": assigned} if assigned else {}), **({"warnings": warnings} if warnings else {}), "docs": docs}


def _vegas(arguments, bridge):
    """What the seal records about VEGAS. Nothing is sent to VEGAS: the agent declares its latest get_project values."""
    declared = {key: arguments[key] for key in ("project_token", "expected_revision") if key in arguments}
    status = bridge.status()
    if not status.get("online"):
        return {"state": "disconnected", **({"declared_by": "agent", **declared} if declared else {})}
    if len(declared) < 2:
        raise ToolError("VEGAS is connected: pass project_token and expected_revision from your latest vegas_get_project. "
                        "The seal records them; nothing is sent to VEGAS.")
    return {"state": "connected", "declared_by": "agent", "project_token": declared["project_token"],
            "revision": declared["expected_revision"], "token_matches_heartbeat": status.get("project_token") == declared["project_token"]}


def _timeline(arguments, document):
    """The declared timeline, rate normalised as the effects engine does; required when the intention has sequences."""
    timeline = arguments.get("timeline")
    sequences = document.get("sequences", [])
    if timeline is None:
        if sequences:
            raise ToolError("This intention has sequences in timeline frames: pass timeline {rate, length} from vegas_get_project.")
        return None
    rate = Fraction(timeline["rate"]).limit_denominator(1001)
    for index, sequence in enumerate(sequences):
        if sequence["range"]["end"] > timeline["length"]:
            raise ToolError(f"sequences[{index}].range ends at frame {sequence['range']['end']}, past the timeline ({timeline['length']} frames).")
    return {"rate": f"{rate.numerator}/{rate.denominator}", "length": timeline["length"]}


def _seal_fields(arguments, document, bridge):
    vegas = _vegas(arguments, bridge)
    timeline = _timeline(arguments, document)
    return {"vegas": vegas, **({"timeline": timeline} if timeline else {})}


def _gate_proposal(ws, document):
    """A new direction or alternative proposal is optional work and counts one slot at once: refused once the limit of a version 2 brief is used
    up or unknown (a lost journal entry). A later version of a proposal adds no slot. A version 1 brief declares a budget that verify only
    reports, as in 1.4."""
    from .brief import _counted, _current_brief, _root, budget as brief_budget
    current = _current_brief(ws)[1]
    if not current or current["cutbridge_doc"]["version"] < 2:
        return
    rows, counted = brief_budget(ws)["budgets"], _counted(ws)
    root = _root(ws.index(), document["supersedes"]) if "supersedes" in document else None
    for kind, key in (("direction", "directions"), ("alternative", "alternatives")):
        if (kind == "direction" and document.get("scope") == "direction") or (kind == "alternative" and document.get("kind") == "alternative"):
            row = rows[key]
            if root in counted[kind]:   # a version of a proposal that has its slot; a new kind under an old id has none
                continue
            if row["exhausted"] or row.get("limit_known") is False:
                raise ToolError(f"Budget for {key} is exhausted or unknown ({row['used']} used, limit {row['limit']}): new optional work is refused. "
                                "Nothing was stored.")


def put(ws, document, author, cache):
    doc_type, document = _validate_document(document)
    warnings = _check_sources(document, cache)
    with ws.lock():
        if doc_type == "proposal":
            _gate_proposal(ws, document)
        result = _store(ws, doc_type, document, author)
    result.pop("docs")
    if warnings:
        result["warnings"] = warnings + result.get("warnings", [])
    return result


def seal(ws, doc_id, arguments, author, bridge):
    with ws.lock():
        docs = ws.index()
        info = docs.get(doc_id)
        if info is None or info.get("type") != "intention":
            raise ToolError(f"arguments.id: no intention {doc_id} in this workspace.")
        if "journal_gap" in info:   # an unreadable entry may hold this intention's seal or supersession
            raise ToolError(f"Intention {doc_id} cannot be sealed: journal entries {info['journal_gap']} are unreadable or missing, so its "
                            "seal and supersession state is unconfirmed. Run action verify first; nothing was sealed.")
        if "sealed" in info:
            raise ToolError(f"Intention {doc_id} is already sealed (journal entry {info['sealed']['seq']}); amend it instead.")
        if "superseded_by" in info:
            raise ToolError(f"Intention {doc_id} is superseded by {info['superseded_by']}; seal that one.")
        document, modified = ws.read(doc_id, info)
        if document is None or modified:
            raise ToolError(f"Intention {doc_id} was modified outside CutBridge or is unreadable; it cannot be sealed.")
        fields = _seal_fields(arguments, document, bridge)
        written = ws.append({"kind": "seal", "refs": [doc_id], **fields}, author)
    warnings = _mismatch(fields)
    return {"id": doc_id, **written, **fields, **({"warnings": warnings} if warnings else {})}


def amend(ws, document, arguments, author, bridge):
    doc_type, document = _validate_document(document)
    if doc_type != "intention":
        raise ToolError("amend applies to intentions; other documents change with put and supersedes.")
    fields = _seal_fields(arguments, document, bridge)
    with ws.lock():
        result = _store(ws, doc_type, document, author, amending=True)
        docs = result.pop("docs")
        previous = docs[document["supersedes"]]["sealed"]["seq"]
        # Late: an evaluation was recorded after the replaced intention was sealed (a server fact, not a declaration).
        after = sorted(doc for doc, info in docs.items() if info.get("type") == "evaluation" and (info.get("seq") or 0) > previous)
        fields["late"] = bool(after)
        written = ws.append({"kind": "amend", "refs": [result["id"], *after[:16]], **fields}, author)
    warnings = result.pop("warnings", []) + _mismatch(fields)
    return {**result, "seal_seq": written["seq"], **fields, **({"warnings": warnings} if warnings else {})}


def _mismatch(fields):
    if fields["vegas"].get("token_matches_heartbeat") is False:
        return ["project_token differs from the project VEGAS has open: the get_project values are stale or for another project."]
    return []


def get(ws, doc_id):
    docs = ws.index()
    info = docs.get(doc_id)
    if info is None:
        raise ToolError(f"arguments.id: no document {doc_id} in this workspace.")
    document, modified = ws.read(doc_id, info)
    if document is None:
        return {"id": doc_id, "modified_outside_cutbridge": True, "detail": "The document file is missing or unreadable."}
    header = document.get("cutbridge_doc") if isinstance(document, dict) else None
    if not isinstance(header, dict) or header.get("type") not in VERSIONS or not isinstance(header.get("version"), int):
        return {"id": doc_id, "modified_outside_cutbridge": True, "detail": "The document has no valid cutbridge_doc header."}
    check_version(header["type"], header["version"], f"document {doc_id}")
    return {"document": document, "modified_outside_cutbridge": modified,
            **{key: info[key] for key in ("sealed", "superseded_by") if key in info}}


def listing(ws, doc_type=None):
    docs = ws.index()
    return {"documents": [{"id": doc_id, **{key: info[key] for key in ("type", "seq", "supersedes", "superseded_by") if key in info},
                           **({"sealed": True} if "sealed" in info else {})}
                          for doc_id, info in docs.items() if doc_type in (None, info.get("type"))]}


def journal(ws, entry, author):
    entry = validate(entry, ENTRY, "arguments.entry")
    with ws.lock():
        docs = ws.index()
        items = ws.items(docs) if any(ref not in docs for ref in entry.get("refs", [])) else {}   # sub-items are read only when a ref needs them
        for index, ref in enumerate(entry.get("refs", [])):
            if ref not in docs and ref not in items:
                raise ToolError(f"arguments.entry.refs[{index}]: {ref} is not in this workspace.")
        return ws.append(entry, author)


def verify(ws, bridge):
    """Check the chain, the head copy and every journaled document, then report the conventions' coherence. Reports; never repairs."""
    problems, previous, expected, last = [], None, 1, 0
    numbered = []
    for path in ws.journal.iterdir():
        match = ENTRY_NAME.fullmatch(path.name)
        if match:
            numbered.append((int(match[1]), path))
        else:
            problems.append(f"journal/{path.name} is not a journal entry name.")
    for number, path in sorted(numbered):
        if number != expected:
            problems.append(f"Journal entries {expected} to {number - 1} are missing." if number > expected + 1 else f"Journal entry {expected} is missing.")
        try:
            entry = read_json(path, MAX_ENTRY)
            if not isinstance(entry, dict):
                raise ValueError("not an object")
            current = digest(entry)
        except (OSError, ValueError, ToolError) as error:
            problems.append(f"Journal entry {number} is unreadable ({type(error).__name__}).")
            previous, expected, last = None, number + 1, number
            continue
        if entry.get("seq") != number:
            problems.append(f"Journal entry {number} says seq {entry.get('seq')!r}: it was moved or renumbered.")
        if number > 1 and entry.get("prev_hash") != previous:
            problems.append(f"Journal entry {number} does not follow entry {number - 1} (an entry was edited, inserted, removed or reordered).")
        if "head_mismatch" in entry:
            problems.append(f"Journal entry {number} was added while the journal's end differed from the head copy (entry {number - 1} "
                            "was edited or added outside CutBridge, or an earlier head copy failed to write).")
        previous, expected, last = current, number + 1, number
    try:
        head = read_json(ws.head)
    except FileNotFoundError:
        head = None
        problems.append(f"The head copy is missing ({ws.head}).")
    except (OSError, ValueError, ToolError) as error:
        head = None
        problems.append(f"The head copy is unreadable ({type(error).__name__}).")
    if isinstance(head, dict) and (head.get("seq") != last or head.get("hash") != previous):
        problems.append(f"The journal ends at entry {last} but the head copy records entry {head.get('seq')} with another hash "
                        "(the last entries were edited or removed).")
    docs = ws.index()
    for doc_id, info in docs.items():
        document, modified = ws.read(doc_id, info)
        if document is None:
            problems.append(f"Document {doc_id} is missing or unreadable.")
        elif modified:
            problems.append(f"Document {doc_id} was modified outside CutBridge.")
    if not ws.documents.is_dir():
        problems.append("The documents folder is missing.")
    for path in ws.documents.iterdir() if ws.documents.is_dir() else ():
        match = DOCUMENT_NAME.fullmatch(path.name)
        if not match or match[1] not in docs:
            problems.append(f"documents/{path.name} has no journal entry: a write was interrupted, or the file was added by hand. It is not part of the workspace. "
                            "Move it out of the documents folder to clear this; nothing else refers to it.")
    return {"ok": not problems, "entries": last, "documents": len(docs), "problems": problems, "limit": LIMIT,
            "coherence": _coherence(ws, docs, bridge)}


BAKED_CLIP = re.compile(r".+\.fx-[0-9a-f]{12}\.mp4")   # the only files whose receipt verify reads (fx.plan_bake names them)
JOB_ID = re.compile(r"[0-9a-f]{32}")
ENVELOPE = ("id", "workspace", "created_utc", "author", "media_transfer", "supersedes")   # what differs between workspaces


def kit_digest(kit):
    """Identity of a kit's content, the same in every workspace it is put into (the envelope and supersession left out)."""
    return digest({key: value for key, value in kit.items() if key not in ENVELOPE})


def _coherence(ws, docs, bridge):
    """What can be checked of the conventions (docs/art-direction.md, Recipes, Look kits, Memory), from documents not superseded
    nor modified outside CutBridge. Reports numbers and names, never refuses; ok stays about integrity."""
    current = {}
    for doc_id, info in docs.items():
        document, modified = ws.read(doc_id, info)
        if "superseded_by" not in info and isinstance(document, dict) and not modified:
            current[doc_id] = (info.get("type"), document)
    of = lambda kind: [(doc_id, document) for doc_id, (doc_type, document) in current.items() if doc_type == kind]
    tokens, cases = set(), []
    for doc_id, document in of("intention"):
        fx = document.get("fx")
        if isinstance(fx, dict) and isinstance(fx.get("tokens"), dict):
            tokens |= fx["tokens"].keys()
            for name, token in fx["tokens"].items():
                if isinstance(token, dict) and token.get("by") == "user":   # the user's own value: a memory case must hold their words
                    case = token.get("case")
                    status = ("not_named" if not isinstance(case, str) or not re.fullmatch(ID_PATTERN, case) else
                              "found" if (memory_folder(bridge, create=False) / f"{case}.json").is_file() else "missing")
                    cases.append({"intention": doc_id, "token": name, **({"case": case} if status != "not_named" else {}), "status": status})
    kits = dict(of("kit"))
    intentions = sorted(of("intention"), key=lambda pair: docs[pair[0]]["seq"])
    looks = {}   # look name -> (kit id, chain), from the kits the current intentions adopt
    for doc_id, document in intentions:
        if document.get("kit") in kits:
            for look in kits[document["kit"]].get("looks", []):
                looks.setdefault(look["name"], (document["kit"], look["chain"]))
    bindings = [{"proposal": doc_id, **_binding(document["experimental"]["binding"], tokens, bridge, looks)} for doc_id, document in of("proposal")
                if isinstance(document.get("experimental"), dict) and "binding" in document["experimental"]]
    sketches = dict(of("sketch"))
    comparisons = []
    for _, document in of("evaluation"):
        for appraisal in document.get("appraisals", []):
            pair = appraisal.get("comparison", {}).get("pair", [])
            if len(pair) == 2 and all(item in sketches for item in pair):
                first, second = (sketches[item] for item in pair)
                row = {"pair": pair, "same_region": first.get("region") == second.get("region")}
                shapes = [_shape(sketch["output"]["path"], bridge) for sketch in (first, second)]
                if None not in shapes:   # an unreadable file says nothing about its shape: the key is then absent
                    row["same_shape"] = shapes[0] == shapes[1]
                comparisons.append(row)
    discarded = []
    for doc_id, document in of("sketch"):
        proposal = document.get("proposal")
        while proposal in docs and "superseded_by" in docs[proposal]:   # the decision is in the proposal's last version
            proposal = docs[proposal]["superseded_by"]
        if proposal in current and current[proposal][1].get("status") == "discarded":
            path = document["output"]["path"]
            try:
                size = Path(path).stat().st_size if within_output_root(Path(path)) else None
            except OSError:
                size = None
            discarded.append({"id": doc_id, "path": path, "bytes": size})
    briefs = of("brief")
    declared = briefs[-1][1].get("budget", {}) if briefs else {}
    recorded = {"directions": sum(1 for _, document in of("proposal") if document.get("scope") == "direction"), "sketches": len(sketches)}
    result = {"kits": _kits(kits, intentions, of("profile"), docs, bridge), "bindings": bindings, "cases": cases, "comparisons": comparisons,
              "discarded_sketches": discarded, "budget": {name: {"declared": declared.get(name), "recorded": count} for name, count in recorded.items()}}
    if intentions:   # the intention in force: the latest by sequence number that is not superseded
        doc_id, document = intentions[-1]
        result["memory"] = _memory(doc_id, document, bridge)
    return result


def _kits(kits, intentions, profiles, docs, bridge):
    """Per kit: the intentions that adopt it, the comparisons with their profiles, the tokens. A kit no intention adopts is listed too."""
    out = []
    for kit_id, kit in sorted(kits.items()):
        adopters = [doc_id for doc_id, document in intentions if document.get("kit") == kit_id]
        entry = {"kit": kit_id, "digest": kit_digest(kit), "adopted_by": adopters}
        if not adopters:
            entry["note"] = "no current intention adopts this kit"
        entry["measures"], entry["tokens"] = [], []
        for intention_id in adopters:
            entry["measures"] += _measures(kit, intention_id, profiles, docs)
            entry["tokens"] += _tokens(kit, intention_id, dict(intentions)[intention_id])
        declared = [key for key in ("subtitles", "safe_zones") if key in kit]
        if declared:
            entry["declared_only"] = declared   # written, never measured: no measure of these exists
        out.append(entry)
    return out


def _measures(kit, intention_id, profiles, docs):
    """One comparison per target file: its latest profile made with this intention. A profile without an intention is a reference: not compared."""
    latest = {}
    for doc_id, document in profiles:
        if document.get("intention") == intention_id:
            target = document["target"]["path"]
            if target not in latest or docs[doc_id]["seq"] > docs[latest[target][0]]["seq"]:
                latest[target] = (doc_id, document)
    if not latest:
        return [{"intention": intention_id, "absent": "no profile was measured with this intention"}]
    rows = []
    for doc_id, document in latest.values():
        whole = document.get("summaries", {}).get("whole", {})
        row = {"intention": intention_id, "profile": doc_id}
        if "palette" in kit:
            row["palette"] = _palette(kit, whole)
        if "rhythm" in kit:
            row["rhythm"] = _rhythm(kit, whole)
        if "loudness" in kit:
            row["loudness"] = _loudness(kit, document)
        rows.append(row)
    return rows


def _rgb(colour):
    return tuple(int(colour[at:at + 2], 16) for at in (1, 3, 5))


def _palette(kit, whole):
    """Each target colour: the distance (RGB) to the nearest colour of the profile's palette, and that colour's share."""
    measured = whole.get("palette")
    if not measured:
        return {"absent": "profile has no palette (measure it with picture: true)"}
    rows = []
    for item in kit["palette"]["colours"]:
        target = _rgb(item["color"])
        near = min(measured, key=lambda found: math.dist(target, _rgb(found["color"])))
        row = {"color": item["color"], "nearest": near["color"], "distance": round(math.dist(target, _rgb(near["color"])), 1),
               "share_measured": near["share"]}
        if "share" in item:
            row["share_target"] = item["share"]
        rows.append(row)
    return {"colours": rows, "tolerance_distance": kit["palette"]["tolerance_distance"]}


def _rhythm(kit, whole):
    target = kit["rhythm"]["average_shot_seconds"]
    measured = whole.get("average_shot_seconds")
    if measured is None:
        return {"absent": "profile has no average shot (measure it with picture: true)"}
    return {"average_shot_seconds": {"target": target, "measured": measured, "difference": round(measured - target, 2)},
            "tolerance_seconds": kit["rhythm"]["tolerance_seconds"]}


def _loudness(kit, profile):
    """Against the integrated loudness the profile's ebur128 pass gives (tracks.loudness.integrated_lufs); never the momentary median."""
    target = kit["loudness"]["integrated_lufs"]
    measured = profile.get("tracks", {}).get("loudness", {}).get("integrated_lufs")
    if measured is None:
        return {"absent": "profile has no integrated loudness (measured before this field, or no sound)"}
    return {"integrated_lufs": {"target": target, "measured": measured, "difference": round(measured - target, 1)},
            "tolerance_lu": kit["loudness"]["tolerance_lu"]}


def _tokens(kit, intention_id, intention):
    """Each token of the kit against the intention's own value for that name (a name the intention does not declare is said so)."""
    fx = intention.get("fx") if isinstance(intention.get("fx"), dict) else {}
    declared = fx.get("tokens") if isinstance(fx.get("tokens"), dict) else {}
    rows = []
    for item in kit.get("tokens", []):
        mine = declared.get(item["name"])
        if isinstance(mine, dict):
            rows.append({"token": item["name"], "intention": intention_id, "kit_value": item["value"], "intention_value": mine.get("value"),
                         "differs": mine.get("value") != item["value"]})
        else:
            rows.append({"token": item["name"], "intention": intention_id, "declared": False})
    return rows


def _memory(intention_id, intention, bridge):
    """The user's always-cases against the intention in force: follows, sets_aside (with its reason) or not named. Ids and treatments only."""
    folder = memory_folder(bridge, create=False)
    always, other = [], {}
    if folder.is_dir():
        from . import preferences
        cases, _ = preferences.load_cases(folder)   # supersession is derived there: a replaced case is not in force
        for case_id, case in sorted(cases.items()):
            if re.fullmatch(ID_PATTERN, case_id) and case.get("status", "active") == "active":   # not in force: disabled or superseded
                if case.get("applies_to") == "always":
                    always.append((case_id, case))
                else:
                    other[case_id] = case.get("applies_to")
    named = {item["case"]: item for item in intention.get("cases", [])}
    rows = []
    for case_id, case in always:
        item = named.pop(case_id, None)
        row = {"case": case_id, "treatment": item["treatment"] if item else None}
        if item and item["treatment"] == "sets_aside":
            row["reason"] = item["reason"]
        if intention.get("created_utc") and str(case.get("created_utc", "")) > intention["created_utc"]:
            row["created_after_intention"] = True   # a case added after the intention was written is not read as ignored
        rows.append(row)
    rest = [{"case": case_id, "treatment": item["treatment"], **({"applies_to": other[case_id]} if case_id in other else {"missing": True})}
            for case_id, item in named.items()]
    return {"intention": intention_id, "always": rows, "named_other": rest}


def _shape(path, bridge):
    """(width, height, rate) of a file's first video stream, or None when it cannot be read."""
    from . import media
    try:
        video = next(stream for stream in media.info(Path(path), bridge.media_cache())["streams"] if stream["type"] == "video")
        return video.get("width"), video.get("height"), video.get("nominal_fps") or video.get("fps")
    except (StopIteration, ToolError, OSError, KeyError, TypeError):
        return None


def _binding(binding, tokens, bridge, looks):
    """Token names the intentions do not declare; for each applied entry whether its bake receipt or VEGAS reply says so; and, for a
    bake whose token names a look of an adopted kit, the receipt's chain against the look."""
    lists = [binding.get(key, []) for key in ("applies", "exceptions", "applied")] if isinstance(binding, dict) else None
    if lists is None or not all(isinstance(value, list) for value in lists):
        return {"binding_unreadable": True}
    applies, exceptions, applied = lists
    names = [*applies, *(item.get("token") if isinstance(item, dict) else None for item in exceptions)]
    if not all(isinstance(name, str) for name in names):
        return {"binding_unreadable": True}
    resolved = binding.get("resolved") if isinstance(binding.get("resolved"), dict) else {}
    rows, compared = [], []
    for entry in applied:
        row, chain = _applied(entry, resolved, bridge)
        rows.append(row)
        if "bake_key" in row:
            for token in (name for name in applies if name in looks):
                kit_id, look = looks[token]
                if chain is None:
                    reason = "the receipt holds no readable chain" if row["status"] == "verified" else row["status"]
                    compared.append({"token": token, "kit": kit_id, "output": row.get("output"), "absent": reason})
                else:
                    compared.append({"token": token, "kit": kit_id, "output": row.get("output"), **_look(look, chain, bridge.home)})
    return {"unknown_tokens": sorted(set(names) - tokens), "applied": rows, **({"looks": compared} if compared else {})}


def _expected(look, home):
    """A look's chain as the bake would resolve it: each effect's full values. The pseudo effect lut keeps its own params."""
    from . import fx
    out = []
    for entry in look:
        if entry["effect"] == "lut":
            out.append({"effect": "lut", "anchor_frame": entry.get("anchor_frame", 0), "params": entry.get("params", {})})
        else:
            item = fx.resolve_chain([entry], home)[0]
            out.append({"effect": item["effect"]["name"], "anchor_frame": item["anchor_frame"], "params": item["values"]})
    return out


def _look(look, chain, home):
    """{effects: [...]} with [look, bake] pairs for every parameter that differs, or {absent: reason}. Numbers and names only."""
    try:
        expected = _expected(look, home)
    except ToolError as error:
        return {"absent": f"the look does not resolve: {error}"}
    names = [item["effect"] for item in expected]
    got_names = [item.get("effect") for item in chain]
    if names != got_names:
        return {"absent": f"the bake's effects are {got_names}, the look's are {names}"}
    effects = []
    for want, got in zip(expected, chain):
        row = {"effect": want["effect"], "anchor_frame": [want["anchor_frame"], got.get("anchor_frame")]}
        if want["effect"] == "lut":
            row["lut"] = _lut(want["params"].get("path"), got.get("params", {}).get("sha256"))
        else:
            row["params"] = {name: [value, got.get("params", {}).get(name)] for name, value in want["params"].items()
                             if value != got.get("params", {}).get(name)}
        effects.append(row)
    return {"effects": effects}


def _lut(path, recorded):
    """The LUT's sha256 on disk and in the receipt, when both exist (compared as numbers by the reader). The file is read by the bake's
    own rules: a document names the path, and a network path must be refused before anything opens it."""
    from .fx import read_lut
    try:
        on_disk = read_lut(path, "the look's LUT")["sha256"] if isinstance(path, str) else None
    except (ToolError, OSError) as error:
        return {"absent": str(error) if isinstance(error, ToolError) else "the look's LUT file cannot be read"}
    if on_disk is None:
        return {"absent": "the look's LUT has no path"}
    if not isinstance(recorded, str):
        return {"absent": "the receipt holds no sha256 of the LUT"}
    return {"sha256": [on_disk, recorded]}


def _applied(entry, resolved, bridge):
    """(row, chain): the row says what the receipt or reply shows; chain is the bake receipt's chain when it was read, else None."""
    if not isinstance(entry, dict):
        return {"status": "unreadable"}, None
    if "bake_key" in entry:
        output = entry.get("output")
        found = {"output": output, "bake_key": entry["bake_key"]}
        # Only a baked clip's receipt, at an absolute path inside CUTBRIDGE_OUTPUT_ROOT when it is set: a document names the path.
        if not (isinstance(output, str) and BAKED_CLIP.fullmatch(Path(output).name) and Path(output).is_absolute()
                and within_output_root(Path(output))):
            return {**found, "status": "not_checked"}, None
        try:
            receipt = read_json(Path(output).with_suffix(".json"), MAX_DOCUMENT)
        except FileNotFoundError:
            return {**found, "status": "receipt_missing"}, None
        except (OSError, ValueError, ToolError):
            return {**found, "status": "receipt_unreadable"}, None
        if not isinstance(receipt, dict) or receipt.get("key") != entry["bake_key"]:
            return {**found, "status": "key_mismatch"}, None
        differs = "chain" in resolved and resolved["chain"] != receipt.get("chain")
        chain = receipt.get("chain")
        if not (isinstance(chain, list) and all(isinstance(item, dict) and isinstance(item.get("params"), dict) for item in chain)):
            chain = None   # written by hand: nothing to compare
        return {**found, "status": "verified", **({"chain_differs": True} if differs else {})}, chain
    if "job_id" in entry:
        job = entry["job_id"]
        found = {"job_id": job, "revision_after": entry.get("revision_after")}
        if not isinstance(job, str) or not JOB_ID.fullmatch(job):
            return {**found, "status": "not_checked"}, None
        try:
            reply = read_json(bridge.home / "responses" / f"{job}.json")
        except (OSError, ValueError, ToolError):
            return {**found, "status": "unverifiable"}, None   # replies can be cleaned from the mailbox
        result = reply.get("result") if isinstance(reply, dict) and isinstance(reply.get("result"), dict) else {}
        if reply.get("state") == "completed" and entry.get("revision_after") in (result.get("revision"), result.get("revision_after")):
            return {**found, "status": "verified"}, None
        return {**found, "status": "mismatch", "state": reply.get("state") if isinstance(reply, dict) else None}, None
    return {"status": "unreadable"}, None


def export(ws, ids):
    """C1 Moment forms for material items, as the effects engine reads them (plan section 8)."""
    docs = ws.index()
    items = ws.items(docs)
    moments = []
    for index, item_id in enumerate(ids):
        found = items.get(item_id)
        if found is None or found[1] != "items" or found[2].get("kind") not in MOMENT_KINDS:
            raise ToolError(f"arguments.ids[{index}]: {item_id} is not a moment, candidate or hook of an unmodified material document.")
        item = found[2]
        form = {"v": 1, "id": item_id, "source": {key: item["source"][key] for key in ("path", "bytes", "modified_ns")}}
        form.update({"frame": item["frame"]} if "frame" in item else {"time": item["time"]})
        if "roi" in item:
            form["roi"] = item["roi"]
        moments.append(form)
    return {"moments": moments}


def current_intention(ws):
    """(id, intention, kit id, kit) of the intention in force: the latest that is neither superseded nor modified outside
    CutBridge; kit is None when it adopts none that can be read. None without an intention."""
    docs = ws.index()
    for doc_id, info in sorted(docs.items(), key=lambda pair: -pair[1]["seq"]):
        if info.get("type") == "intention" and "superseded_by" not in info:
            document, modified = ws.read(doc_id, info)
            if document is None or modified:
                continue
            kit_id = document.get("kit")
            kit, altered = ws.read(kit_id, docs[kit_id]) if kit_id in docs else (None, True)
            return doc_id, document, kit_id, None if altered else kit
    return None


def identity(path):
    metadata = Path(path).stat()
    return {"path": str(path), "bytes": metadata.st_size, "modified_ns": str(metadata.st_mtime_ns)}


def put_server(ws, doc_type, fields, author):
    """Store a document CutBridge itself wrote (profile), under the same checks as put."""
    with ws.lock():
        return put_server_locked(ws, doc_type, fields, author)


def put_server_locked(ws, doc_type, fields, author):
    """Caller owns the workspace lock across lookup and publication of related documents."""
    document = validate({"cutbridge_doc": {"type": doc_type, "version": VERSIONS[doc_type][-1]}, **fields}, schema(doc_type), "document")
    canonical(document)
    result = _store(ws, doc_type, document, author)
    result.pop("docs")
    return result


def profile_call(bridge, arguments, author):
    """cutbridge_profile: measure a file; with a workspace, store the result as a profile document."""
    from . import media, profiles
    path, cache = Path(arguments["path"]), bridge.media_cache()
    ws = Workspace(workspace_folder(arguments["workspace"], bridge), bridge.home) if "workspace" in arguments else None
    meta = media.info(path, cache)
    video = profiles._video(meta)   # an unusable file is refused before any work
    rate = profiles.nominal_rate(video)
    sequences = ()
    if "intention" in arguments:
        info = ws.index().get(arguments["intention"])
        if info is None or info.get("type") != "intention" or "timeline" not in info.get("sealed", {}):
            raise ToolError(f"arguments.intention: no intention {arguments['intention']} sealed with a timeline in this workspace.")
        document, modified = ws.read(arguments["intention"], info)
        if document is None or modified:
            raise ToolError(f"Intention {arguments['intention']} was modified outside CutBridge or is unreadable.")
        sequences = profiles.sequences_in_file(document, info["sealed"]["timeline"], rate, arguments.get("region_start", 0))
    target = identity(path)

    def measure():
        return {"target": target, **profiles.profile(path, cache, arguments.get("threshold"), arguments.get("music"), sequences, arguments.get("picture", False))}

    def store(result):
        if ws is not None:
            try:
                fields = {key: result[key] for key in ("target", "rate", "tracks", "summaries", "measures")}
                if "intention" in arguments:   # verify compares the kit the intention adopts with the profiles made with it
                    fields["intention"] = arguments["intention"]
                stored = put_server(ws, "profile", fields, author)
            except ToolError as error:   # the measurement stands (and is cached); say why it is not in the workspace
                result["not_stored"] = str(error)
            else:
                result.update(id=stored["id"], seq=stored["seq"])
        return result
    if arguments.get("background"):
        return bridge.profile_job(measure, store, profiles.job_seconds(meta, video, arguments.get("music"), arguments.get("picture", False)))
    return store(measure())


REACH = ("this_video", "similar_context", "always")   # a case is narrowed towards the start of this list, never widened
MEMORY_ACTIONS = {"add": (("case",), ()), "list": ((), ("scope", "applies_to", "keywords")), "get": (("id",), ()), "narrow": (("id", "applies_to"), ()),
                  "delete": (("id",), ()), "export": (("ids",), ()),
                  "resolve": ((), ("context", "instruction", "keywords", "limit", "offset")), "outcome": (("outcome",), ()),
                  "disable": (("id",), ()), "enable": (("id",), ()), "patterns": ((), ()), "library": (("workspace",), ("context",))}
PREFERENCE_ACTIONS = ("resolve", "outcome", "disable", "enable", "patterns", "library")   # preferences.py: reads, lifecycle and the library


def memory_folder(bridge, *, create=True):
    """The user's memory: CUTBRIDGE_MEMORY, else memory/ beside the mailbox folder (like the effects folder)."""
    value = os.environ.get("CUTBRIDGE_MEMORY")
    folder = absolute_path(value, trusted=True, label="CUTBRIDGE_MEMORY") if value else bridge.home.parent / "memory"
    if create:
        folder.mkdir(parents=True, exist_ok=True)
    return folder


def fold(text):
    """Text for a search: no accents, no capitals (NFKD, combining marks dropped, casefold)."""
    return "".join(char for char in unicodedata.normalize("NFKD", str(text)) if not unicodedata.combining(char)).casefold()


def searchable(case):
    """What a keyword is searched in: the user's words, the context, the item and the changes. Read here, never returned whole."""
    changes = json.dumps(case["changes"], ensure_ascii=False) if "changes" in case else ""
    return fold("\n".join(str(case.get(key, "")) for key in ("user_words", "context", "item_id")) + "\n" + changes)


def _case(folder, case_id):
    try:
        return read_json(folder / f"{case_id}.json", MAX_DOCUMENT * 2)
    except FileNotFoundError:
        raise ToolError(f"arguments.id: no case {case_id} in the memory.") from None
    except (OSError, ValueError, ToolError) as error:
        raise ToolError(f"Case {case_id} is unreadable ({type(error).__name__}).") from error


def memory_call(bridge, arguments, author):
    """cutbridge_memory: the user's feedback in their own words. Capture only: nothing here uses a case to decide."""
    action = arguments["action"]
    required, optional = MEMORY_ACTIONS[action]
    given = arguments.keys() - {"action"}
    if not set(required) <= given or given - set(required) - set(optional):
        raise ToolError(f"action {action} takes {', '.join([*required, *(key + '?' for key in optional)]) or 'nothing else'}.")
    folder = memory_folder(bridge, create=False)
    if action in PREFERENCE_ACTIONS:
        from . import preferences
        return preferences.call(bridge, action, arguments)
    if action == "add":
        case = arguments["case"]
        doc_type, version = _declared(case)
        if doc_type != "case":
            raise ToolError("arguments.case must be a case document (cutbridge_doc type case).")
        check_version(doc_type, version, "arguments.case", writing=True)
        server = [key for key in SERVER_FIELDS if key in case]
        if server:
            raise ToolError(f"arguments.case: {', '.join(server)} are written by the server; leave them out.")
        case = validate(case, schema("case", version), "arguments.case")
        effect = case.get("scope") == "effect_item"
        if effect != ("item_id" in case and "decision" in case) or (not effect and {"item_id", "decision", "changes"} & case.keys()):
            raise ToolError("arguments.case: scope effect_item takes item_id and decision (and changes?); other scopes take none of them.")
        canonical(case)
        case_id = new_id({path.stem for path in folder.glob("*.json")} if folder.is_dir() else set())
        stored = {"cutbridge_doc": case.pop("cutbridge_doc"), "id": case_id, "created_utc": timestamp(utc_now()), "author": author,
                  "applies_to": "this_video", **case}
        if len(canonical(stored)) > MAX_DOCUMENT:
            raise ToolError(f"A case holds at most {MAX_DOCUMENT} bytes; nothing was stored.")
        from . import preferences   # checks the version 2 rules and any supersession before the folder is created
        return {"id": case_id, "applies_to": stored["applies_to"], "folder": str(folder), **preferences.add(folder, stored, case_id)}
    if action == "list":
        cases = []
        warnings = []
        if folder.is_dir():
            for path in sorted(folder.glob("*.json")):
                try:
                    case = read_json(path, MAX_DOCUMENT * 2)
                except ToolError as error:
                    warnings.append(f"{path.name}: skipped ({error}).")
                    continue
                except (OSError, ValueError) as error:
                    warnings.append(f"{path.name}: skipped ({type(error).__name__}).")
                    continue
                if not isinstance(case, dict):
                    warnings.append(f"{path.name}: skipped (not a JSON object).")
                    continue
                if not isinstance(case.get("id"), str):
                    warnings.append(f"{path.name}: skipped (no case id).")
                    continue
                if arguments.get("scope") in (None, case.get("scope")) and arguments.get("applies_to") in (None, case.get("applies_to")) \
                        and all(fold(word) in searchable(case) for word in arguments.get("keywords", [])):
                    cases.append({key: case[key] for key in ("id", "scope", "applies_to", "created_utc", "item_id", "kind", "status", "subject",
                                                              "parameter", "value", "outcome", "superseded_by") if key in case}
                                 | _listed_words(case.get("user_words", "")))
        if not os.environ.get("CUTBRIDGE_MEMORY"):
            mismatch = bridge.status().get("home_mismatch")
            if mismatch:
                others, seen = [], set()
                for key in ("extension_home", "heartbeat_home"):
                    other = mismatch.get(key)
                    if other:
                        norm = os.path.normcase(os.path.normpath(other))
                        if norm not in seen:
                            seen.add(norm)
                            others.append(other)
                if others:
                    candidates = ", ".join(str(Path(other).parent / "memory") for other in others)
                    warnings.append(f"Memory follows the CutBridge home (CUTBRIDGE_MEMORY is not set), and the connector home differs "
                                    f"({', '.join(others)}); earlier cases may live in {candidates}. Set CUTBRIDGE_MEMORY to pin one folder.")
                elif mismatch.get("sidecar_error"):
                    warnings.append(f"Memory follows the CutBridge home (CUTBRIDGE_MEMORY is not set), and CutBridge.home could not be read "
                                    f"({mismatch['sidecar_error']}); earlier cases may live beside another mailbox. Set CUTBRIDGE_MEMORY to pin one folder.")
                else:
                    warnings.append("Memory follows the CutBridge home (CUTBRIDGE_MEMORY is not set), and the connector home configuration has a mismatch; "
                                    "earlier cases may live beside another mailbox. Set CUTBRIDGE_MEMORY to pin one folder.")
        if cases:
            from . import preferences
            replaced = preferences.replacements(preferences.load_cases(folder)[0])
            for row in cases:
                if row["id"] in replaced:
                    row.update(status="superseded", superseded_by=replaced[row["id"]])
        return {"cases": cases, "folder": str(folder), **({"warnings": warnings} if warnings else {})}
    if action == "get":
        from . import preferences
        return {"case": preferences.current(folder, arguments["id"])}
    if action == "narrow":
        from . import preferences
        return preferences.narrow(folder, arguments["id"], arguments["applies_to"])
    if action == "delete":
        from . import preferences
        return preferences.delete(folder, arguments["id"])
    forms = []
    for index, case_id in enumerate(arguments["ids"]):
        case = _case(folder, case_id)
        if case.get("scope") != "effect_item":
            raise ToolError(f"arguments.ids[{index}]: case {case_id} is not about an effect item; only those export as C5.")
        form = {"v": 1, "item_id": case.get("item_id"), "decision": case.get("decision"), "notes": case.get("user_words"),
                **({"changes": case["changes"]} if "changes" in case else {})}
        forms.append(review_form(form, by_agent=False))   # the user's own words: accept is theirs to give
    return {"reviews": forms}


def call(bridge, name, arguments, author=None):
    author = author or {"agent": "cli"}
    if name == "cutbridge_profile":
        return profile_call(bridge, arguments, author)
    if name == "cutbridge_memory":
        return memory_call(bridge, arguments, author)
    action = arguments["action"]
    required, optional = ACTIONS[action]
    given = arguments.keys() - {"action", "workspace"}
    if not set(required) <= given or given - set(required) - set(optional):
        allowed = list(required) + [f"{key}?" for key in optional]
        raise ToolError(f"action {action} takes workspace{''.join(', ' + key for key in allowed)}.")
    if action == "schema":   # describes a type; the workspace is checked as a path, never opened
        absolute_path(arguments["workspace"], label="arguments.workspace")
        doc_type = arguments["type"]
        return {"type": doc_type, "version": VERSIONS[doc_type][-1], "schema": schema(doc_type),
                "server_fields": [key for key in SERVER_FIELDS if key != "media_transfer" or doc_type == "brief"]}
    folder = workspace_folder(arguments["workspace"], bridge, create=action == "init")
    if action == "init":
        return init(folder, bridge.home, author)
    ws = Workspace(folder, bridge.home)
    if action == "put":
        return put(ws, arguments["document"], author, bridge.media_cache())
    if action == "amend":
        return amend(ws, arguments["document"], arguments, author, bridge)
    if action == "seal":
        return seal(ws, arguments["id"], arguments, author, bridge)
    if action == "get":
        return get(ws, arguments["id"])
    if action == "list":
        return listing(ws, arguments.get("type"))
    if action == "journal":
        return journal(ws, arguments["entry"], author)
    if action == "verify":
        return verify(ws, bridge)
    if action == "report":
        from . import report
        return report.write(ws, bridge, arguments.get("files", ()), arguments.get("ids"), arguments.get("stills", False),
                            arguments.get("words", True))
    return export(ws, arguments["ids"])
