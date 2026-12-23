"""Quality audits in the edit review report (docs/art-direction.md, Report): synthetic files, audits written with direction.put_server.

No VEGAS. Tests that decode a clip need FFmpeg and are skipped without it.
"""

from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from cutbridge import direction, media, report
from cutbridge.bridge import Bridge
from cutbridge.schemas import ToolError

HAVE_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
AUTHOR = {"agent": "Test agent", "model": "test-model"}
KEY = "0123456789abcdef01234567"
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
MEASURES = {"duration": 6.0, "frames": 180, "width": 1920, "height": 1080, "fps": 30.0, "integrated_lufs": -14.1,
            "true_peak_dbfs": -1.2, "av_end_delta_seconds": -0.04, "black_seconds": 0.0}
COVERAGE = [{"check": "black", "domain": "video", "status": "measured", "required": True, "findings": 0},
            {"check": "loudness", "domain": "audio", "status": "measured", "required": True, "findings": 0}]
os.environ.pop("CUTBRIDGE_CACHE_DIR", None)


def finding(n, severity="warning", code="audio_ends_early", domain="sync", **extra):
    return {"n": n, "domain": domain, "code": code, "severity": severity, "certainty": "measured", "message": f"Finding {n}.",
            "source": "FFmpeg stream times", **extra}


def counted(items):
    return {key: sum(1 for item in items if item["severity"] == key) for key in ("blocker", "warning", "info")}


def make_clip(path):
    subprocess.run([shutil.which("ffmpeg"), "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=320x180:rate=25", "-t", "3",
                    "-pix_fmt", "yuv420p", str(path)], check=True, timeout=120)


