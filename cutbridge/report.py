"""An HTML page of one direction workspace, for a person to review (docs/art-direction.md, Report).

No script and no remote resource. Every text on the page is data written by agents or read from files: it is escaped, and the
page's own policy blocks anything else. The page and its copies of the media go into a new folder, never over another report.
"""

import html
import json
import os
from pathlib import Path
import re
import shutil

from .bridge import timestamp, utc_now
from .schemas import ToolError, absolute_path, inside_dir, within_output_root

IMAGES, VIDEOS = (".jpg", ".jpeg", ".png"), (".mp4", ".m4v", ".webm")
MAX_MEDIA_BYTES = 512 * 1024 * 1024   # copied into each report
# file: for a page opened from disk, 'self' for one served by a local viewer.
POLICY = "default-src 'none'; img-src 'self' file:; media-src 'self' file:; style-src 'unsafe-inline'"
SECTIONS = (("brief", "Brief"), ("intention", "Intention"), ("proposal", "Proposals"), ("sketch", "Sketches"), ("evaluation", "Evaluations"),
            ("material", "Material"), ("profile", "Measures"))
HIDDEN = ("cutbridge_doc", "workspace", "id", "created_utc", "author", "tracks")   # tracks: thousands of values; the score sheet draws them
MAX_DEPTH = 8
ON_ONE_LINE = 120   # characters: a small flat object (a range, a budget, an evidence reference) reads better on one line
STYLE = """
:root{color-scheme:light dark;--line:color-mix(in srgb,CanvasText 18%,Canvas);--soft:color-mix(in srgb,CanvasText 6%,Canvas);--dim:color-mix(in srgb,CanvasText 68%,Canvas)}
*{box-sizing:border-box}
body{margin:0 auto;max-width:78rem;padding:2rem 1.25rem 4rem;font:1rem/1.55 system-ui,"Segoe UI",sans-serif;background:Canvas;color:CanvasText;overflow-wrap:anywhere}
h1{font-size:1.6rem;line-height:1.2;margin:0 0 .25rem}
h2{font-size:1.2rem;margin:2.5rem 0 .75rem;padding-top:1rem;border-top:1px solid var(--line)}
h3{font-size:1rem;margin:0 0 .5rem}
.meta,figcaption,dt,time{color:var(--dim);font-size:.875rem}
.notice{border:1px solid var(--line);border-left-width:.35rem;padding:.6rem .9rem;margin:1rem 0}
.media{display:grid;gap:1.25rem;grid-template-columns:repeat(auto-fit,minmax(min(100%,30rem),1fr))}
figure{margin:0}
img,video{display:block;max-width:100%;max-height:85vh;background:var(--soft)}
figcaption{margin-top:.35rem}
a:focus-visible{outline:2px solid Highlight;outline-offset:2px}
article{background:var(--soft);padding:1rem 1.1rem;margin:0 0 1rem}
dl{margin:0;display:grid;grid-template-columns:minmax(7rem,max-content) 1fr;gap:.3rem 1rem}
dd{margin:0;min-width:0}
ul{margin:0;padding-left:1.1rem}
ol{padding-left:0;list-style:none}
ol li{padding:.5rem 0;border-bottom:1px solid var(--line)}
.toc{display:flex;flex-wrap:wrap;gap:.4rem .9rem;margin:1rem 0 1.5rem;padding:.6rem .9rem;background:var(--soft);font-size:.9rem}
.toc a{color:inherit;text-decoration:none}
.toc a:hover{text-decoration:underline}
details>summary{cursor:pointer;font-size:1.2rem;font-weight:700;margin:2.5rem 0 .75rem;padding-top:1rem;border-top:1px solid var(--line)}
@media (max-width:40rem){dl{grid-template-columns:1fr;gap:.1rem}dd{margin-bottom:.5rem}}
"""


def _text(value):
    return html.escape(str(value), quote=True)


def _name(key):
    return _text(str(key).replace("_", " "))


def _value(value, depth=0):
    """A document's value as nested lists; anything deeper than MAX_DEPTH as JSON text."""
    if isinstance(value, (dict, list)) and not value:
        return "none"
    if isinstance(value, (dict, list)) and depth >= MAX_DEPTH:
        return _text(json.dumps(value, ensure_ascii=False))
    if isinstance(value, dict) and value.keys() == {"path", "bytes", "modified_ns"}:   # a file's identity: a person needs its path
        return _text(value["path"])
    if isinstance(value, dict) and depth and not any(isinstance(item, (dict, list)) for item in value.values()):
        line = ", ".join(f"{str(key).replace('_', ' ')}: {('yes' if item else 'no') if isinstance(item, bool) else item}" for key, item in value.items())
        if len(line) <= ON_ONE_LINE:
            return _text(line)
    if isinstance(value, dict):
        return "<dl>" + "".join(f"<dt>{_name(key)}</dt><dd>{_value(item, depth + 1)}</dd>" for key, item in value.items()) + "</dl>"
    if isinstance(value, list):
        return "<ul>" + "".join(f"<li>{_value(item, depth + 1)}</li>" for item in value) + "</ul>"
    return ("yes" if value else "no") if isinstance(value, bool) else _text(value)


def _document(doc_id, document, modified):
    shown = {key: value for key, value in document.items() if key not in HIDDEN}
    author = document.get("author") if isinstance(document.get("author"), dict) else {}
    by = ", ".join(str(author[key]) for key in ("agent", "model") if author.get(key))
    warning = '<p class="notice">This document was modified outside CutBridge.</p>' if modified else ""
    return (f'<article id="{_text(doc_id)}"><h3>{_text(doc_id)}</h3><p class="meta">{_text(document.get("created_utc", ""))} {_text(by)}</p>'
            f"{warning}{_value(shown)}</article>")


