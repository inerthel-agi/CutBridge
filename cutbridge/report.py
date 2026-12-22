"""An HTML page of one direction workspace, for a person to review (docs/art-direction.md, Report).

No script and no remote resource. Every text on the page is data written by agents or read from files: it is escaped, and the page's
own policy blocks anything else. The only style attributes are numbers this module formats (height, flex-grow) and a checked colour.
The page and its copies of the media go into a new folder, never over another report.
"""

from datetime import datetime, timedelta, timezone
import html
import itertools
import json
import math
import os
from fractions import Fraction
from pathlib import Path
import re
import shutil

from .bridge import timestamp, utc_now
from .schemas import ToolError, absolute_path, inside_dir, within_output_root

IMAGES, VIDEOS = (".jpg", ".jpeg", ".png"), (".mp4", ".m4v", ".webm")
MAX_MEDIA_BYTES = 512 * 1024 * 1024   # copied into each report
# file: for a page opened from disk, 'self' for one served by a local viewer.
POLICY = "default-src 'none'; img-src 'self' file:; media-src 'self' file:; style-src 'unsafe-inline'"
SECTIONS = (("brief", "Brief"), ("intention", "Intention"), ("kit", "Look kits"), ("proposal", "Proposals"), ("sketch", "Sketches"),
            ("evaluation", "Evaluations"), ("material", "Material"), ("profile", "Measures"))