def luminance(colour):
    channels = [int(colour[at:at + 2], 16) / 255 for at in (1, 3, 5)]
    linear = [value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4 for value in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast(first, second):
    high, low = sorted((luminance(first), luminance(second)), reverse=True)
    return (high + 0.05) / (low + 0.05)


class Page(HTMLParser):
    """What the tests read of a report: tags, attributes, ids (and whether each sits in a closed details), headings and text."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tags, self.attributes, self.text, self.ids, self.closed, self.headings, self.stack = set(), [], [], [], {}, [], []

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        self.tags.add(tag)
        self.attributes += attrs
        if "id" in values:
            self.ids.append(values["id"])
            self.closed[values["id"]] = any(state == "closed" for _, state in self.stack)
        if re.fullmatch(r"h[1-6]", tag):
            self.headings.append(int(tag[1]))
        if tag not in VOID:
            self.stack.append((tag, "closed" if tag == "details" and "open" not in values else "open"))

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                break

    def handle_data(self, data):
        self.text.append(data)

    def words(self):
        return " ".join(self.text)


def parse(path):
    page = Page()
    page.feed(Path(path).read_text("utf-8"))
    return page


class QualityReport(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop("CUTBRIDGE_OUTPUT_ROOT", None)
        self.bridge = Bridge(self.root / "bridge")
        self.folder = self.root / "edit" / "direction"
        self.folder.parent.mkdir()
        self.folder.mkdir()
        self.bridge.call("cutbridge_direction", {"action": "init", "workspace": str(self.folder)})
        self.ws = direction.Workspace(self.folder, self.bridge.home)
        self.clip = self.root / "edit" / "clip.mp4"
        self.clip.write_bytes(b"first version")

    def audit(self, path=None, findings=(), pages=(), held=None, verdict=None, coverage=COVERAGE, measures=None, **extra):
        """A stored audit of `path` (the clip by default). held: every finding it counts, its pages included."""
        held = list(findings if held is None else held)
        if verdict is None:
            verdict = "fail" if counted(held)["blocker"] else "review" if counted(held)["warning"] else "pass"
        fields = {"target": direction.identity(path or self.clip), "audit_key": KEY, "verdict": verdict, "scope": extra.pop("scope", "render"),
                  "counts": counted(held), "measures": measures or MEASURES, "recipe": {"check_version": "1.4.0"},
                  "coverage": list(coverage), "findings": list(findings), "pages": list(pages), **extra}
        return self.store("audit", fields)

    def page_of(self, findings, number=1):
        return self.store("audit_page", {"audit_key": KEY, "page": number, "findings": list(findings)})

    def store(self, doc_type, fields):
        return direction.put_server(self.ws, doc_type, fields, AUTHOR)["id"]

    def report(self, **arguments):
        reply = self.bridge.call("cutbridge_direction", {"action": "report", "workspace": str(self.folder), **arguments})
        return reply, parse(reply["path"])

    def test_a_page_without_audits_keeps_the_page_it_was(self):
        reply, page = self.report()
        text = Path(reply["path"]).read_text("utf-8")
        self.assertIn(report.STYLE, text)
        self.assertNotIn(report.AUDIT_STYLE.strip(), text)
        self.assertNotIn("sec-quality", page.ids)
        self.assertNotIn("main", page.ids)
        self.assertNotIn("skip", str(page.attributes))
        self.assertIn("<body><header>", text)
        self.assertIn("<main>", text)

    def test_the_latest_audit_of_each_file_version_is_shown_and_the_rest_is_history(self):
        first = self.audit(findings=[finding(1)])
        again = self.audit(findings=[finding(1)])   # the same file version, audited again
        self.clip.write_bytes(b"second, longer version")
        second = self.audit(findings=[finding(1, code="other_note", domain="editing")])
        _, page = self.report()
        self.assertIn(f"quality-{again}", page.ids)
        self.assertIn(f"quality-{second}", page.ids)
        self.assertNotIn(f"quality-{first}", page.ids)
        self.assertIn(("href", f"../../documents/{first}.json"), page.attributes)
        self.assertIn("changed on disk since it was measured", page.words())   # the first version's audit no longer matches the file
        self.assertIn("Review: no blocker, but warnings to read.", page.words())
        _, shown = self.report(ids=[first])
        self.assertIn(f"quality-{first}", shown.ids)
        self.assertNotIn(f"quality-{second}", shown.ids)

    def test_ids_name_audits_to_show_and_refuse_what_cannot_be_shown(self):
        audit_id = self.audit(findings=[finding(1)])
        with self.assertRaisesRegex(ToolError, "is not an audit of this workspace"):
            self.report(ids=["0123456789abcdef"])
        path = self.folder / "documents" / f"{audit_id}.json"
        document = json.loads(path.read_text("utf-8"))
        document["verdict"] = "pass"   # changed by hand
        path.write_text(json.dumps(document), "utf-8")
        with self.assertRaisesRegex(ToolError, "modified outside CutBridge"):
            self.report(ids=[audit_id])
        _, page = self.report()   # not refused without ids: the audit is history, and the page says why
        self.assertIn("not read: modified outside CutBridge or unreadable", page.words())
        self.assertIn("No audit can be shown", page.words())

    def test_totals_come_from_the_audit_and_its_pages_and_a_missing_page_is_said(self):
        page_findings = [finding(3, severity="info", code="low_note", domain="editing"), finding(4)]
        page_id = self.page_of(page_findings)
        audit_findings = [finding(1, severity="blocker", code="black_long", domain="video", start=2.0, end=2.5, frame=60), finding(2)]
        self.audit(findings=audit_findings, pages=[page_id], held=audit_findings + page_findings)
        _, page = self.report()
        self.assertIn("1 blocker(s), 2 warning(s), 1 information, 4 shown of 4 held", page.words())
        self.assertIn("Fail: a blocker was measured.", page.words())
        (self.folder / "documents" / f"{page_id}.json").unlink()
        _, page = self.report()
        self.assertIn(f"Findings page {page_id} was modified outside CutBridge or is unreadable, so its findings are not shown. It held 2 finding(s).",
                      page.words())
        self.assertIn("2 shown of 4 held", page.words())
        self.assertIn("kept_findings (Technical integrity): incomplete, required. 2 of 4 findings are lost: 1 page(s) missing or modified", page.words())

    def test_an_audit_with_a_lost_page_is_never_shown_as_complete(self):
        kept, lost = finding(1), finding(2)
        page_id = self.page_of([lost])
        self.audit(findings=[kept], pages=[page_id], held=[kept, lost])
        (self.folder / "documents" / f"{page_id}.json").unlink()
        _, page = self.report()
        self.assertIn("Incomplete: a required check was not measured.", page.words())
        self.assertNotIn("Every check was measured", page.words())
        blocker = self.page_of([finding(2, severity="blocker")])
        self.clip.write_bytes(b"another version of the file")
        second = self.audit(findings=[kept], pages=[blocker], held=[kept, finding(2, severity="blocker")])
        (self.folder / "documents" / f"{blocker}.json").unlink()
        _, page = self.report(ids=[second])
        self.assertIn("1 blocker(s) are on findings pages that cannot be shown.", page.words())
        self.assertNotIn("No blocker was measured", page.words())

    def test_a_page_of_another_audit_is_left_out(self):
        foreign = self.store("audit_page", {"audit_key": KEY[::-1], "page": 2, "findings": [finding(2, message="From elsewhere.")]})
        self.audit(findings=[finding(1)], pages=[foreign], held=[finding(1), finding(2)])
        _, page = self.report()
        self.assertIn(f"Findings page {foreign} belongs to another audit", page.words())
        self.assertNotIn("From elsewhere.", page.words())

    def test_findings_are_grouped_by_domain_and_a_blocker_is_never_in_a_closed_details(self):
        blocker = finding(1, severity="blocker", code="black_long", domain="video", start=0.5, end=0.6, frame=15)
        repeated = [finding(n, start=n / 10, end=n / 10 + 0.02, frame=n) for n in range(2, 242)]
        audit = self.audit(findings=[blocker, *repeated])
        _, page = self.report()
        self.assertFalse(page.closed[f"{audit}_q1"])
        self.assertTrue(page.closed[f"{audit}_q2"])   # one of 240 repeated incidents: under a closed details
        self.assertIn("audio_ends_early: 240 findings, ranks 2 to 241 (240 warning)", page.words())
        self.assertEqual(sum(1 for item in page.ids if item.startswith(f"{audit}_q")), 241)
        self.clip.write_bytes(b"another version of the file")   # the same code 20 times, one of them a blocker: the group is open
        audit = self.audit(findings=[finding(1, severity="blocker"), *(finding(n) for n in range(2, 21))])
        _, page = self.report()
        self.assertFalse(page.closed[f"{audit}_q1"])

    def test_times_and_frames_are_shown_in_the_file_and_in_the_project(self):
        self.audit(findings=[finding(1, start=0.5, end=0.6, frame=15, end_frame=18, timeline_start=10.5, timeline_end=10.6, timeline_frame=315)])
        _, page = self.report()
        self.assertIn("0.500 s, frame 15 to 0.600 s, frame 18", page.words())
        self.assertIn("10.500 s, frame 315 to 10.600 s", page.words())

    def test_files_given_with_a_finding_show_under_it_and_a_pair_is_side_by_side(self):
        other = self.root / "edit" / "other.mp4"
        other.write_bytes(b"second file")
        audit = self.audit(findings=[finding(1, start=0.5, end=0.6, frame=15)])
        reply, page = self.report(files=[{"path": str(self.clip), "label": "Before", "finding": f"{audit}_q1"},
                                         {"path": str(other), "label": "After", "finding": f"{audit}_q1"}])
        html = Path(reply["path"]).read_text("utf-8")
        block = html.split(f'<li id="{audit}_q1">', 1)[1].split("</li>", 1)[0]
        self.assertIn('id="m-01"', block)
        self.assertIn('id="m-02"', block)
        self.assertNotIn("To watch", page.words())
        with self.assertRaisesRegex(ToolError, "is not a finding of an audit this report shows"):
            self.report(files=[{"path": str(self.clip), "finding": "0123456789abcdef_q1"}])

    @unittest.skipUnless(HAVE_FFMPEG, "FFmpeg is needed to make the stills")
    def test_stills_are_made_for_findings_with_a_time_and_the_budget_is_said(self):
        make_clip(self.clip)
        measures = {**MEASURES, "duration": 3.0, "fps": 25.0, "frames": 75}
        self.audit(findings=[finding(n, start=0.2 * n, end=0.2 * n + 0.04, frame=5 * n) for n in range(1, 4)] + [finding(4)], measures=measures)
        reply, page = self.report(stills=True)
        self.assertEqual(len(reply["media"]), 3)
        self.assertIn("Finding 1 (audio_ends_early)", page.words())
        with patch.object(report, "MAX_FILES", 2):
            reply, page = self.report(stills=True)
        self.assertEqual(len(reply["media"]), 2)
        self.assertIn("No still: the report holds 2 files, and the files given come first.", page.words())

    @unittest.skipUnless(HAVE_FFMPEG, "FFmpeg is needed to make the stills")
    def test_a_still_copy_survives_the_cache_being_pruned(self):
        make_clip(self.clip)
        self.audit(findings=[finding(1, start=0.5, end=0.52, frame=12)], measures={**MEASURES, "duration": 3.0, "fps": 25.0, "frames": 75})
        reply, _ = self.report(stills=True)
        copy = Path(reply["media"][0])
        cache = self.bridge.media_cache()
        linked = [path for path in cache.rglob("*.jpg") if path.stat().st_ino == copy.stat().st_ino]
        self.assertTrue(linked, "the copy should be a hard link of the cached sheet on this volume")
        for path in cache.rglob("*.jpg"):
            path.unlink()
        self.assertGreater(len(copy.read_bytes()), 0)

    def test_nothing_is_generated_without_stills_or_files(self):
        self.audit(findings=[finding(1, start=0.5, end=0.6, frame=12)])
        with patch("cutbridge.media.frame_sheet", side_effect=AssertionError("a still was generated")):
            _, page = self.report()
        self.assertIn("quality-", " ".join(page.ids))

    def test_a_still_is_not_made_from_a_file_changed_since_it_was_measured(self):
        self.audit(findings=[finding(1, start=0.5, end=0.6, frame=12)])
        self.clip.write_bytes(b"changed after the audit, longer")
        with patch("cutbridge.media.frame_sheet", side_effect=AssertionError("a still was generated")):
            reply, page = self.report(stills=True)
        self.assertEqual(reply["media"], [])
        self.assertIn("No still: the audited file is not the file measured", page.words())
        self.clip.write_bytes(b"0123456789")
        self.audit(findings=[finding(1, start=0.5, end=0.6, frame=12)])
        self.clip.write_bytes(b"9876543210")   # as long as before: only the time tells
        os.utime(self.clip, ns=(1, self.clip.stat().st_mtime_ns + 10**9))
        _, page = self.report()
        self.assertEqual(page.words().count("changed on disk since it was measured"), 2)

    def test_a_report_written_while_the_audited_file_is_gone_says_so(self):
        self.audit(findings=[finding(1, start=0.5, end=0.6, frame=12)])
        self.clip.unlink()
        reply, page = self.report(stills=True)
        self.assertIn("The audited file is not on disk any more", page.words())
        self.assertIn("No still: the audited file is not the file measured", page.words())
        self.assertEqual(reply["media"], [])

    def test_hostile_and_right_to_left_text_is_shown_as_text(self):
        clip = self.root / "edit" / "a&b'c \u05e9\u05dc\u05d5\u05dd e\u0301.mp4"
        clip.write_bytes(b"x")
        attack = "<img src=x onerror=alert(1)>"
        self.audit(path=clip, findings=[finding(1, message=attack, code="x_y", source=attack, next="\"'><script>alert(2)</script>")])
        _, page = self.report()
        self.assertNotIn("img", page.tags)
        self.assertNotIn("script", page.tags)
        self.assertFalse(any(name.startswith("on") for name, _ in page.attributes))
        self.assertIn(attack, page.words())
        self.assertIn("a&b'c \u05e9\u05dc\u05d5\u05dd e\u0301.mp4", page.words())
        picture, label = self.root / "edit" / "p.png", "x\" onerror=\"alert(3)\" <b>"
        picture.write_bytes(b"\x89PNG")
        _, page = self.report(files=[{"path": str(picture), "label": label}])
        self.assertIn(("alt", label), page.attributes)
        self.assertFalse(any(name.startswith("on") for name, _ in page.attributes))
        self.assertNotIn("b", page.tags)

    def test_zero_findings_and_no_sound_are_said(self):
        measures = {key: value for key, value in MEASURES.items() if key != "integrated_lufs"}
        self.audit(findings=[], measures=measures, verdict="pass")
        _, page = self.report()
        text = page.words()
        self.assertIn("Pass: no blocker or warning was measured.", text)
        self.assertIn("No blocker was measured among the 0 finding(s) shown.", text)
        self.assertIn("No finding; every check here measured or not applicable", text)
        self.assertIn("No check recorded here", text)
        self.assertIn("Integrated loudness", text)
        self.assertIn("not measured", text)

    def test_checks_not_done_and_human_checks_are_listed_in_the_summary(self):
        coverage = [{"check": "loudness", "domain": "audio", "status": "unavailable", "required": True, "detail": "no sound track"},
                    {"check": "editorial_read", "domain": "human", "status": "human_required", "required": False,
                     "detail": "a person watches the cut"}]
        self.audit(findings=[], coverage=coverage, verdict="incomplete")
        _, page = self.report()
        text = page.words()
        self.assertIn("Incomplete: a required check was not measured.", text)
        self.assertIn("loudness (Sound): unavailable, required. no sound track", text)
        self.assertIn("editorial_read (Human review). a person watches the cut", text)
        self.assertIn("Not done: 1", text)
        for status in ("stale", "truncated", "incomplete"):
            self.clip.write_bytes(status.encode())
            audit = self.audit(findings=[], coverage=[{"check": "export_receipt", "domain": "integrity", "status": status, "required": True, "detail": "why"}], verdict="incomplete")
            _, page = self.report(ids=[audit])
            self.assertIn(f"export_receipt (Technical integrity): {status}, required. why", page.words())
        self.assertIn("Human check left: 1", text)

    def test_two_thousand_findings_are_all_reachable_and_the_build_is_timed(self):
        found = [finding(n, start=n / 100, end=n / 100 + 0.01, frame=n) for n in range(1, 2001)]
        # A document holds 256 KB: the audit holds findings 1 to 500, two pages hold the rest (direction.py, audit_page).
        pages = [self.page_of(found[500:1250], number=1), self.page_of(found[1250:], number=2)]
        self.audit(findings=found[:500], pages=pages, held=found)
        started = time.perf_counter()
        reply, page = self.report()
        elapsed = time.perf_counter() - started
        self.assertEqual(sum(1 for item in page.ids if re.fullmatch(r"[0-9a-f]+_q\d+", item)), 2000)
        self.assertLess(elapsed, 60)
        self.assertGreater(os.path.getsize(reply["path"]), 0)

    def test_the_page_is_script_free_and_loads_nothing(self):
        self.audit(findings=[finding(1, severity="blocker", domain="video", start=1.0, end=1.1, frame=30)])
        _, page = self.report()
        self.assertIn(("content", report.POLICY), page.attributes)
        self.assertIn(("http-equiv", "Content-Security-Policy"), page.attributes)
        self.assertFalse(page.tags & {"script", "iframe", "object", "embed", "link", "form", "base", "svg", "img"})
        for name, value in page.attributes:
            self.assertFalse(name.startswith("on"), name)
            if name in ("src", "href"):
                self.assertFalse(value.startswith(("http:", "https:", "//")), value)
            if name == "style":
                self.assertTrue(report.STYLE_VALUE.fullmatch(value), value)

    def test_navigation_is_anchored_and_headings_do_not_skip_a_level(self):
        self.audit(findings=[finding(1, severity="blocker", domain="video", start=1.0, end=1.1, frame=30)])
        _, page = self.report()
        links = [value[1:] for name, value in page.attributes if name == "href" and value.startswith("#")]
        self.assertTrue(set(links) <= set(page.ids), sorted(set(links) - set(page.ids)))
        self.assertEqual(len(page.ids), len(set(page.ids)))
        self.assertIn(("href", "#main"), page.attributes)
        self.assertIn("main", page.ids)
        self.assertTrue({value for name, value in page.attributes if name == "aria-labelledby"} <= set(page.ids))
        self.assertEqual(page.headings[0], 1)
        for previous, level in zip(page.headings, page.headings[1:]):
            self.assertLessEqual(level, previous + 1)

    def test_severity_colours_meet_the_contrast_rules_in_both_schemes(self):
        colours = re.findall(r"--(blocker|warning|info):(#[0-9a-f]{6})", report.AUDIT_STYLE)
        self.assertEqual(len(colours), 6)
        for palette, grounds in ((colours[:3], ("#ffffff", "#f0f0f0")), (colours[3:], ("#121212", "#202020"))):
            for name, colour in palette:
                for ground in grounds:
                    self.assertGreaterEqual(contrast(colour, ground), 4.5, (name, colour, ground))   # marks use the same colour: 3:1 holds too
        self.assertIn("details:not([open])>summary::after", report.AUDIT_STYLE)   # paper says which groups were left closed
        self.assertNotIn("border-left", report.AUDIT_STYLE)
        self.assertNotIn("gradient", report.AUDIT_STYLE)
        self.assertTrue(all(ord(character) < 128 for character in report.AUDIT_STYLE))

    def test_a_workspace_copied_elsewhere_reports_the_same_audits(self):
        audit = self.audit(findings=[finding(1)])
        copied = self.root / "copied"
        shutil.copytree(self.folder, copied)
        reply = self.bridge.call("cutbridge_direction", {"action": "report", "workspace": str(copied)})
        self.assertIn(f"quality-{audit}", parse(reply["path"]).ids)

    def test_the_clock_rounds_before_it_splits_minutes(self):
        self.assertEqual(report._clock(1799, 30), "1:00.0")   # 59.97 s: "0:60.0" before the fix
        self.assertEqual(report._clock(3599, 60), "1:00.0")
        self.assertEqual(report._clock(1805, 30), "1:00.2")

    def test_a_file_with_a_finding_and_compared_as_a_sketch_keeps_each_id_once(self):
        audit = self.audit(findings=[finding(1, start=0.5, end=0.6, frame=15)])
        proposal = self.store("proposal", {"scope": "edit", "kind": "repair", "starting_point": "a cut"})
        sketch = self.store("sketch", {"proposal": proposal, "output": direction.identity(self.clip), "kind": "rhythm_mockup"})
        self.store("evaluation", {"level": "edit", "evaluator": {"blind": True}, "compared": [sketch]})
        _, page = self.report(files=[{"path": str(self.clip), "label": "Before", "finding": f"{audit}_q1"}])
        self.assertEqual(sorted({item for item in page.ids if page.ids.count(item) > 1}), [])
        self.assertIn("pair-m-01", page.ids)

    @unittest.skipUnless(HAVE_FFMPEG, "FFmpeg is needed to make the stills")
    def test_a_cache_entry_given_as_a_file_survives_the_pruning_that_stills_cause(self):
        make_clip(self.clip)
        cache = self.bridge.media_cache()
        cache.mkdir(parents=True, exist_ok=True)
        content = b"given sheet " * 33000   # about 400 KB: more than the limit below, while one sheet of three frames is well under it
        given = cache / ("ab" * 12 + ".jpg")   # a name the cache prunes; it is the oldest entry, so pruning removes it first
        given.write_bytes(content)
        old = time.time() - 5 * 86400
        os.utime(given, (old, old))
        measures = {**MEASURES, "duration": 3.0, "fps": 25.0, "frames": 75}
        self.audit(findings=[finding(n, start=0.2 * n, end=0.2 * n + 0.04, frame=5 * n) for n in range(1, 4)], measures=measures)
        with patch.object(media, "CACHE_LIMIT", 200000):   # the first sheet goes over the limit and prunes the given file
            reply, page = self.report(files=[{"path": str(given), "label": "Given"}], stills=True)
        self.assertEqual(len(reply["media"]), 4)
        self.assertEqual(Path(reply["media"][0]).read_bytes(), content)
        self.assertNotIn("No still", page.words())

    def test_blockers_follow_the_verdict_and_a_missing_next_step_is_said(self):
        blocker = finding(1, severity="blocker", domain="video", start=1.0, end=1.1, frame=30)
        audit = self.audit(findings=[blocker, finding(2)])
        reply, page = self.report()
        html = Path(reply["path"]).read_text("utf-8")
        listed = html[html.index("<h4>Blockers</h4>"):html.index("<h4>Summary</h4>")]
        self.assertLess(html.index("Fail: a blocker was measured."), html.index("<h4>Blockers</h4>"))
        self.assertLess(html.index("<h4>Blockers</h4>"), html.index("<h4>Domains</h4>"))
        self.assertIn(f'href="#{audit}_q1"', listed)
        self.assertNotIn(f'href="#{audit}_q2"', listed)
        self.assertIn("Next step", page.words())
        self.assertIn("not recorded", page.words())


if __name__ == "__main__":
    unittest.main()
