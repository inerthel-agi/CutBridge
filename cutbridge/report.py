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
            ("evaluation", "Evaluations"), ("material", "Material"), ("profile", "Measures"), ("story", "Story"),
            ("reference_departures", "Reference departures"), ("comparison", "Comparison"))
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
# Added only to a page that holds quality audits: a page without them keeps STYLE and its markup byte for byte.
AUDIT_STYLE = """
:root{--blocker:#a4262c;--warning:#7a4b00;--info:#1f5fa8}
@media (prefers-color-scheme:dark){:root{--blocker:#ff9e97;--warning:#ffc978;--info:#a6cdff}}
.skip{position:absolute;left:.5rem;top:-3rem;padding:.3rem .6rem;background:Canvas;color:CanvasText;z-index:1}
.skip:focus{top:.5rem;outline:2px solid Highlight}
main:focus{outline:none}
.verdict{font-size:1.05rem;margin:.5rem 0}
.sev{font-weight:600;white-space:nowrap}
.sev-blocker{color:var(--blocker)}
.sev-warning{color:var(--warning)}
.sev-info{color:var(--info)}
.mark{display:inline-block;width:.7em;height:.7em;margin-right:.35em;border:2px solid currentColor;background:currentColor;vertical-align:-.05em}
.counts{text-align:right;white-space:nowrap}
.back{font-size:.9rem}
@media print{details:not([open])>summary::after{content:" (closed: open it before printing to print what it holds)";font-weight:400}}
@media (forced-colors:active){.mark{border-color:CanvasText;background:CanvasText}}
@media print{.skip{display:none}}
"""
# Added only to a page that holds a comparison: closed groups say so when printed (open them to print their changes).
COMPARISON_STYLE = """
@media print{details:not([open])>summary::after{content:" (closed: open it before printing to print what it holds)";font-weight:400}}
"""
SKIP_BODY = '<body><a class="skip" href="#main">Skip to content</a>'
MAIN_OPEN = '<main id="main" tabindex="-1">'
SEVERITIES = {"blocker": ("Blocker", "sev-blocker"), "warning": ("Warning", "sev-warning"), "info": ("Information", "sev-info")}
VERDICTS = {"fail": "Fail: a blocker was measured.", "review": "Review: no blocker, but warnings to read.",
            "incomplete": "Incomplete: a required check was not measured.",
            "pass": "Pass: no blocker or warning was measured. This is a technical result, not an approval."}
VERDICT_SHORT = {"fail": "Fail", "review": "Review", "incomplete": "Incomplete", "pass": "Pass"}
DOMAINS = (("integrity", "Technical integrity"), ("video", "Picture"), ("audio", "Sound"), ("sync", "Sync"), ("editing", "Editing"),
           ("effects", "Effects"), ("direction", "Art direction"), ("intent", "Declared intent"), ("human", "Human review"))
DONE = ("measured", "not_applicable")   # checks that need no further reading
MAX_FILES = 24   # copied media per report, the files given and the stills together
DOCUMENT_NAME = re.compile(r"[a-z0-9_]{1,40}")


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
    tenths = round(frames / fps * 10)   # rounded before the split: 59.97 s reads 1:00.0, not 0:60.0
    return f"{tenths // 600}:{tenths % 600 / 10:04.1f}"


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


def _story(document):
    """A story: its sequences as frame spans with their budget, and the target curve drawn per second (story.py)."""
    fps, total = float(Fraction(document["timeline"]["rate"])), document["timeline"]["length"]
    rows = "".join(f'<tr><th scope="row">{_text(seq["id"])}</th><td>{_text(seq["role"])}</td><td>{_span(None, seq["start"], None, seq["end"])}</td>'
                   f'<td>{seq["min"]} / {seq["preferred"]} / {seq["max"]}</td><td>{seq["filled"]}</td></tr>' for seq in document.get("sequences", []))
    table = (f'<table><caption>Sequences, frames</caption><thead><tr><th scope="col">Sequence</th><th scope="col">Role</th><th scope="col">Span</th>'
             f'<th scope="col">Min / preferred / max</th><th scope="col">Filled</th></tr></thead><tbody>{rows}</tbody></table>')
    points = sorted(document.get("curve", []), key=lambda point: point["at"])
    if not points:
        return f'<div class="scroll">{table}</div><p class="meta">No target curve is stored.</p>'
    values = [_sample(points, index * fps / total) for index in range(math.ceil(total / fps))]
    return f'<div class="scroll">{table}</div>' + _series_row("curve", "Target intensity over the story, one value per second", values, 0, 1, total, fps, (0.0, 1.0))


def _sample(points, at):
    """The target level at a normalised time: linear between the points, flat outside them."""
    if at <= points[0]["at"]:
        return points[0]["level"]
    for first, second in zip(points, points[1:]):
        if first["at"] <= at <= second["at"]:
            share = (at - first["at"]) / (second["at"] - first["at"]) if second["at"] > first["at"] else 0.0
            return first["level"] + (second["level"] - first["level"]) * share
    return points[-1]["level"]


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
    # A file also shown under its finding takes its own id in the pair: the finding's copy keeps the id the evidence links point to.
    anchor = "pair-" + item["id"] if "finding" in item else item["id"]
    return f'<div>{_figure({**item, "id": anchor, "label": letter + ": " + item["label"]})}</div>'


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