HIDDEN = ("cutbridge_doc", "workspace", "id", "created_utc", "author", "tracks")   # tracks: drawn, never dumped
MAX_DEPTH = 8
ON_ONE_LINE = 120   # characters: a small flat object (a range, a budget, an evidence reference) reads better on one line
OPEN_UP_TO = 12     # a list of this many items or fewer is open on the page; a longer one is closed (the reader opens it)
MAX_SHOTS = 400     # shot blocks drawn; above that, consecutive shots are grouped in equal counts (the caption says so)
MAX_COLUMNS = 120   # loudness and motion columns on the time axis
LOUDNESS = (-40.0, 0.0)   # LUFS, fixed for every page: values below -40 sit at the floor
MOTION = (0.0, 40.0)      # mean luma difference, fixed (as the score image)
# The only style values the page may hold: a height, a flex grow, or a colour that passed the #rrggbb check.
STYLE_VALUE = re.compile(r"height:\d{1,3}(\.\d)?%|flex-grow:\d{1,7}|background:#[0-9a-f]{6}")
STYLE = """
:root{color-scheme:light dark;--line:color-mix(in srgb,CanvasText 18%,Canvas);--soft:color-mix(in srgb,CanvasText 6%,Canvas);--dim:color-mix(in srgb,CanvasText 68%,Canvas);--tone-a:color-mix(in srgb,CanvasText 60%,Canvas);--tone-b:color-mix(in srgb,CanvasText 36%,Canvas)}
*{box-sizing:border-box}
body{margin:0 auto;max-width:78rem;padding:2rem 1.25rem 4rem;font:1rem/1.55 system-ui,"Segoe UI",sans-serif;background:Canvas;color:CanvasText;overflow-wrap:anywhere}
h1{font-size:1.6rem;line-height:1.2;margin:0 0 .25rem}
h2{font-size:1.2rem;margin:2.5rem 0 .75rem;padding-top:1rem;border-top:1px solid var(--line)}
h3{font-size:1rem;margin:1.25rem 0 .5rem}
.meta,figcaption,dt,time,caption{color:var(--dim);font-size:.875rem}
caption{text-align:left;padding-bottom:.25rem}
.notice{border:1px solid var(--line);border-left-width:.35rem;padding:.6rem .9rem;margin:1rem 0}
.media{display:grid;gap:1.25rem;grid-template-columns:repeat(auto-fit,minmax(min(100%,30rem),1fr))}
figure{margin:0}
img,video{display:block;max-width:100%;max-height:85vh;background:var(--soft)}
figcaption{margin-top:.35rem}
a:focus-visible,summary:focus-visible,.scroll:focus-visible{outline:2px solid Highlight;outline-offset:2px}
article{background:var(--soft);padding:1rem 1.1rem;margin:0 0 1rem}
dl{margin:0;display:grid;grid-template-columns:minmax(7rem,max-content) 1fr;gap:.3rem 1rem}
dd{margin:0;min-width:0}
ul{margin:0;padding-left:1.1rem}
ol{padding-left:0;list-style:none}
ol li{padding:.5rem 0;border-bottom:1px solid var(--line)}
.toc{display:flex;flex-wrap:wrap;gap:.4rem .9rem;margin:1rem 0 1.5rem;padding:.6rem .9rem;background:var(--soft);font-size:.9rem}
.toc a{color:inherit;text-decoration:none}
.toc a:hover{text-decoration:underline}
details{margin:0}
details>summary{cursor:pointer;font-weight:600;margin:.5rem 0}
.scroll{overflow-x:auto;max-width:100%}
table{border-collapse:collapse;width:100%;font-size:.92rem}
table.fit{width:auto}
th,td{text-align:left;vertical-align:top;padding:.3rem .5rem;border-bottom:1px solid var(--line)}
th.k{width:1%;white-space:nowrap}
.track{display:flex;align-items:stretch;height:6rem;border:1px solid var(--line);background:var(--soft);margin:.25rem 0 .5rem}
.track.short{height:3.5rem}
.track>*{flex-basis:0;min-width:0}
.a{background:var(--tone-a)}
.b{background:var(--tone-b)}
.col{display:flex;align-items:flex-end}
.col>i{display:block;width:100%;background:var(--tone-a)}
.seq{display:flex;align-items:center;background:color-mix(in srgb,CanvasText 14%,Canvas);font-size:.8rem;overflow:hidden;white-space:nowrap;text-indent:.35rem;box-shadow:inset 1px 0 CanvasText}
.axis{display:flex;font-size:.8rem;color:var(--dim);margin-bottom:.5rem}
.axis span{flex:1 1 0;border-left:1px solid var(--line);padding-left:.25rem;white-space:nowrap;overflow:hidden}
.key{display:flex;flex-wrap:wrap;gap:.25rem 1.1rem;list-style:none;padding:0;margin:.4rem 0;font-size:.875rem}
.key li{display:flex;align-items:center;gap:.4rem}
.key i{display:inline-block;width:1rem;height:1rem;border:1px solid var(--line)}
.sw{display:inline-block;width:1em;height:1em;vertical-align:-.15em;border:1px solid var(--line)}
.pair{border-top:1px solid var(--line);margin:1rem 0;padding-top:.5rem}
.pair-grid{display:grid;gap:1rem;grid-template-columns:repeat(auto-fit,minmax(min(100%,22rem),1fr))}
.pair-grid img,.pair-grid video{width:100%;max-height:none}
ol.findings li{display:block}
.tag{display:inline-block;font-size:.8rem;border:1px solid var(--line);padding:0 .35rem;border-radius:.25rem}
.ev{display:block;font-size:.9rem}
@media (max-width:40rem){body{padding:1rem .75rem 3rem}dl{grid-template-columns:1fr;gap:.1rem}dd{margin-bottom:.5rem}}
@media (forced-colors:active){.a,.b,.col>i,.seq,.key i{border:1px solid CanvasText}}
@media print{nav.toc{display:none}article,figure,.pair,.track{break-inside:avoid}*{-webkit-print-color-adjust:exact;print-color-adjust:exact}}
"""


def _text(value):
    return html.escape(str(value), quote=True)


def _name(key):
    return _text(str(key).replace("_", " "))


def _style(value):
    """A style attribute from a value this module formatted: anything else is a bug, refused rather than written."""
    if not STYLE_VALUE.fullmatch(value):
        raise ToolError(f"internal: style {value!r} is not a height, a flex grow or a checked colour")
    return f' style="{value}"'


def _clock(frames, fps):
    seconds = frames / fps
    return f"{int(seconds // 60)}:{seconds % 60:04.1f}"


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


def _document(doc_id, document, modified, skip=()):
    shown = {key: value for key, value in document.items() if key not in HIDDEN and key not in skip}
    author = document.get("author") if isinstance(document.get("author"), dict) else {}
    by = ", ".join(str(author[key]) for key in ("agent", "model") if author.get(key))
    warning = '<p class="notice">This document was modified outside CutBridge.</p>' if modified else ""
    return (f'<article id="{_text(doc_id)}"><h3>{_text(doc_id)}</h3><p class="meta">{_text(document.get("created_utc", ""))} {_text(by)}</p>'
            f"{warning}{_value(shown)}</article>")