def _figure(name, label):
    tag = (f'<a href="{name}"><img src="{name}" alt="{_text(label)}"></a>' if name.endswith(IMAGES) else
           f'<video src="{name}" controls preload="metadata" aria-label="{_text(label)}"></video>')
    return f"<figure>{tag}<figcaption>{_text(label)}</figcaption></figure>"


def _page(ws, bridge, names, labels):
    from .direction import verify
    checked, docs = verify(ws, bridge), ws.index()
    by_type = {}
    for doc_id, info in docs.items():
        document, modified = ws.read(doc_id, info)
        if "superseded_by" not in info and isinstance(document, dict):
            by_type.setdefault(info.get("type"), []).append(_document(doc_id, document, modified))
    parts = [f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="{_text(POLICY)}">'
             f'<meta name="viewport" content="width=device-width,initial-scale=1"><title>Edit review: {_text(ws.folder.parent.name)}</title>'
             f"<style>{STYLE}</style></head><body><header><h1>Edit review: {_text(ws.folder.parent.name)}</h1>"
             f'<p class="meta">{_text(ws.folder)}<br>Written {_text(timestamp(utc_now()))}. A copy of the workspace at that time: nothing on this page '
             "changes the edit.</p></header><main>"]
    if checked["problems"]:
        parts.append(f'<div class="notice"><strong>The journal check reports:</strong>{_value(checked["problems"])}</div>')
    entries = ws.entries()
    links = ([("sec-media", "To watch")] if names else []) + [(f"sec-{kind}", title) for kind, title in SECTIONS if kind in by_type] + [
        ("sec-checks", "Checks of the conventions"), ("sec-journal", f"Journal ({len(entries)})")]
    parts.append('<nav class="toc" aria-label="Sections">' + "".join(f'<a href="#{anchor}">{_text(label)}</a>' for anchor, label in links) + "</nav>")
    if names:
        parts.append('<h2 id="sec-media">To watch</h2><div class="media">' + "".join(map(_figure, names, labels)) + "</div>")
    parts += [f'<h2 id="sec-{kind}">{title}</h2>' + "".join(by_type[kind]) for kind, title in SECTIONS if kind in by_type]
    coherence = {key: value for key, value in checked["coherence"].items() if value}
    parts.append(f'<h2 id="sec-checks">Checks of the conventions</h2><article>{_value(coherence)}</article>')
    opened = " open" if len(entries) <= 12 else ""
    parts.append(f'<details id="sec-journal"{opened}><summary>Journal ({len(entries)})</summary><ol>' + "".join(
        f'<li><time>{_text(entry.get("utc", ""))}</time> <strong>{_name(entry.get("kind", ""))}</strong> {_text(entry.get("text", ""))} '
        f'<span class="meta">{_text(", ".join(map(str, entry["refs"])) if isinstance(entry.get("refs"), list) else "")}</span></li>' for entry in entries) + "</ol></details></main></body></html>")
    return "".join(parts), sum(map(len, by_type.values()))


def write(ws, bridge, files=()):
    """Write <workspace>/reports/NNNN/report.html with copies of `files` ({path, label?}) beside it; returns their paths."""
    sources = [absolute_path(item["path"], file=True, label=f"arguments.files[{index}].path") for index, item in enumerate(files)]
    for index, source in enumerate(sources):
        if source.suffix.lower() not in IMAGES + VIDEOS:
            raise ToolError(f"arguments.files[{index}].path: a report shows {', '.join(IMAGES + VIDEOS)} files (got {source.name})")
    size = sum(source.stat().st_size for source in sources)
    if size > MAX_MEDIA_BYTES:
        raise ToolError(f"arguments.files: {size / 1e6:.0f} MB to copy, more than {MAX_MEDIA_BYTES / 1e6:.0f} MB. Pass evidence clips instead of full renders.")
    names = [f"{index:02d}{source.suffix.lower()}" for index, source in enumerate(sources, 1)]
    page, documents = _page(ws, bridge, names, [item.get("label") or source.name for item, source in zip(files, sources)])
    reports = ws.folder / "reports"
    reports.mkdir(exist_ok=True)
    number = max((int(path.name) for path in reports.iterdir() if re.fullmatch(r"\d{4,6}", path.name)), default=0) + 1
    while True:   # the folder's creation claims the number, also against another process
        target = reports / f"{number:04d}"
        if not within_output_root(target / "report.html"):
            raise ToolError(f"{reports} resolves outside CUTBRIDGE_OUTPUT_ROOT (a link?); nothing was written.")
        try:
            target.mkdir()
            break
        except FileExistsError:
            number += 1
    try:
        try:
            cache = bridge.media_cache()
        except ToolError:
            cache = None
        for name, source in zip(names, sources):
            destination = target / name
            if cache is not None and inside_dir(source, cache):
                try:
                    os.link(source, destination)   # cache entries are immutable: zero extra bytes on the same volume, and safe across cache pruning
                    continue
                except OSError:
                    pass
            shutil.copyfile(source, destination)
        (target / "report.html").write_text(page, "utf-8", newline="\n")
    except BaseException:
        shutil.rmtree(target, ignore_errors=True)   # this call created it
        raise
    return {"path": str(target / "report.html"), "documents": documents, "media": [str(target / name) for name in names],
            "bytes": size + len(page.encode("utf-8")), "next": "Give the user this path to open in a browser. It is their view of the workspace, not an approval."}