def _departures_html(document):
    """A stored departure report: each measure's sample count and median on both sides, the gap and the reading. No similarity grade."""
    def side(part):
        return f"{_text(part['n'])} values, median {_text(part.get('p50'))}" if part and part.get("n") else "no values"

    def reading(row):
        if row.get("different") is None:
            return _text(row.get("reason", "not compared"))
        words = "a gap above the threshold" if row["different"] else "no gap above the threshold"
        return _text(words + (f"; intentional: {row['exception']}" if row.get("intentional") else ""))
    body = "".join(f"<tr><td>{_name(row.get('measure', ''))}</td><td>{side(row.get('reference'))}</td><td>{side(row.get('candidate'))}</td>"
                   f"<td>{_text(row.get('distance', 'not compared'))}</td><td>{reading(row)}</td></tr>" for row in document.get("rows", []))
    return (f'<p class="meta">{_text(document.get("note", ""))} Candidate: {_text(document.get("candidate", ""))}.</p>'
            '<div class="scroll"><table><caption>Distributions of the reference and the candidate, with sample counts</caption>'
            '<thead><tr><th scope="col">Measure</th><th scope="col">Reference</th><th scope="col">Candidate</th><th scope="col">Distance</th>'
            f'<th scope="col">Reading</th></tr></thead><tbody>{body}</tbody></table></div>')


COMPARISON_STATUSES = (("unexpected", "Unexpected"), ("unresolved", "Unresolved"), ("expected", "Expected"))
COUNTED = (("expected", "Expected"), ("unexpected", "Unexpected"), ("missing", "Missing"), ("unresolved", "Unresolved"))


def _word(value):
    """A stored word (a kind, a verdict, a level) with its first letter capitalised, escaped."""
    return _text(str(value).replace("_", " ").capitalize())


def _change_li(change):
    """One change: its kind, confidence and dimension, the values before and after, its events and tracks, and the evidence behind it."""
    head = f"{_word(change['kind'])} · confidence {_word(change.get('confidence', 'not recorded'))} · dimension {_word(change.get('dimension', 'not recorded'))}"
    pairs = [("Before", _value(change.get("before") or "none")), ("After", _value(change.get("after") or "none")),
             ("Events", _value(change.get("events") or "none")), ("Tracks", _value(change.get("tracks") or "none")),
             ("Detail", _value(change.get("detail") or "none")), ("Evidence", _value(change.get("proof") or "none"))]
    return f'<li id="{_text(change["id"])}"><p><strong>{head}</strong> <span class="meta">{_text(change["id"])}</span></p>{_dl(pairs)}</li>'


def _change_group(kind, items):
    """The changes of one kind under a details element with their count; more than OPEN_UP_TO start closed, as the findings table does."""
    return (f'<details{" open" if len(items) <= OPEN_UP_TO else ""}><summary>{_word(kind)}: {len(items)} change{"" if len(items) == 1 else "s"}</summary>'
            f'<ol class="findings">{"".join(_change_li(item) for item in items)}</ol></details>')


def _comparison_html(view, doc_id):
    """The Comparison section: the stored verdict and counts, then the changes recomputed from its snapshots, unexpected first, each
    status grouped by kind in time order. Every change is in the page; the reason is named when the changes cannot be shown."""
    counts = view.get("counts") or {}
    tally = " · ".join(f"{label} {_text(counts.get(key, 0))}" for key, label in COUNTED)
    head = (f'<p><strong>Verdict: {_word(view.get("verdict", "not recorded"))}</strong></p>'
            f'<p class="meta">{tally}. Counts are the stored ones ({_text(doc_id)}); the changes are read again from the two snapshots.</p>')
    if view.get("changes") is None:
        return head + f'<p class="notice">The changes are not shown: {_text(view.get("reason", "unknown reason"))}</p>'
    notice = "" if view.get("matches_stored", True) else '<p class="notice">The snapshots now give other counts than the stored ones: the changes below are the current reading.</p>'
    groups = []
    for status, title in COMPARISON_STATUSES:
        found = [change for change in view["changes"] if change.get("status") == status]
        if not found:
            continue
        kinds = {}
        for change in found:
            kinds.setdefault(change["kind"], []).append(change)
        groups.append(f"<h3>{title}: {len(found)}</h3>" + "".join(_change_group(kind, kinds[kind]) for kind in sorted(kinds)))
    def listing(title, items, render):
        return f"<h3>{title}</h3>" + (f"<ul>{''.join(render(item) for item in items)}</ul>" if items else '<p class="meta">None.</p>')
    return (head + notice + ("".join(groups) or '<p class="meta">No change between the two snapshots.</p>')
            + listing("Missing: intended changes that did not appear", view.get("missing", []), lambda item: f"<li>{_value(item)}</li>")
            + listing("Unresolved statements", view.get("unresolved", []), lambda item: f"<li>{_value(item)}</li>")
            + listing("Notes", view.get("notes", []), lambda item: f"<li>{_text(item)}</li>"))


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


def _refs(item):
    tags = [f'<span class="tag">{_name(ref["kind"])} {_text(ref["id"])}: {"found" if ref["status"] == "found" else "missing"}</span>'
            for ref in item.get("references", [])]
    return " ".join(tags + (['<span class="tag">no evidence given</span>'] if item.get("evidence_missing") else []))


def _guidance(item):
    parts = [f"<strong>{_text(item['id'])}</strong>"] + ([_text(item["reach"])] if item.get("reach") else [])
    if "setting" in item:
        parts.append(f"{_name(item['setting']['parameter'])} = {_text(item['setting']['value'])}")
    if item.get("by"):
        parts.append(f"set aside by {_name(item['by'])}")
    lines = [" · ".join(parts)] + [_text(part) for part in (item.get("reason"), item.get("why")) if part]
    words = f"<blockquote>{_text(item['user_words'])}</blockquote>" if "user_words" in item else ""
    return f"<li>{'<br>'.join(lines)}{words}{_refs(item)}</li>"


def _contest_html(item):
    if item.get("unresolved"):
        return (f"<li><strong>{_name(item['parameter'])}</strong>: unresolved between {', '.join(_text(value) for value in item['values'])} "
                f"({', '.join(_text(case) for case in item['cases'])})</li>")
    winner = item["winner"]
    by = "the current instruction" if winner.get("by") == "instruction" else f"case {_text(winner['case'])}"
    return (f"<li><strong>{_name(item['parameter'])}</strong>: {_text(winner['value'])} from {by} ({_name(item['reason'])}); "
            f"overridden: {', '.join(_text(case) for case in item['overridden']) or 'none'}</li>")