def _figure(item):
    """One copied picture or clip, with its anchor id (findings link to it by label)."""
    name, label = item["name"], item["label"]
    tag = (f'<a href="{name}"><img src="{name}" alt="{_text(label)}"></a>' if name.endswith(IMAGES) else
           f'<video src="{name}" controls preload="metadata" aria-label="{_text(label)}"></video>')
    return f'<figure id="{item["id"]}">{tag}<figcaption>{_text(label)}</figcaption></figure>'


def _same(first, second):
    return os.path.normcase(os.path.normpath(str(first))) == os.path.normcase(os.path.normpath(str(second)))


def _shots(tracks, total):
    cuts = sorted({cut for cut in tracks.get("cuts", []) if 0 < cut < total})
    bounds = [0, *cuts, total]
    return [(start, end) for start, end in zip(bounds, bounds[1:]) if end > start]


def _groups(shots):
    """Shot blocks: each shot, or above MAX_SHOTS equal counts of consecutive shots (first, count, start, end, median frames)."""
    size = max(1, math.ceil(len(shots) / MAX_SHOTS))
    out = []
    for first in range(0, len(shots), size):
        chunk = shots[first:first + size]
        lengths = sorted(end - start for start, end in chunk)
        out.append({"first": first, "count": len(chunk), "start": chunk[0][0], "end": chunk[-1][1],
                    "median": lengths[len(lengths) // 2]})
    return out


def _column_values(values, offset, step, total, fps, count):
    """Mean of the values falling in each of `count` equal columns of the time axis (None where no value falls)."""
    bins = [[] for _ in range(count)]
    for index, value in enumerate(values):
        frame = (offset + index * step) * fps
        if value is not None and 0 <= frame < total:
            bins[min(count - 1, int(frame * count / total))].append(value)
    return [sum(column) / len(column) if column else None for column in bins]


def _series_row(name, caption, values, offset, step, total, fps, scale):
    """Columns of one row on the shared axis: flex grow = frames of the column, height = the value on a fixed scale."""
    count = min(MAX_COLUMNS, max(1, math.ceil(total / fps / step)))   # never more columns than values: empty ones would read as silence
    bounds = [round(index * total / count) for index in range(count + 1)]
    means = _column_values(values, offset, step, total, fps, count)
    low, high = scale
    cells = []
    for index, mean in enumerate(means):
        grow = _style(f"flex-grow:{max(1, bounds[index + 1] - bounds[index])}")
        if mean is None:
            cells.append(f"<span class=\"col\"{grow}></span>")
            continue
        share = min(1.0, max(0.0, (mean - low) / (high - low)))
        cells.append(f"<span class=\"col\"{grow}><i{_style(f'height:{share * 100:.1f}%')}></i></span>")
    rows = "".join(f"<tr><th scope=\"row\">{_clock(bounds[index], fps)}</th><td>{'no value' if mean is None else f'{mean:.1f}'}</td></tr>"
                   for index, mean in enumerate(means))
    return (f'<figure class="chart"><figcaption id="{name}-t">{_text(caption)}</figcaption>'
            f'<div class="track" role="img" aria-labelledby="{name}-t">{"".join(cells)}</div>'
            f'<details><summary>Values, one per column</summary><div class="scroll"><table><caption>{_text(caption)}</caption>'
            f'<thead><tr><th scope="col">From</th><th scope="col">Mean</th></tr></thead><tbody>{rows}</tbody></table></div></details></figure>')


def _axis(total, fps):
    labels = "".join(f"<span>{_clock(total * index // 4, fps)}</span>" for index in range(4))
    return f'<div class="axis" aria-hidden="true">{labels}</div>'


def _rows(pairs):
    return "".join(f'<tr><th scope="row" class="k">{_text(label)}</th><td>{_text(value)}</td></tr>' for label, value in pairs)


def _profile(doc_id, document, intentions, open_):
    """Measures of one profile: the file they were taken on, its shots, sequences, loudness and motion on one time axis, and the summary table."""
    target = document["target"]
    modified = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(microseconds=int(target["modified_ns"]) // 1000)
    # Two versions of a render can share one path: the size and date say which one was measured.
    identity = [("File", target["path"]), ("File when measured", f"{target['bytes']:,} bytes, modified {timestamp(modified)}")]
    heading = f"Measures of {_text(Path(target['path']).name)}, profile {_text(doc_id)}"
    tracks, summaries = document.get("tracks", {}), document.get("summaries", {})
    whole = summaries.get("whole", {})
    total = int(whole.get("frames", 0) or 0)
    fps = float(Fraction(document.get("rate", "1")))
    if not total or fps <= 0:
        return (f'<details id="{_text(doc_id)}"><summary>{heading}</summary><table class="sum"><tbody>{_rows(identity)}</tbody></table>'
                '<p class="meta">Not drawn: no frame count.</p></details>')
    shots = _shots(tracks, total)
    groups = _groups(shots)
    blocks = "".join(f'<i class="{tone}"{_style("flex-grow:" + str(group["end"] - group["start"]))} '
                     f'title="{_text(_group_title(group, fps))}"></i>' for tone, group in zip(itertools.cycle(("a", "b")), groups))
    grouped = (f" Above {MAX_SHOTS} shots, consecutive shots are grouped in equal counts; each block is then a range of shots (see its title and the table)."
               if len(shots) > MAX_SHOTS else "")
    shot_rows = "".join(f"<tr><th scope=\"row\">{group['first'] + 1} to {group['first'] + group['count']}</th><td>{_clock(group['start'], fps)}</td>"
                        f"<td>{group['count']}</td><td>{(group['end'] - group['start']) / fps:.2f} s</td><td>{group['median'] / fps:.2f} s</td></tr>"
                        for group in groups)
    seq_blocks = _sequences(summaries.get("sequences", []), total, fps, intentions, document.get("intention"))
    loud = tracks.get("loudness", {})
    loudness = _series_row(f"{_text(doc_id)}-loud", f"Momentary loudness, 0.5 s windows; each column the mean of its windows; scale -40 to 0 LUFS, "
                           f"lower values at the floor. Integrated: {_lufs(tracks)}.",
                           loud.get("momentary_lufs", []), float(loud.get("first_end_seconds", 0.5)), 0.5, total, fps, LOUDNESS) \
        if loud.get("momentary_lufs") else '<p class="meta">Loudness: not measured (no sound).</p>'
    picture = tracks.get("picture", {})
    motion = _series_row(f"{_text(doc_id)}-motion", "Motion, mean luma difference per 0.5 s; fixed scale 0 to 40 levels; each column the mean.",
                         picture.get("motion", []), 0.0, float(picture.get("step_seconds", 0.5)), total, fps, MOTION) \
        if picture.get("motion") else '<p class="meta">Motion: not measured (profile without picture).</p>'
    summary = [*identity,
               ("Frames / cuts / shots", f"{whole.get('frames')} / {whole.get('cuts')} / {whole.get('shots')}"),
               ("Cuts per minute", whole.get("cuts_per_minute")),
               ("Average shot", f"{whole['average_shot_seconds']} s" if "average_shot_seconds" in whole else "not measured (no picture)"),
               ("Shot frames min / median / max", _spread(whole.get("shot_frames"))),
               ("Momentary loudness, LUFS", _spread(whole.get("momentary_lufs"))),
               ("Integrated loudness, LUFS", _lufs(tracks)),
               ("Motion, levels", _spread(whole.get("motion")))]
    palette = "".join(f'<tr><td>{_swatch(item["color"])} <code>{_text(item["color"])}</code></td><td>{round(item["share"] * 100)} %</td></tr>'
                      for item in whole.get("palette", []) if _hex(item.get("color")))
    palette_table = (f'<table class="fit"><caption>Palette: most common colours, with their share of the pixels</caption><tbody>{palette}</tbody></table>'
                     if palette else "")
    return (f'<details id="{_text(doc_id)}"{" open" if open_ else ""}><summary>{heading} '
            f'<span class="meta">({total / fps:.1f} s at {fps:.2f} fps)</span></summary>'
            f'<div class="scroll"><table class="sum"><tbody>{_rows(summary)}</tbody></table></div>{palette_table}'
            f'<h3>Edit in time</h3><p class="meta">Shots, sequences, loudness and motion share one time axis from the first frame of the file.{grouped}</p>'
            f'<ul class="key"><li><i class="a"></i>shot, one block per shot (alternating tones)</li>'
            f'<li><i class="seq"></i>sequence of the intention</li></ul>'
            f'<div class="track" role="img" aria-label="Shots: {len(shots)} shots, {len(groups)} blocks">{blocks}</div>'
            f'{seq_blocks}{_axis(total, fps)}{loudness}{motion}'
            f'<details><summary>Shot blocks ({len(groups)})</summary><div class="scroll"><table><caption>Shot blocks, from the cuts</caption>'
            f'<thead><tr><th scope="col">Shots</th><th scope="col">From</th><th scope="col">Count</th><th scope="col">Length</th>'
            f'<th scope="col">Median shot</th></tr></thead><tbody>{shot_rows}</tbody></table></div></details></details>')


def _group_title(group, fps):
    if group["count"] == 1:
        return f"Shot {group['first'] + 1}: {group['end'] - group['start']} frames, {(group['end'] - group['start']) / fps:.2f} s, from {_clock(group['start'], fps)}"
    return (f"Shots {group['first'] + 1} to {group['first'] + group['count']}: {group['count']} shots, {(group['end'] - group['start']) / fps:.2f} s, "
            f"median shot {group['median'] / fps:.2f} s")


def _sequences(sequences, total, fps, intentions, intention_id):
    """The intention's sequences on the same axis: label = its purpose (matched by id), gaps left empty."""
    if not sequences:
        return ""
    purposes = {}
    for doc_id, document in intentions:
        if doc_id == intention_id:
            purposes = {item.get("id"): item.get("purpose", "") for item in document.get("sequences", []) if isinstance(item, dict)}
    cells, cursor = [], 0
    for item in sorted(sequences, key=lambda entry: entry["start"]):
        start, end = max(0, item["start"]), min(total, item["end"])
        if start > cursor:
            cells.append(f"<span{_style(f'flex-grow:{start - cursor}')}></span>")
        if end > start:
            label = purposes.get(item.get("id"), item.get("id", ""))
            cells.append(f'<span class="seq"{_style(f"flex-grow:{end - start}")} title="{_text(label)}, {_clock(start, fps)} to {_clock(end, fps)}">'
                         f"{_text(label)}</span>")
            cursor = end
    if cursor < total:
        cells.append(f"<span{_style(f'flex-grow:{total - cursor}')}></span>")
    return f'<div class="track short" role="img" aria-label="Sequences of the intention">{"".join(cells)}</div>'


def _lufs(tracks):
    value = tracks.get("loudness", {}).get("integrated_lufs")
    return f"{value:.1f}" if isinstance(value, (int, float)) else "not measured"


def _spread(value):
    if not isinstance(value, dict):
        return "not measured"
    return ", ".join(f"{key} {value[key]}" for key in ("min", "median", "max") if key in value)


def _hex(value):
    return isinstance(value, str) and re.fullmatch(r"#[0-9a-f]{6}", value) is not None


def _swatch(colour):
    return f'<span class="sw"{_style(f"background:{colour}")} aria-hidden="true"></span>' if _hex(colour) else ""


def _evaluation(doc_id, document, links):
    """Findings with their evidence as links, and the appraisals. Text stays exactly as written."""
    findings = "".join(
        f'<li id="{_text(item["id"])}"><span class="tag">{_text(item.get("register", ""))}, {_text(item.get("status", ""))}</span> '
        f'{_text(item.get("text", ""))} <span class="meta">range {_text(item["range"]["domain"])} {_text(item["range"]["start"])} to {_text(item["range"]["end"])}</span>'
        f'<span class="ev">Evidence: {_evidence(item.get("evidence", {}), links)}</span></li>'
        for item in document.get("findings", []))
    appraisals = "".join(
        f'<li id="{_text(item["id"])}">{_text(item.get("text", ""))} <span class="meta">by {_text(item.get("by", ""))}'
        f'{_preference(item, links)}</span></li>' for item in document.get("appraisals", []))
    finding_block = f'<h4>Findings</h4><ol class="findings">{findings}</ol>' if findings else ""
    appraisal_block = f'<h4>Appraisals</h4><ol>{appraisals}</ol>' if appraisals else ""
    head = f'{_text(document.get("level", ""))}, evaluator {_text(_value_text(document.get("evaluator", {})))}'
    return (f'<article id="{_text(doc_id)}"><h3>Evaluation {_text(doc_id)} <span class="meta">({head})</span></h3>'
            f'{finding_block}{appraisal_block}</article>')


def _value_text(value):
    return ", ".join(f"{key} {'yes' if item is True else 'no' if item is False else item}" for key, item in value.items()) if isinstance(value, dict) else value


def _evidence(evidence, links):
    kind, ref = evidence.get("kind", ""), str(evidence.get("ref", ""))
    if ref in links["labels"]:
        return f'<a href="#{links["labels"][ref]}">{_text(ref)}</a>'
    if kind == "measure" and ref in links["profiles"]:
        return f'<a href="#{_text(ref)}">{_text(ref)}</a>'
    if kind == "document" and ref in links["documents"]:
        return f'<a href="#{_text(ref)}">{_text(ref)}</a>'
    return f"{_text(kind)}: {_text(ref)}"


def _preference(item, links):
    comparison = item.get("comparison")
    if not isinstance(comparison, dict):
        return ""
    letters = {ident: chr(65 + index) for index, ident in enumerate(comparison.get("pair", []))}
    return f", preference {_text(letters.get(comparison.get('preference'), comparison.get('preference')))}"


def _pairs(docs, evaluations, media_by_path):
    """Each compared pair side by side: the pictures of its sketches (matched by path to the copies), its preference below."""
    out, used = [], set()
    for doc_id, document in evaluations:
        compared = document.get("compared", [])
        if not compared:
            continue
        letters = {ident: chr(65 + index) for index, ident in enumerate(compared)}
        cells = []
        for ident in compared:
            cells.extend(_cell(ident, letters[ident], doc, media_by_path, used) for doc in _sketches_of(ident, docs))
        if not cells:
            continue
        prefs = "".join(f'<p class="meta">Preference: {_text(letters.get(item["comparison"]["preference"], "?"))}. '
                        f'<q>{_text(item.get("text", ""))}</q></p>' for item in document.get("appraisals", [])
                        if isinstance(item.get("comparison"), dict) and item["comparison"].get("preference") in letters)
        out.append(f'<section class="pair" aria-labelledby="pair-{_text(doc_id)}"><h3 id="pair-{_text(doc_id)}">Compared, from evaluation {_text(doc_id)}</h3>'
                   f'<div class="pair-grid">{"".join(cells)}</div>{prefs}</section>')
    return "".join(out), used


def _sketches_of(ident, docs):
    """A sketch compared directly, or the sketches of a compared proposal."""
    if ident in docs and docs[ident][0] == "sketch":
        return [docs[ident][1]]
    return [document for doc_id, (doc_type, document) in docs.items() if doc_type == "sketch" and document.get("proposal") == ident]


def _cell(ident, letter, sketch, media_by_path, used):
    path = sketch.get("output", {}).get("path", "")
    item = media_by_path.get(os.path.normcase(os.path.normpath(path)))
    if item is None:
        return f'<figure><figcaption>{_text(letter)}: {_text(ident)} (no copy: give its file in files)</figcaption></figure>'
    used.add(item["name"])
    return f'<div>{_figure({**item, "label": letter + ": " + item["label"]})}</div>'


def _kit_table(measures_for_kit, files):
    """A kit's target and measured numbers, its tokens and its bake checks, in tables. files: the file each profile measured."""
    rows = []
    for entry in measures_for_kit.get("measures", []):
        if "profile" in entry:
            rows.append((f"{files.get(entry['profile'], 'unknown file')}, profile {entry['profile']}", "", "", "", ""))
        if "palette" in entry and "colours" in entry["palette"]:
            for item in entry["palette"]["colours"]:
                rows.append((f"Palette {item['color']}: distance to nearest {item['nearest']}", f"share {item.get('share_target', 'none')}",
                             f"distance {item['distance']}, share {item['share_measured']}", "",
                             f"{entry['palette']['tolerance_distance']} (RGB)"))
        elif "palette" in entry:
            rows.append(("Palette", "", entry["palette"].get("absent", ""), "", ""))
        if "rhythm" in entry and "average_shot_seconds" in entry["rhythm"]:
            value = entry["rhythm"]["average_shot_seconds"]
            rows.append(("Average shot, s", value["target"], value["measured"], value["difference"], entry["rhythm"]["tolerance_seconds"]))
        elif "rhythm" in entry:
            rows.append(("Average shot", "", entry["rhythm"].get("absent", ""), "", ""))
        if "loudness" in entry and "integrated_lufs" in entry["loudness"]:
            value = entry["loudness"]["integrated_lufs"]
            rows.append(("Integrated loudness, LUFS", value["target"], value["measured"], value["difference"], entry["loudness"]["tolerance_lu"]))
        elif "loudness" in entry:
            rows.append(("Integrated loudness", "", entry["loudness"].get("absent", ""), "", ""))
        if "absent" in entry:
            rows.append((f"Intention {entry['intention']}", "", entry["absent"], "", ""))
    body = "".join("<tr>" + "".join(f"<td>{_text(cell)}</td>" for cell in row) + "</tr>" for row in rows)
    table = (f'<div class="scroll"><table><caption>Target and measured, with the difference (measured minus target)</caption>'
             f'<thead><tr><th scope="col">Measure</th><th scope="col">Target</th><th scope="col">Measured</th><th scope="col">Difference</th>'
             f'<th scope="col">Tolerance</th></tr></thead><tbody>{body}</tbody></table></div>') if rows else ""
    return table


def _looks_table(looks):
    rows = []
    for item in looks:
        if "absent" in item:
            rows.append(f"<tr><td>{_text(item['token'])}</td><td>{_text(item.get('output') or '')}</td><td colspan=\"2\">absent: {_text(item['absent'])}</td></tr>")
            continue
        for effect in item.get("effects", []):
            params = "; ".join(f"{_text(name)}: {_text(values)}" for name, values in effect.get("params", {}).items()) or "same"
            if "lut" in effect:
                params = f"lut: {_text(effect['lut'])}"
            rows.append(f"<tr><td>{_text(item['token'])}</td><td>{_text(Path(item.get('output') or '').name)}</td>"
                        f"<td>{_text(effect['effect'])} (anchor {_text(effect['anchor_frame'][0])} / {_text(effect['anchor_frame'][1])})</td><td>{params}</td></tr>")
        if "absent" not in item and not item.get("effects"):
            rows.append(f"<tr><td>{_text(item['token'])}</td><td colspan=\"3\">no difference to report</td></tr>")
    if not rows:
        return ""
    return ('<h3>Bakes against their look</h3><div class="scroll"><table><caption>Each bake receipt chain against the look of the same name: '
            'values as [look, bake]</caption><thead><tr><th scope="col">Token</th><th scope="col">Bake</th><th scope="col">Effect</th>'
            '<th scope="col">Parameters that differ</th></tr></thead><tbody>' + "".join(rows) + "</tbody></table></div>")


def _page(ws, bridge, media):
    from .direction import verify
    checked, docs = verify(ws, bridge), ws.index()
    by_type, content = {}, {}
    for doc_id, info in docs.items():
        document, modified = ws.read(doc_id, info)
        if "superseded_by" not in info and isinstance(document, dict):
            content[doc_id] = (info.get("type"), document, modified)
    # A document modified outside CutBridge may hold anything: it is listed as plain values, never drawn or linked from.
    intentions = [(doc_id, document) for doc_id, (doc_type, document, modified) in content.items() if doc_type == "intention" and not modified]
    labels = {item["label"]: item["id"] for item in media}
    profiles = {doc_id for doc_id, (doc_type, _, _) in content.items() if doc_type == "profile"}
    links = {"labels": labels, "profiles": profiles, "documents": set(content)}
    media_by_path = {os.path.normcase(os.path.normpath(item["path"])): item for item in media}
    evaluations = [(doc_id, document) for doc_id, (doc_type, document, modified) in content.items() if doc_type == "evaluation" and not modified]
    pairs, used = _pairs(_unmodified(content), evaluations, media_by_path)
    free = [item for item in media if item["name"] not in used]
    entries = ws.entries()
    kit_measures = {entry["kit"]: entry for entry in checked["coherence"].get("kits", [])}
    files = {doc_id: Path(document["target"]["path"]).name for doc_id, (doc_type, document, modified) in content.items()
             if doc_type == "profile" and not modified}
    looks = checked["coherence"].get("bindings", [])
    look_rows = [item for binding in looks for item in binding.get("looks", [])]
    parts = [f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="{_text(POLICY)}">'
             f'<meta name="viewport" content="width=device-width,initial-scale=1"><title>Edit review: {_text(ws.folder.parent.name)}</title>'
             f"<style>{STYLE}</style></head><body><header><h1>Edit review: {_text(ws.folder.parent.name)}</h1>"
             f'<p class="meta">{_text(ws.folder)}<br>Written {_text(timestamp(utc_now()))}. A copy of the workspace at that time: nothing on this page '
             "changes the edit.</p></header><main>"]
    if checked["problems"]:
        parts.append(f'<div class="notice"><strong>The journal check reports:</strong>{_value(checked["problems"])}</div>')
    for doc_id, (doc_type, _, _) in content.items():
        by_type.setdefault(doc_type, []).append(doc_id)
    links_toc = ([("sec-media", "To watch")] if free else []) + ([("sec-pairs", "Compared")] if pairs else []) + [
        (f"sec-{kind}", title) for kind, title in SECTIONS if kind in by_type] + [("sec-checks", "Checks of the conventions"), ("sec-journal", f"Journal ({len(entries)})")]
    parts.append('<nav class="toc" aria-label="Sections">' + "".join(f'<a href="#{anchor}">{_text(label)}</a>' for anchor, label in links_toc) + "</nav>")
    if free:
        parts.append('<h2 id="sec-media">To watch</h2><div class="media">' + "".join(_figure(item) for item in free) + "</div>")
    if pairs:
        parts.append(f'<h2 id="sec-pairs">Compared</h2>{pairs}')
    for kind, title in SECTIONS:
        if kind not in by_type:
            continue
        body = []
        for doc_id in by_type[kind]:
            _, document, modified = content[doc_id]
            if modified:
                body.append(_document(doc_id, document, modified))
            elif kind == "evaluation":
                body.append(_evaluation(doc_id, document, links))
            elif kind == "kit":
                body.append(_document(doc_id, document, modified) + _kit_table(kit_measures.get(doc_id, {}), files))
            elif kind == "profile":
                body.append(_profile(doc_id, document, intentions, len(by_type[kind]) <= OPEN_UP_TO))
            elif kind == "material":
                body.append(f'<details{" open" if len(document.get("items", [])) <= OPEN_UP_TO else ""}>'
                            f'<summary>Material, {len(document.get("items", []))} items</summary>{_document(doc_id, document, modified)}</details>')
            else:
                body.append(_document(doc_id, document, modified))
        parts.append(f'<h2 id="sec-{kind}">{title}</h2>' + "".join(body))
    coherence = {key: value for key, value in checked["coherence"].items() if value and key != "kits"}
    parts.append(f'<h2 id="sec-checks">Checks of the conventions</h2>{_looks_table(look_rows)}<article>{_value(coherence)}</article>')
    open_journal = " open" if len(entries) <= OPEN_UP_TO else ""
    parts.append(f'<h2 id="sec-journal">Journal ({len(entries)})</h2><details{open_journal}><summary>Journal entries</summary><ol>' + "".join(
        f'<li><time>{_text(entry.get("utc", ""))}</time> <strong>{_name(entry.get("kind", ""))}</strong> {_text(entry.get("text", ""))} '
        f'<span class="meta">{_text(", ".join(map(str, entry["refs"])) if isinstance(entry.get("refs"), list) else "")}</span></li>' for entry in entries)
        + "</ol></details></main></body></html>")
    return "".join(parts), len(content)


def _unmodified(content):
    return {doc_id: (doc_type, document) for doc_id, (doc_type, document, modified) in content.items() if not modified}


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
    media = [{"name": name, "id": f"m-{index:02d}", "path": str(source), "label": item.get("label") or source.name}
             for index, (name, source, item) in enumerate(zip(names, sources, files), 1)]
    page, documents = _page(ws, bridge, media)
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