def _candidate(item):
    scope = ", ".join(f"{_name(key)} {_text(value)}" for key, value in item["context"].items()) or "any context"
    return (f"<li><strong>{_name(item['parameter'])}</strong> = {_text(item['value'])} · {scope} · {item['projects']} projects · "
            f"supporting {', '.join(_text(case) for case in item['supporting'])} · contrary {item['contrary']}"
            '<br><span class="meta">Candidate only, inferred from accepted outcomes: not stored and not applied.</span></li>')


def library_html(library):
    """The decision library: applied, set aside, contradictory, disabled and candidate guidance with its evidence. Every value is escaped;
    the user's words are shown here only, in the local page (the library action without words is the default reply)."""
    def block(title, items, render):
        return f"<h3>{title}</h3>" + (f"<ol>{''.join(render(item) for item in items)}</ol>" if items else '<p class="meta">None.</p>')
    question = f'<p class="notice">{_text(library["question"])}</p>' if library.get("question") else ""
    left = ", ".join(f"{_name(key)} {count}" for key, count in library["left_out"].items() if count)
    return ('<h2 id="sec-library">Decision library</h2>' + question + block("Applied", library["applied"], _guidance)
            + block("Set aside", library["set_aside"], _guidance) + block("Contradictory", library["contradictory"], _contest_html)
            + block("Disabled", library["disabled"], _guidance) + block("Inferred candidates", library["inferred"], _candidate)
            + f'<p class="meta">Left out: {_text(left) or "nothing"}.</p>')


def _page(ws, bridge, media, quality=None, decisions=None, words=True):
    from .direction import verify
    checked, docs = verify(ws, bridge), ws.index()
    by_type, content = {}, {}
    for doc_id, info in docs.items():
        document, modified = ws.read(doc_id, info)
        if "superseded_by" not in info and isinstance(document, dict):
            content[doc_id] = (info.get("type"), document if words else _unworded(document, info.get("type")), modified)
    # A document modified outside CutBridge may hold anything: it is listed as plain values, never drawn or linked from.
    intentions = [(doc_id, document) for doc_id, (doc_type, document, modified) in content.items() if doc_type == "intention" and not modified]
    labels = {item["label"]: item["id"] for item in media}
    profiles = {doc_id for doc_id, (doc_type, _, _) in content.items() if doc_type == "profile"}
    links = {"labels": labels, "profiles": profiles, "documents": set(content)}
    media_by_path = {os.path.normcase(os.path.normpath(item["path"])): item for item in media}
    evaluations = [(doc_id, document) for doc_id, (doc_type, document, modified) in content.items() if doc_type == "evaluation" and not modified]
    pairs, used = _pairs(_unmodified(content), evaluations, media_by_path)
    free = [item for item in media if item["name"] not in used and "finding" not in item]
    entries = ws.entries()
    kit_measures = {entry["kit"]: entry for entry in checked["coherence"].get("kits", [])}
    files = {doc_id: Path(document["target"]["path"]).name for doc_id, (doc_type, document, modified) in content.items()
             if doc_type == "profile" and not modified}
    looks = checked["coherence"].get("bindings", [])
    look_rows = [item for binding in looks for item in binding.get("looks", [])]
    head_style = (STYLE + AUDIT_STYLE if quality else STYLE) + (COMPARISON_STYLE if any(doc_type == "comparison" for doc_type, _, _ in content.values()) else "")
    body_open = SKIP_BODY if quality else "<body>"
    main_open = MAIN_OPEN if quality else "<main>"
    # the panel opens the report of the audit it shows: the page names the audits it shows (a page without the tag predates it)
    audits = ",".join(view["id"] for view in quality["shown"]) if quality else ""
    # words=False (a page to share) also leaves out the project's folder name and path: the title and header say only "Edit review"
    title = f"Edit review: {ws.folder.parent.name}" if words else "Edit review"
    where = f"{_text(ws.folder)}<br>" if words else ""
    parts = [f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="cutbridge-audits" content="{_text(audits)}">'
             f'<meta http-equiv="Content-Security-Policy" content="{_text(POLICY)}">'
             f'<meta name="viewport" content="width=device-width,initial-scale=1"><title>{_text(title)}</title>'
             f"<style>{head_style}</style></head>{body_open}<header><h1>{_text(title)}</h1>"
             f'<p class="meta">{where}Written {_text(timestamp(utc_now()))}. A copy of the workspace at that time: nothing on this page '
             f"changes the edit.</p></header>{main_open}"]
    if checked["problems"]:
        parts.append(f'<div class="notice"><strong>The journal check reports:</strong>{_value(checked["problems"])}</div>')
    for doc_id, (doc_type, _, _) in content.items():
        by_type.setdefault(doc_type, []).append(doc_id)
    links_toc = ([("sec-quality", "Quality")] if quality else []) + ([("sec-media", "To watch")] if free else []) + ([("sec-pairs", "Compared")] if pairs else []) + [
        (f"sec-{kind}", title) for kind, title in SECTIONS if kind in by_type] + ([("sec-library", "Decision library")] if decisions else []) + [
        ("sec-checks", "Checks of the conventions"), ("sec-journal", f"Journal ({len(entries)})")]
    parts.append('<nav class="toc" aria-label="Sections">' + "".join(f'<a href="#{anchor}">{_text(label)}</a>' for anchor, label in links_toc) + "</nav>")
    if quality:
        parts.append(_quality_html(quality, media))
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
            elif kind == "story":
                body.append(_document(doc_id, document, modified, skip=("sequences", "curve", "order", "discarded")) + _story(document))
            elif kind == "reference_departures":
                body.append(_departures_html(document))
            elif kind == "comparison":
                from . import revision_compare   # lazy, as _page imports direction: the comparison reads snapshots only when a page is written
                body.append(_comparison_html(revision_compare.page_view(ws, document), doc_id))
            elif kind == "material":
                body.append(f'<details{" open" if len(document.get("items", [])) <= OPEN_UP_TO else ""}>'
                            f'<summary>Material, {len(document.get("items", []))} items</summary>{_document(doc_id, document, modified)}</details>')
            else:
                body.append(_document(doc_id, document, modified))
        parts.append(f'<h2 id="sec-{kind}">{title}</h2>' + "".join(body))
    if decisions:
        parts.append(library_html(decisions))
    coherence = {key: value for key, value in checked["coherence"].items() if value and key != "kits"}
    if not words:
        coherence = _unworded(coherence)
    parts.append(f'<h2 id="sec-checks">Checks of the conventions</h2>{_looks_table(look_rows)}<article>{_value(coherence)}</article>')
    open_journal = " open" if len(entries) <= OPEN_UP_TO else ""
    parts.append(f'<h2 id="sec-journal">Journal ({len(entries)})</h2><details{open_journal}><summary>Journal entries</summary><ol>' + "".join(
        f'<li><time>{_text(entry.get("utc", ""))}</time> <strong>{_name(entry.get("kind", ""))}</strong> {_text(entry.get("text", "")) if words else ""} '
        f'<span class="meta">{_text(", ".join(map(str, entry["refs"])) if isinstance(entry.get("refs"), list) else "")}</span></li>' for entry in entries)
        + "</ol></details></main></body></html>")
    page = "".join(parts)
    if quality:   # every scroll container of a quality page can take the keyboard (the page's own tables included)
        page = page.replace('<div class="scroll">', '<div class="scroll" tabindex="0">')
    return page, len(content)


WORDS_KEYS = ("user_words", "outcome_words", "words", "quote")
BRIEF_SHARED = ("cutbridge_doc", "id", "mode", "genre", "deliveries", "budget")   # a brief is the person's request: only its facts are shared
FOLDERS = re.compile(r"""(?<![A-Za-z])(?:[A-Za-z]:|\\\\[^\\/<>"'|\r\n]+)(?:[\\/][^\\/<>"'|\r\n]+)*[\\/]""")   # the folders of an absolute path: its name is kept


def _unworded(value, doc_type=None):
    """A copy of a document without the user's own words at any depth (the page to share leaves them out)."""
    if isinstance(value, dict):
        if doc_type == "brief":
            facts = [{key: item[key] for key in ("topic", "strength", "forbids", "value") if key in item and not (key == "value" and isinstance(item[key], str))}
                     for item in value.get("statements", []) if isinstance(item, dict)]
            return {**{key: value[key] for key in BRIEF_SHARED if key in value}, **({"statements": facts} if facts else {})}
        theirs = value.get("by") == "user" or value.get("origin") in ("user", "quoted")
        return {key: _unworded(item) for key, item in value.items() if key not in WORDS_KEYS and not (theirs and key in ("text", "reason"))}
    if isinstance(value, list):
        return [_unworded(item) for item in value]
    return value


def _unmodified(content):
    return {doc_id: (doc_type, document) for doc_id, (doc_type, document, modified) in content.items() if not modified}


def _plain(value, unit=""):
    """A measured number with its unit (escaped); a missing one says so, never a blank."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "not measured"
    text = f"{value:.6g}" if isinstance(value, float) else str(value)
    return _text(f"{text} {unit}".strip())


def _count(counts, key):
    return str(counts[key]) if isinstance(counts.get(key), int) else "not recorded"


def _when(modified_ns):
    try:
        return timestamp(datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(microseconds=int(modified_ns) // 1000))
    except (OverflowError, ValueError, TypeError):
        return f"{modified_ns} ns since 1970"


def _instant(seconds, frame):
    return ", ".join(part for part in (None if seconds is None else f"{seconds:.3f} s", None if frame is None else f"frame {frame}") if part)


def _span(start, frame, end, end_frame):
    """A time as a person copies it into VEGAS: seconds to the millisecond and the frame number, from start to end when given."""
    return _text(" to ".join(part for part in (_instant(start, frame), _instant(end, end_frame)) if part))


def _dl(pairs):
    """A definition list: labels are plain text, values are HTML already escaped."""
    return "<dl>" + "".join(f"<dt>{_text(label)}</dt><dd>{value}</dd>" for label, value in pairs) + "</dl>"


def _status(target, *, verify_content=True):
    """Verify the digest once per audit, then recheck metadata before each still."""
    try:
        path = absolute_path(target["path"], file=True)
        metadata = path.stat()
        now = {"bytes": metadata.st_size, "modified_ns": str(metadata.st_mtime_ns)}
        same = now["bytes"] == target["bytes"] and now["modified_ns"] == target["modified_ns"]
        if same and verify_content and target.get("sha256"):
            from .media import file_sha256
            same = file_sha256(path) == target["sha256"]
    except (OSError, ToolError):
        return "gone", None
    return ("same" if same else "changed"), now


def _view(ws, docs, doc_id, document):
    """One audit as the page shows it: its findings in rank order (pages included), what is missing, and the state of its file."""
    counts = document.get("counts") if isinstance(document.get("counts"), dict) else {}
    total = sum(counts[key] for key in SEVERITIES) if all(isinstance(counts.get(key), int) for key in SEVERITIES) else None
    rows = [{**item, "pid": item.get("id") or f"{doc_id}_q{item['n']}"} for item in document.get("findings", [])]
    missing = []
    for page_id in document.get("pages", []):
        info = docs.get(page_id)
        if info is None or info.get("type") != "audit_page":
            missing.append((page_id, "is not in this workspace"))
            continue
        page, modified = ws.read(page_id, info)
        if not isinstance(page, dict) or modified:
            missing.append((page_id, "was modified outside CutBridge or is unreadable"))
        elif page.get("audit_key") != document.get("audit_key"):
            missing.append((page_id, "belongs to another audit"))
        else:
            rows += [{**item, "pid": item.get("id") or f"{doc_id}_q{item['n']}"} for item in page.get("findings", [])]
    rows.sort(key=lambda item: item["n"])
    if missing:
        from .quality import without   # here: quality imports direction, which imports this module
        document = without({"counts": counts, "coverage": [], "verdict": None, **document}, len(rows), len(missing))
    status, now = _status(document["target"])
    return {"id": doc_id, "document": document, "counts": counts, "rows": rows, "total": total, "missing": missing,
            "remaining": None if total is None else max(0, total - len(rows)), "status": status, "now": now}


def _quality(ws, bridge, ids):
    """The audits the page shows, and the rest as history. ids names the audits to show. Without them, the latest audit of each file
    version is shown. Size, modification time and the recorded SHA-256 distinguish exports at one path."""
    docs = ws.index()
    audits = sorted(((info["seq"], doc_id) for doc_id, info in docs.items() if info.get("type") == "audit"), reverse=True)
    readable = {}
    for _, doc_id in audits:
        document, modified = ws.read(doc_id, docs[doc_id])
        if isinstance(document, dict) and not modified and isinstance(document.get("target"), dict):
            readable[doc_id] = document
    if ids:
        chosen = []
        for index, doc_id in enumerate(ids):
            if docs.get(doc_id, {}).get("type") != "audit":
                raise ToolError(f"arguments.ids[{index}]: {doc_id} is not an audit of this workspace.")
            if doc_id not in readable:
                raise ToolError(f"arguments.ids[{index}]: audit {doc_id} is unreadable or was modified outside CutBridge; it cannot be shown.")
            if doc_id not in chosen:
                chosen.append(doc_id)
    else:
        chosen, versions = [], set()
        for _, doc_id in audits:
            if doc_id not in readable or "superseded_by" in docs[doc_id]:
                continue
            target = readable[doc_id]["target"]
            version = (os.path.normcase(os.path.normpath(str(target.get("path")))), target.get("bytes"), target.get("modified_ns"), target.get("sha256"))
            if version not in versions:
                versions.add(version)
                chosen.append(doc_id)
    views = [_view(ws, docs, doc_id, readable[doc_id]) for doc_id in chosen]
    shown = set(chosen)
    return {"present": bool(audits), "shown": views, "finding_of": {item["pid"] for view in views for item in view["rows"]},
            "history": [{"id": doc_id, "document": readable.get(doc_id), "info": docs[doc_id]} for _, doc_id in audits if doc_id not in shown],
            "notes": {}}


def _sheet(media_tools, cache, path, item, measures):
    """The frames before, at and after one finding, as one labelled sheet in the cache: {path, bytes, label}."""
    fps, duration = measures.get("fps"), measures.get("duration")
    rate = fps if isinstance(fps, (int, float)) and not isinstance(fps, bool) and fps > 0 else None
    if "start" in item:
        at = float(item["start"])
    elif rate:
        at = item["frame"] / rate
    else:
        raise ToolError("no frame rate was measured, so the frame cannot be placed")
    step = 1 / rate if rate else 0.0
    last = duration - 0.001 if isinstance(duration, (int, float)) and duration > 0.001 else None
    names = [("before", at - step), ("at", at), ("after", at + step)] if step else [("at", at)]
    tiles = []
    for word, time in names:
        time = max(0.0, time) if last is None else min(max(0.0, time), last)   # inside the file: a frame past its end is refused
        tiles.append({"path": str(path), "time": time, "label": f"{word} {time:.3f} s"})
    sheet = media_tools.frame_sheet(cache, tiles)
    return {"path": sheet["path"], "bytes": Path(sheet["path"]).stat().st_size,
            "label": f"Finding {item['n']} ({item['code']}), {tiles[len(tiles) // 2]['time']:.3f} s: frames before, at and after"}


def _stills(quality, count, size, cache, cache_error, place):
    """A labelled sheet of the frames around each finding that has a time, in rank order, while the page's budget holds. Only for a
    file unchanged since it was measured. place(sheet, index) copies each sheet into the report as it is made: the cache may prune
    it later. What is left out is said at its finding (quality['notes']). Returns [{name, path, label, pid, bytes}]."""
    from . import media as media_tools
    notes, out, total = quality["notes"], [], size
    for view in quality["shown"]:
        measures = view["document"].get("measures") if isinstance(view["document"].get("measures"), dict) else {}
        target = view["document"]["target"]
        for item in view["rows"]:
            if "start" not in item and "frame" not in item:
                continue
            if view["status"] != "same" or _status(target, verify_content=False)[0] != "same":
                text = "No still: the audited file is not the file measured (changed or gone on disk)."
            elif count + len(out) >= MAX_FILES:
                text = f"No still: the report holds {MAX_FILES} files, and the files given come first."
            elif cache is None:
                text = f"No still: {cache_error}"
            else:
                try:
                    with media_tools.content_keys({Path(target["path"]): target.get("sha256")}):
                        made = _sheet(media_tools, cache, target["path"], item, measures)
                    if total + made["bytes"] > MAX_MEDIA_BYTES:
                        text = f"No still: the report's limit of {MAX_MEDIA_BYTES // 2**20} MB is reached."
                    else:
                        name = place(Path(made["path"]), count + len(out) + 1)
                        out.append({"name": name, "path": made["path"], "label": made["label"], "pid": item["pid"], "bytes": made["bytes"]})
                        total += made["bytes"]
                        continue
                except (ToolError, OSError) as error:
                    text = f"No still: {error}"
            notes.setdefault(item["pid"], []).append(text)
    return out


def _cache(bridge):
    try:
        return bridge.media_cache(), None
    except ToolError as error:
        return None, str(error)


def _place(source, folder, index, cache):
    """One file copied into the report as NN.ext. A cache entry is hard-linked when the volume allows: the link keeps it when the
    cache prunes, and the copy of the link costs no bytes."""
    name = f"{index:02d}{source.suffix.lower()}"
    if cache is not None and inside_dir(source, cache):
        try:
            os.link(source, folder / name)
            return name
        except OSError:
            pass
    shutil.copyfile(source, folder / name)
    return name


def _finding_pairs(item):
    unit = item.get("unit", "")
    pairs = []
    if "value" in item:
        pairs.append(("Value", _plain(item["value"], unit)))
    if "limit" in item:
        pairs.append(("Limit", _plain(item["limit"], unit)))
    if "count" in item:
        pairs.append(("Count", _plain(item["count"])))
    pairs.append(("File time", _span(item.get("start"), item.get("frame"), item.get("end"), item.get("end_frame")) or "no time given"))
    if "timeline_start" in item or "timeline_frame" in item:
        pairs.append(("Project time", _span(item.get("timeline_start"), item.get("timeline_frame"), item.get("timeline_end"), None)))
    where = [f"track {item['track_index']}" if "track_index" in item else "", f"event {item['event_id']}" if "event_id" in item else ""]
    if any(where):
        pairs.append(("Track and event", _text(", ".join(part for part in where if part))))
    pairs.append(("Source of the measure", _text(item.get("source", "not recorded"))))
    if "evidence" in item:
        pairs.append(("Evidence", _text(f"{item['evidence'].get('kind', '')}: {item['evidence'].get('ref', '')}")))
    pairs.append(("Next step", _text(item.get("next", "not recorded"))))
    return pairs


def _finding_li(item, media_of, notes):
    """One finding: its severity and certainty in words, its message, the measure, its times, and its evidence under it."""
    pid = item["pid"]
    word, css = SEVERITIES[item["severity"]]
    head = (f'<p dir="auto"><span class="sev {css}"><i class="mark" aria-hidden="true"></i>{word}</span> '
            f'<span class="meta">{_text(item["certainty"])}, rank {item["n"]}, finding {_text(pid)}</span></p>')
    message = f'<p dir="auto"><strong>{_text(item["message"])}</strong></p>'
    grid = f'<div class="pair-grid">{"".join(_figure(entry) for entry in media_of[pid])}</div>' if pid in media_of else ""
    warnings = "".join(f'<p class="notice">{_text(text)}</p>' for text in notes.get(pid, []))
    return f'<li id="{_text(pid)}">{head}{message}{_dl(_finding_pairs(item))}{grid}{warnings}</li>'


def _findings_html(rows, media_of, notes):
    """The findings of one domain in rank order. Incidents of one code are grouped under a details element with their count;
    a group holding a blocker, or one of OPEN_UP_TO findings or fewer, starts open."""
    if not rows:
        return "<p>No finding in this domain.</p>"
    groups = {}
    for item in rows:
        groups.setdefault(item["code"], []).append(item)
    out = []
    for code, group in groups.items():
        if len(group) == 1:
            out.append(_finding_li(group[0], media_of, notes))
            continue
        opened = any(item["severity"] == "blocker" for item in group) or len(group) <= OPEN_UP_TO
        held = ", ".join(f"{sum(1 for item in group if item['severity'] == severity)} {SEVERITIES[severity][0].lower()}"
                         for severity in SEVERITIES if any(item["severity"] == severity for item in group))
        inner = "".join(_finding_li(item, media_of, notes) for item in group)
        out.append(f'<li><details{" open" if opened else ""}><summary>{_text(code)}: {len(group)} findings, ranks {group[0]["n"]} to '
                   f'{group[-1]["n"]} ({_text(held)})</summary><ol class="findings">{inner}</ol></details></li>')
    return f'<ol class="findings">{"".join(out)}</ol>'


def _tally(rows, checks):
    """(blockers, warnings, information, checks not done, human checks left) of one domain."""
    found = [sum(1 for item in rows if item["severity"] == severity) for severity in SEVERITIES]
    not_done = sum(1 for item in checks if item["status"] not in DONE and item["status"] != "human_required")
    human = sum(1 for item in checks if item["status"] == "human_required")
    return (*found, not_done, human)


def _state(tally, checks):
    """A domain's state in words: a domain with no check says so, as plainly as a fault."""
    labels = ("Blocker", "Warning", "Information", "Not done", "Human check left")
    parts = [f"{label}: {number}" for label, number in zip(labels, tally) if number]
    return "; ".join(parts) or ("No finding; every check here measured or not applicable" if checks else "No check recorded here")


def _domain_table(view):
    anchor, coverage, body = _text(view["id"]), view["document"].get("coverage", []), []
    for key, label in DOMAINS:
        rows = [item for item in view["rows"] if item["domain"] == key]
        checks = [item for item in coverage if item["domain"] == key]
        tally = _tally(rows, checks)
        cells = "".join(f'<td class="counts"><a href="#{anchor}-{key}">{number}</a></td>' for number in tally)
        body.append(f'<tr><th scope="row"><a href="#{anchor}-{key}">{_text(label)}</a></th><td>{_text(_state(tally, checks))}</td>{cells}</tr>')
    head = ('<thead><tr><th scope="col">Domain</th><th scope="col">State</th><th scope="col">Blockers</th><th scope="col">Warnings</th>'
            '<th scope="col">Information</th><th scope="col">Not done</th><th scope="col">Human left</th></tr></thead>')
    return (f'<div class="scroll"><table><caption>Domains: state, and the number of each kind (each number links to its domain)</caption>'
            f'{head}<tbody>{"".join(body)}</tbody></table></div>')


def _domain_sections(view, media_of, notes):
    anchor, coverage, out = _text(view["id"]), view["document"].get("coverage", []), []
    for key, label in DOMAINS:
        rows = [item for item in view["rows"] if item["domain"] == key]
        checks = [item for item in coverage if item["domain"] == key]
        out.append(f'<h5 id="{anchor}-{key}">{_text(label)}</h5>'
                   f'<p class="meta">{_text(_state(_tally(rows, checks), checks))}. <a class="back" href="#quality-{anchor}">Back to the dashboard</a></p>'
                   f"{_findings_html(rows, media_of, notes)}")
    return "".join(out)


def _checks_html(coverage):
    names, not_done = dict(DOMAINS), [item for item in coverage if item["status"] not in DONE and item["status"] != "human_required"]
    if not not_done:
        return "<p>None. Every check was measured or does not apply to this file.</p>"
    return "<ul>" + "".join(f"<li>{_text(item['check'])} ({_text(names[item['domain']])}): {_text(item['status'].replace('_', ' '))}, "
                            f"{'required' if item['required'] else 'optional'}. {_text(item.get('detail', ''))}</li>" for item in not_done) + "</ul>"


def _human_html(coverage):
    names, human = dict(DOMAINS), [item for item in coverage if item["status"] == "human_required"]
    if not human:
        return "<p>None recorded in this audit.</p>"
    return "<ul>" + "".join(f"<li>{_text(item['check'])} ({_text(names[item['domain']])}). {_text(item.get('detail', ''))}</li>"
                            for item in human) + "</ul>"


def _covers(document):
    if document.get("scope") != "linked":
        return "Render file only: no link to a VEGAS revision"
    links = document.get("links")
    return "Linked to a VEGAS revision and region" + (f": {_value(links)}" if links else ", no link details recorded")


def _audit_html(view, media_of, notes):
    """One audit: its verdict and file, the summary of its measures and findings, the domains, what was not done, then each domain."""
    document, target = view["document"], view["document"]["target"]
    anchor, counts, name = _text(view["id"]), view["counts"], Path(target["path"]).name
    measures = document.get("measures") if isinstance(document.get("measures"), dict) else {}
    recipe = document.get("recipe") if isinstance(document.get("recipe"), dict) else {}
    coverage = document.get("coverage", [])
    not_done = [item for item in coverage if item["status"] not in DONE and item["status"] != "human_required"]
    human = [item for item in coverage if item["status"] == "human_required"]
    notices = []
    if view["status"] == "changed":
        now = view["now"]
        how = ("same size and date, other content (its SHA-256 differs)" if all(now[key] == target[key] for key in now) else
               f"now {now['bytes']:,} bytes, modified {_when(now['modified_ns'])}. "
               f"It was measured with {target['bytes']:,} bytes, modified {_when(target['modified_ns'])}")
        notices.append(f"The file changed on disk since it was measured: {how}. Its findings describe the file as measured, not this one.")
    elif view["status"] == "gone":
        notices.append("The audited file is not on disk any more. Its findings describe the file as measured.")
    for page_id, reason in view["missing"]:
        if view["remaining"] is None:
            held = "The number of findings it held is not recorded."
        elif len(view["missing"]) == 1:
            held = f"It held {view['remaining']} finding(s)."
        else:
            held = f"The pages not shown hold {view['remaining']} finding(s) together."
        notices.append(f"Findings page {page_id} {reason}, so its findings are not shown. {held}")
    shown = f"{len(view['rows'])} shown" + ("" if view["total"] is None else f" of {view['total']} held")
    pairs = [
        ("File", f'<strong dir="auto">{_text(name)}</strong><br><span dir="auto">{_text(target["path"])}</span>'),
        ("Measured file", _text(f"{target['bytes']:,} bytes, modified {_when(target['modified_ns'])}")),
        ("On disk now", _text({"same": "the file measured", "changed": "changed since it was measured", "gone": "not on disk"}[view["status"]])),
        ("Measured on", _text(document.get("created_utc", "not recorded"))),
        ("Check version", _text(recipe.get("check_version", "not recorded"))),
        ("Covers", _covers(document)),
        ("Duration", _plain(measures.get("duration"), "s")),
        ("Picture", f"{_plain(measures.get('width'))} x {_plain(measures.get('height'))}, {_plain(measures.get('fps'), 'fps')}, "
                    f"{_plain(measures.get('frames'), 'frames')}"),
        ("Integrated loudness", _plain(measures.get("integrated_lufs"), "LUFS")),
        ("True peak", _plain(measures.get("true_peak_dbfs"), "dBFS")),
        ("Audio end difference", _plain(measures.get("av_end_delta_seconds"), "s")),
        ("Findings", f"{_count(counts, 'blocker')} blocker(s), {_count(counts, 'warning')} warning(s), "
                     f"{_count(counts, 'info')} information, {shown}"),
        ("Checks not done", f'<a href="#{anchor}-not-done">{len(not_done)}</a>'),
        ("Human checks left", f'<a href="#{anchor}-human-left">{len(human)}</a>'),
    ]
    domains = dict(DOMAINS)
    blockers = [item for item in view["rows"] if item["severity"] == "blocker"]
    listed = "".join(f'<li><a href="#{_text(item["pid"])}">{_text(item["message"])}</a> <span class="meta">rank {item["n"]}, '
                     f'{_text(domains[item["domain"]])}, {_text(item["code"])}</span></li>' for item in blockers)
    parts = [f'<section id="quality-{anchor}" aria-labelledby="qh-{anchor}"><h3 id="qh-{anchor}">Audit of {_text(name)}</h3>',
             f'<p class="verdict"><strong>{_text(VERDICTS.get(document.get("verdict"), "Verdict not recorded."))}</strong></p>']
    parts += [f'<p class="notice">{_text(text)}</p>' for text in notices]
    # Blockers come straight after the verdict: a reader sees them without scrolling past the domains and the checks.
    unseen = counts["blocker"] - len(blockers) if isinstance(counts.get("blocker"), int) else 0
    parts.append(f"<h4>Blockers</h4><ol>{listed}</ol>" if blockers else "" if unseen > 0 else
                 f'<p>No blocker was measured among the {len(view["rows"])} finding(s) shown.</p>')
    if unseen > 0:
        parts.append(f'<p class="notice">{unseen} blocker(s) are on findings pages that cannot be shown.</p>')
    parts.append(f"<h4>Summary</h4>{_dl(pairs)}")
    parts.append(f"<h4>Domains</h4>{_domain_table(view)}")
    parts.append(f'<h4 id="{anchor}-not-done">Checks not done</h4>{_checks_html(coverage)}')
    parts.append(f'<h4 id="{anchor}-human-left">Human checks left</h4>{_human_html(coverage)}')
    parts.append(f"<h4>Findings by domain</h4>{_domain_sections(view, media_of, notes)}</section>")
    return "".join(parts)


def _history_html(history):
    rows = []
    for item in history:
        doc_id, document, info = _text(item["id"]), item["document"], item["info"]
        link = f'<a href="../../documents/{doc_id}.json">Document</a>' if DOCUMENT_NAME.fullmatch(item["id"]) else "not linked"
        if document is None:
            cells = ("not read: modified outside CutBridge or unreadable", "not recorded", "not recorded")
        else:
            target = document["target"]
            when = _when(target["modified_ns"])
            cells = (f"{_text(Path(target['path']).name)}, {target['bytes']:,} bytes, modified {when}"
                     + (f", superseded by {_text(info['superseded_by'])}" if "superseded_by" in info else ""),
                     VERDICT_SHORT.get(document.get("verdict"), "not recorded"), _text(document.get("created_utc", "not recorded")))
        rows.append(f"<tr><td>{doc_id}</td><td>{cells[2]}</td><td>{cells[0]}</td><td>{cells[1]}</td><td>{link}</td></tr>")
    return (f'<details id="quality-history"{" open" if len(history) <= OPEN_UP_TO else ""}><summary>History: {len(history)} audit(s) not shown above</summary>'
            '<div class="scroll"><table><caption>Audits not shown above: older versions of a file, superseded audits, and audits that cannot be read</caption>'
            '<thead><tr><th scope="col">Audit</th><th scope="col">Measured on</th><th scope="col">File</th><th scope="col">Verdict</th>'
            '<th scope="col">Document</th></tr></thead><tbody>' + "".join(rows) + "</tbody></table></div></details>")


def _quality_html(quality, media):
    """The Quality part of the page: the dashboard and findings of each shown audit, then the history of the others."""
    media_of = {}
    for item in media:
        if "finding" in item:
            media_of.setdefault(item["finding"], []).append(item)
    parts = ['<h2 id="sec-quality">Quality</h2>',
             '<p class="meta">Quality audits measure each file against its limits, and list what could not be checked. '
             "Opening this page approves nothing: a pass is a technical result, and the human checks stay with the user.</p>"]
    if not quality["shown"]:
        parts.append('<p class="notice">No audit can be shown: every audit here is history, superseded, modified outside CutBridge or unreadable.</p>')
    parts += [_audit_html(view, media_of, quality["notes"]) for view in quality["shown"]]
    if quality["history"]:
        parts.append(_history_html(quality["history"]))
    return "".join(parts)


def write(ws, bridge, files=(), ids=None, stills=False, words=True):
    """Write <workspace>/reports/NNNN/report.html with copies of `files` ({path, label?, finding?}) beside it; returns their paths.
    ids names the quality audits to show (default: the latest of each file version); stills adds the frames around each finding.
    words=False leaves out the user's words and the project's names and paths: a page to share, which loads nothing outside itself."""
    sources = [absolute_path(item["path"], file=True, label=f"arguments.files[{index}].path") for index, item in enumerate(files)]
    for index, source in enumerate(sources):
        if source.suffix.lower() not in IMAGES + VIDEOS:
            raise ToolError(f"arguments.files[{index}].path: a report shows {', '.join(IMAGES + VIDEOS)} files (got {source.name})")
    size = sum(source.stat().st_size for source in sources)
    if size > MAX_MEDIA_BYTES:
        raise ToolError(f"arguments.files: {size / 1e6:.0f} MB to copy, more than {MAX_MEDIA_BYTES / 1e6:.0f} MB. Pass evidence clips instead of full renders.")
    quality = _quality(ws, bridge, ids)
    for index, item in enumerate(files):
        if item.get("finding") is not None and item["finding"] not in quality["finding_of"]:
            raise ToolError(f"arguments.files[{index}].finding: {item['finding']} is not a finding of an audit this report shows "
                            "(name its audit in ids).")
    labels, pids = [item.get("label") or source.name for item, source in zip(files, sources)], [item.get("finding") for item in files]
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
        cache, cache_error = _cache(bridge)
        # Caller files are copied before any sheet is made: making a sheet may prune the cache, and a caller file can be a cache entry.
        entries = [{"name": _place(source, target, index, cache), "path": str(source), "label": label, "pid": pid}
                   for index, (source, label, pid) in enumerate(zip(sources, labels, pids), 1)]
        if stills:
            made = _stills(quality, len(sources), size, cache, cache_error, lambda sheet, index: _place(sheet, target, index, cache))
            entries += [{"name": item["name"], "path": str(item["path"]), "label": item["label"], "pid": item["pid"]} for item in made]
            size += sum(item["bytes"] for item in made)
        media = [{"name": entry["name"], "id": f"m-{index:02d}", "path": entry["path"], "label": entry["label"],
                  **({"finding": entry["pid"]} if entry["pid"] else {})} for index, entry in enumerate(entries, 1)]
        from . import preferences   # the local page shows the user's words; the library action's default reply does not
        decisions = preferences.library(bridge, ws, words=words)
        page, documents = _page(ws, bridge, media, quality if quality["present"] else None, decisions if decisions["cases"] else None, words)
        if not words:
            page = FOLDERS.sub("", page)
        (target / "report.html").write_text(page, "utf-8", newline="\n")
    except BaseException:
        shutil.rmtree(target, ignore_errors=True)   # this call created it
        raise
    return {"path": str(target / "report.html"), "documents": documents, "media": [str(target / entry["name"]) for entry in entries],
            "bytes": size + len(page.encode("utf-8")), "next": "Give the user this path to open in a browser. It is their view of the workspace, not an approval."}
