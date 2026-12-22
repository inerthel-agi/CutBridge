"""Effects engine (cutbridge_fx_preview).

Two groups: effect files, values and shader text are checked without FFmpeg; rendering is checked with the real FFmpeg and is skipped
where its libplacebo filter cannot run (no Vulkan device, as on a build server). Nothing here runs in VEGAS.
"""
import hashlib
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from cutbridge import fx, media
from cutbridge.bridge import Bridge
from cutbridge.schemas import ToolError, validate_tool

from test_evidence import delayed_sound, first_loud
from test_media import FFMPEG, HAVE_MEDIA_TOOLS, SKIP_REASON, ffmpeg, white_source
from test_profiles import shifted

DIM = {"cutbridge_effect": 1, "name": "dim", "version": 2, "engine": "shader", "description": "Multiplies the picture.",
       "replaces": ["S_Flicker"], "window": {"pre_frames": 0, "post_frames": 4},
       "params": {"gain": {"type": "number", "min": 0, "max": 2, "default": 1, "curve": True},
                  "tint": {"type": "color", "default": "#ffffff"},
                  "taps": {"type": "integer", "min": 1, "max": 8, "default": 2},
                  "invert": {"type": "boolean", "default": False}},
       "levels": {"dark": {"gain": 0.25}}}
DIM_SHADER = """//!HOOK MAIN
//!BIND HOOKED
//!DESC dim
vec4 hook() {
    vec3 c = HOOKED_tex(HOOKED_pos).rgb * P_GAIN(CB_REL) * P_TINT * float(P_TAPS) / float(P_TAPS);
    if (P_INVERT == 1) c = 1.0 - c;
    return vec4(c, 1.0);
}
"""
# What FFmpeg 8.1 printed for a shader with an undeclared name, at log level error, while exiting 0 (measured 2026-11-09).
SHADERC_LOG = ("[libplacebo @ 0000016e6b121700] shaderc output:\ninput:6: error: 'nope' : undeclared identifier\n\n"
               "[libplacebo @ 0000016e6b121700] shaderc compile status 'error' (1 errors, 0 warnings)\n")

os.environ.pop("CUTBRIDGE_CACHE_DIR", None)   # a developer's own cache must not receive test files


def placebo_works():
    try:
        return subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=s=64x36:d=0.1", "-vf", "libplacebo", "-frames:v", "1",
                               "-f", "null", "-"], capture_output=True, timeout=60).returncode == 0
    except (OSError, TypeError, subprocess.TimeoutExpired):
        return False


HAVE_PLACEBO = HAVE_MEDIA_TOOLS and placebo_works()


def write_effect(folder, spec, shader=DIM_SHADER):
    target = folder / spec["name"]
    target.mkdir(parents=True, exist_ok=True)
    (target / "effect.json").write_text(json.dumps(spec), "utf-8")
    (target / "shader.hook").write_text(shader, "utf-8")
    return target


def cell_luma(image, index, columns):
    """Mean luma (0..255) of one tile of a single-row strip."""
    done = subprocess.run([FFMPEG, "-v", "error", "-i", str(image), "-vf", f"crop=iw/{columns}:ih:{index}*iw/{columns}:0", "-frames:v", "1",
                           "-pix_fmt", "gray", "-f", "rawvideo", "-"], capture_output=True, check=True)
    return sum(done.stdout) / len(done.stdout)


def cell_psnr(image, other, index, columns):
    """PSNR (dB) between the same tile of two single-row strips; 99 when they are identical."""
    crop = f"crop=iw/{columns}:ih:{index}*iw/{columns}:0"
    done = subprocess.run([FFMPEG, "-hide_banner", "-i", str(image), "-i", str(other), "-lavfi", f"[0:v]{crop}[a];[1:v]{crop}[b];[a][b]psnr", "-f", "null", "-"],
                          capture_output=True, text=True)
    value = done.stderr.split("average:")[1].split()[0]
    return 99.0 if value == "inf" else float(value)


BUILT_IN = ("chroma_zoom", "color_grade", "exposure_bump", "film_grain", "film_halation", "identity", "impact_bloom", "transform_blur", "vignette_soft")


class EffectFileTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.home = self.base / "bridge"
        self.effects = self.base / "effects"
        write_effect(self.effects, DIM)

    def test_the_users_folder_is_searched_before_the_built_in_effects(self):
        self.assertEqual(fx.effect_dirs(self.home), [self.effects, fx.BUILTIN])
        self.assertTrue(fx.load("identity", self.home)["builtin"])
        write_effect(self.effects, {**DIM, "name": "identity", "version": 7})
        self.assertEqual((fx.load("identity", self.home)["version"], fx.load("identity", self.home)["builtin"]), (7, False))
        with patch.dict(os.environ, {"CUTBRIDGE_EFFECTS": str(self.base / "elsewhere")}):
            self.assertEqual(fx.load("identity", self.home)["version"], 1)

    def test_the_built_in_effects_load_and_every_level_resolves(self):
        self.assertEqual(sorted(path.name for path in fx.BUILTIN.iterdir() if path.is_dir()), list(BUILT_IN))
        for name in BUILT_IN:
            effect = fx.load(name)
            self.assertTrue(effect["builtin"] and effect["description"], name)
            for level in [None, *effect["levels"]]:
                text = fx.compose([{"effect": effect, "values": fx.resolve(effect, level), "anchor_frame": 3}], 60)
                self.assertEqual(text.count("//!HOOK MAIN"), len(effect["passes"]), name)
        # A move that is over must leave the picture alone: these levels start from, and return to, the untouched picture.
        moves = fx.load("transform_blur")["levels"]
        self.assertEqual((moves["shake"]["shake"][0][1], moves["shake"]["shake"][-1][1], moves["punch"]["zoom"][0][1], moves["punch"]["zoom"][-1][1],
                          moves["whip_out"]["shift_x"][0][1], moves["whip_in"]["shift_x"][-1][1]), (0, 0, 1, 1, 0, 0))

    def test_names_cannot_leave_the_effect_folders(self):
        for name in ("../dim", "dim/..", "Dim", "", "a" * 41, "dim.json", 3):
            with self.assertRaisesRegex(ToolError, "effect name"):
                fx.load(name, self.home)
        with self.assertRaisesRegex(ToolError, "Unknown effect"):
            fx.load("missing", self.home)

    def test_a_wrong_effect_file_is_refused_with_its_reason(self):
        cases = [({**DIM, "extra": 1}, "unexpected fields: extra"), ({**DIM, "cutbridge_effect": 2}, "cutbridge_effect"),
                 ({**DIM, "name": "other"}, "folder's name"), ({**DIM, "version": 0}, "version"), ({**DIM, "version": True}, "version"),
                 ({**DIM, "engine": "filter"}, "engine"), ({**DIM, "window": {"pre_frames": -1}}, "window"),
                 ({**DIM, "params": {"Gain": {"type": "number", "default": 1}}}, "parameter Gain"),
                 ({**DIM, "params": {"gain": {"type": "text", "default": "x"}}, "levels": {}}, "needs a type"),
                 ({**DIM, "params": {"gain": {"type": "number", "default": 5, "max": 2}}, "levels": {}}, "between"),
                 ({**DIM, "params": {"gain": {"type": "integer", "default": 1, "curve": True}}, "levels": {}}, "only a number"),
                 ({**DIM, "params": {"gain": {"type": "number", "default": 1, "note": "x"}}, "levels": {}}, "fields are"),
                 ({**DIM, "levels": {"dark": {"missing": 1}}}, "level dark"), ({**DIM, "levels": {"dark": {"gain": 9}}}, "between")]
        for spec, reason in cases:
            (self.effects / "dim" / "effect.json").write_text(json.dumps(spec), "utf-8")
            with self.assertRaisesRegex(ToolError, reason, msg=reason):
                fx.load("dim", self.home)
        (self.effects / "dim" / "effect.json").write_text("{not json", "utf-8")
        with self.assertRaisesRegex(ToolError, "must be JSON"):
            fx.load("dim", self.home)

    def test_a_wrong_shader_file_is_refused(self):
        cases = [("vec4 hook() { return vec4(1.0); }\n", "before the first //!HOOK"), ("//!HOOK MAIN\n//!BIND HOOKED\n\n", "needs one //!HOOK MAIN line and a body"),
                 ("//!DESC no hook\nvec4 hook() { return vec4(1.0); }\n", "needs one //!HOOK MAIN"),
                 (DIM_SHADER.replace("//!HOOK MAIN", "//!HOOK CHROMA"), "needs one //!HOOK MAIN"),
                 (DIM_SHADER.replace("//!HOOK MAIN", "//!HOOK MAIN\n//!HOOK LINEAR"), "needs one //!HOOK MAIN"),
                 (DIM_SHADER.replace("//!DESC dim", "//!WHEN HOOKED.w 100 >"), "line 3: //!PARAM, //!TEXTURE and //!WHEN"),
                 ("//!PARAM gain\n//!TYPE float\n1.0\n" + DIM_SHADER, "line 1: //!PARAM"), (DIM_SHADER + "//!TEXTURE noise\n//!SIZE 1 1\n00\n", "line 9: //!PARAM"),
                 ("//" + "x" * 70000, "limited to")]
        for shader, reason in cases:
            write_effect(self.effects, DIM, shader)
            with self.assertRaisesRegex(ToolError, reason, msg=reason):
                fx.load("dim", self.home)
        (self.effects / "dim" / "shader.hook").unlink()
        with self.assertRaisesRegex(ToolError, "shader.hook cannot be read"):
            fx.load("dim", self.home)

    def test_the_catalog_lists_a_broken_effect_with_its_error(self):
        write_effect(self.effects, {**DIM, "name": "broken", "engine": "filter"})
        (self.effects / "Not-An-Effect").mkdir()
        listed = {entry["name"]: entry for entry in fx.catalog(self.home)["effects"]}
        self.assertEqual(sorted(listed), sorted(["broken", "dim", "lut", *BUILT_IN]))
        self.assertIn("engine", listed["broken"]["error"])
        self.assertEqual((listed["dim"]["levels"], listed["dim"]["builtin"], listed["identity"]["builtin"]), ({"dark": {"gain": 0.25}}, False, True))
        self.assertEqual(listed["dim"]["params"]["gain"], DIM["params"]["gain"])
        self.assertNotIn("passes", listed["dim"])

    def test_values_come_from_the_default_then_the_level_then_the_caller(self):
        effect = fx.load("dim", self.home)
        self.assertEqual(fx.resolve(effect), {"gain": 1, "tint": "#ffffff", "taps": 2, "invert": False})
        self.assertEqual(fx.resolve(effect, "dark")["gain"], 0.25)
        self.assertEqual(fx.resolve(effect, "dark", {"gain": 0.5, "taps": 4.0, "tint": "#FF8000", "invert": True}),
                         {"gain": 0.5, "tint": "#ff8000", "taps": 4, "invert": True})
        self.assertEqual(fx.resolve(effect, params={"gain": [[0, 1], [4, 0, "smooth"]]})["gain"], [[0, 1, "linear"], [4, 0, "smooth"]])

    def test_values_outside_the_effects_schema_are_refused(self):
        effect = fx.load("dim", self.home)
        cases = [({"gain": 2.5}, "between 0 and 2"), ({"gain": "1.0); discard; //"}, "finite number"), ({"gain": True}, "finite number"),
                 ({"gain": float("nan")}, "finite number"), ({"taps": 2.5}, "whole number"), ({"taps": [[0, 1], [2, 2]]}, "not a curve"),
                 ({"tint": "red"}, "#rrggbb"), ({"tint": "#ffffff; x"}, "#rrggbb"), ({"invert": 1}, "true or false"), ({"speed": 1}, "no parameter speed"),
                 ({"gain": [[0, 1]]}, "2 to 32 points"), ({"gain": [[0, 1]] * 33}, "2 to 32 points"), ({"gain": [[0, 1], [0, 0]]}, "after the previous"),
                 ({"gain": [[0, 1], [4, 3]]}, "between 0 and 2"), ({"gain": [[0, 1], [4, 0, "bounce"]]}, "interpolation must be"),
                 ({"gain": [[0, 1], 4]}, r"\[frame, value\]"), ({"gain": [[0, 1], [1e9, 0]]}, "frame must be between")]
        for params, reason in cases:
            with self.assertRaisesRegex(ToolError, reason, msg=reason):
                fx.resolve(effect, params=params)
        with self.assertRaisesRegex(ToolError, "no level bright; its levels: dark"):
            fx.resolve(effect, "bright")

    def test_the_shader_text_is_written_from_checked_values_only(self):
        chain = [{"effect": "dim", "anchor_frame": 16, "params": {"gain": [[-2, 1], [0, 0.5, "hold"], [4.5, 0, "smooth"]], "tint": "#ff8000", "invert": True}},
                 {"effect": "identity"}]
        text = fx.compose(fx.resolve_chain(chain, self.home), 59.94)
        lines = text.splitlines()
        self.assertEqual(lines[:3], ["//!HOOK MAIN", "//!BIND HOOKED", "//!DESC dim"])
        for expected in ("#define CB_FPS (59.94)", "#define CB_FRAME ((frame - 1) / 2)", "#define CB_FRAME ((frame - 2) / 2)",
                         "#define CB_REL (float(CB_FRAME) - (16.0))", "#define P_TINT vec3(1.0, 0.50196078, 0.0)",
                         "#define P_TAPS (2)", "#define P_INVERT 1", "float cb_gain(float f) {", "    if (f <= -2.0) return 1.0;",
                         "    if (f < 0.0) return 1.0;", "    if (f < 4.5) return mix(0.5, 0.0, smoothstep(0.0, 1.0, (f - (0.0)) / 4.5));",
                         "    return 0.0;", "#define P_GAIN(f) cb_gain(f)"):
            self.assertIn(expected, lines)
        # The body follows a #line that names its own first line in shader.hook, so a compile error points into the author's file.
        self.assertEqual(lines[lines.index("#line 4") + 1], "vec4 hook() {")
        self.assertEqual(text.count("//!HOOK MAIN"), 2)
        self.assertTrue(text.endswith("#line 4\nvec4 hook() {\n    return HOOKED_tex(HOOKED_pos);\n}\n"))
        constant = fx.compose(fx.resolve_chain([{"effect": "dim", "level": "dark"}], self.home), 30)
        self.assertIn("#define P_GAIN(f) (0.25)", constant)
        self.assertIn("#define CB_FRAME ((frame - 1) / 1)", constant)
        self.assertIn("#define CB_REL (float(CB_FRAME) - (0.0))", constant)

    def test_every_pass_of_a_shader_gets_the_values_and_its_own_line(self):
        write_effect(self.effects, DIM, DIM_SHADER + "\n//!HOOK MAIN\n//!BIND HOOKED\n//!SAVE DIMMED\n\nvec4 hook() { return HOOKED_tex(HOOKED_pos); }\n")
        text = fx.compose(fx.resolve_chain([{"effect": "dim"}], self.home), 30)
        self.assertEqual(text.count("#define P_GAIN(f) (1.0)"), 2)
        self.assertIn("//!SAVE DIMMED\n#define CB_FPS", text)
        self.assertIn("#line 13\n\nvec4 hook() { return HOOKED_tex(HOOKED_pos); }", text)

    def test_shader_errors_are_read_from_the_log_because_ffmpeg_exits_zero(self):
        self.assertIsNone(fx.shader_error(""))
        self.assertIsNone(fx.shader_error("[mp4 @ 0001] some other warning\n"))
        self.assertRegex(fx.shader_error(SHADERC_LOG), r"did not compile.*line 6: 'nope' : undeclared identifier$")
        self.assertRegex(fx.shader_error("[libplacebo @ 0001] Failed creating render pass\n"), "libplacebo failed: .*render pass")

    def test_a_failed_shader_publishes_no_strip(self):
        source, cache = self.base / "clip.mp4", self.base / "media-cache"
        source.write_bytes(b"not decoded in this test")
        seen = {}

        def fake_run(command, timeout, cwd=None):
            seen.update(command=command, cwd=cwd, shader=(Path(cwd) / command[command.index("-filter_complex") + 1].split("custom_shader_path=")[1].split(",")[0]).read_text("utf-8"))
            Path(command[command.index("-q:v") + 2]).write_bytes(b"a picture rendered without the effect")
            return SimpleNamespace(stderr=SHADERC_LOG.encode(), stdout=b"", returncode=0)
        meta = {"duration": 10.0, "streams": [{"type": "video", "fps": 30.0, "variable_rate": False, "start_time": 0.0}]}
        with patch.object(media, "info", return_value=meta), patch.object(media, "_tool", return_value="ffmpeg"), patch.object(media, "_run", fake_run):
            with self.assertRaisesRegex(ToolError, "line 6"):
                fx.preview(cache, self.home, source, 2.0, [{"effect": "dim"}], frames=4, step=2)
        self.assertEqual(list(cache.iterdir()), [])
        self.assertEqual(seen["cwd"], cache)
        graph = seen["command"][seen["command"].index("-filter_complex") + 1]
        # The strip branch is 0.8.0's (scale, tile; the height now follows the display shape, the same size for square pixels); the
        # other copies of the same frames are measured.
        self.assertRegex(graph, r"^\[0:v\]trim=end_frame=7,split\[raw\]\[plain\];\[raw\]libplacebo=custom_shader_path=\.[0-9a-f]{24}-[0-9a-f]{32}\.hook,"
                                r"select='not\(mod\(n\\,2\)\)',split=3\[shown\]\[fx\]\[fxm\];\[plain\]select='not\(mod\(n\\,2\)\)',split=2\[srcg0\]\[srcm\];"
                                r"\[shown\]scale=384:'round\(384/dar/2\)\*2',setsar=1,tile=4x1\[view\];")
        self.assertEqual(seen["command"][seen["command"].index("-ss") + 1], f"{59.5 / 30:.6f}")
        self.assertIn("#define P_GAIN(f) (1.0)", seen["shader"])
        self.assertNotIn(str(source), " ".join(seen["command"][seen["command"].index("-filter_complex"):]))

    def test_a_failed_or_timed_out_run_leaves_nothing_in_the_cache(self):
        # Simulated: FFmpeg wrote part of its outputs, then its deadline passed (media._run raises ToolError on a timeout). A real
        # shader that never ends is not run here: it could reset the graphics driver.
        source, cache = self.base / "clip.mp4", self.base / "media-cache"
        source.write_bytes(b"not decoded in this test")

        def fake_run(command, timeout, cwd=None):
            for part in command:
                if isinstance(part, str) and part.startswith(".") and not part.endswith(".hook"):
                    (Path(cwd) / part).write_bytes(b"partial")
            Path(command[command.index("-movflags") + 2] if "-movflags" in command else command[command.index("-q:v") + 2]).write_bytes(b"partial")
            raise ToolError("ffmpeg exceeded 300s; nothing was changed")
        meta = {"duration": 10.0, "streams": [{"type": "video", "fps": 30.0, "variable_rate": False, "start_time": 0.0, "width": 160, "height": 90},
                                              {"type": "audio"}]}
        with patch.object(media, "info", return_value=meta), patch.object(media, "_tool", return_value="ffmpeg"), patch.object(media, "_run", fake_run), \
                patch.object(fx, "_probe", return_value=({}, None)):
            for options in ({"frames": 4}, {"frames": 30, "output": "clip", "audio": True, "roi": [{"x": 0, "y": 0, "width": 0.5, "height": 0.5}]}):
                with self.assertRaisesRegex(ToolError, "exceeded 300s|No encoder worked"):
                    fx.preview(cache, self.home, source, 2.0, [{"effect": "dim"}], **options)
                self.assertEqual(list(cache.iterdir()), [], options)

    def test_the_seek_counts_from_the_files_start(self):
        # FFmpeg counts an input -ss from the file's earliest stream: only the picture's lead over that start is added, never its
        # absolute start_time (adding it showed frames 15 later on a 30 fps file whose streams both start at 0.5 s).
        source, cache = self.base / "late.mkv", self.base / "media-cache"
        source.write_bytes(b"x")
        for video_start, audio_start, shifted in ((0.5, 0.5, True), (0.5, 0.0, False), (0.0, 0.5, False), (0.0, 0.0, False)):
            meta = {"duration": 10.0, "streams": [{"type": "video", "fps": 30.0, "variable_rate": False, "start_time": video_start},
                                                  {"type": "audio", "start_time": audio_start}]}
            lead = video_start - min(video_start, audio_start)
            with patch.object(media, "info", return_value=meta):
                facts = fx._range(cache, self.home, source, 2.0, 4, [{"effect": "dim"}])
                beside = fx._beside(cache, {"path": str(source), "start": 2.0}, 4, 30.0)
                first = fx._range(cache, self.home, source, 0, 4, [{"effect": "dim"}])
            expected = ["-ss", f"{59.5 / 30 + lead:.6f}"]
            self.assertEqual((facts["seek"], beside["seek"], facts["shifted"]), (expected, expected, shifted), (video_start, audio_start))
            # Frame 0 of a picture that starts after the sound is reached by a seek too, so a clip's sound starts with it.
            self.assertEqual(first["seek"], ["-ss", f"{lead - 0.5 / 30:.6f}"] if lead else [], (video_start, audio_start))

    def test_a_clip_is_every_frame_and_at_most_600(self):
        source, cache = self.base / "clip.mp4", self.base / "media-cache"
        source.write_bytes(b"x")
        with patch.object(media, "_run", side_effect=AssertionError("FFmpeg must not run")):
            for options in ({"frames": 601}, {"frames": 10, "step": 2}):
                with self.assertRaisesRegex(ToolError, "every frame"):
                    fx.preview(cache, self.home, source, 0, [{"effect": "dim"}], output="clip", **options)

    def test_measurements_from_grey_frames(self):
        width, height = media.STATS_SIZE
        white, black_left = bytes([255]) * width * height, b"".join(bytes([0] * 16 + [255] * (width - 16)) for _ in range(height))
        edges = fx._edges(white + black_left, white + white, 2, 3)
        self.assertEqual((edges["ok"], edges["found_total"], edges["found"][0]["frame"], edges["found"][0]["side"]), (False, 1, 3, "left"))
        self.assertTrue(fx._edges(black_left, black_left, 1, 1)["ok"])   # black that was already in the source is not the effect's doing
        windows = [("dim", {"pre_frames": 1, "post_frames": 2}, 4), ("identity", {}, 0)]
        outside = fx._outside([float("inf"), 30.0, float("inf"), 20.0, 39.0, 41.0], windows, 1)
        self.assertEqual((outside["ok"], outside["windows"], outside["no_window"], [row["frame"] for row in outside["changed"]]),
                         (False, [[3, 6]], ["identity"], [1]))   # frames 3 and 4 are inside the window, 5 is at 41 dB
        self.assertTrue(fx._outside([float("inf")] * 3, [("identity", {}, 0)], 1)["ok"])
        self.assertEqual(fx._flicker([128, 64, 128, 64, 128]), (3, 64.0))
        self.assertEqual(fx._flicker([100, 100.5, 101, 101.5]), (0, 0.5))
        stats = self.base / "stats.txt"
        stats.write_text("n:1 mse_avg:0.00 mse_y:0.00 psnr_avg:inf psnr_y:inf \nn:2 mse_avg:1.0 mse_y:1.0 psnr_avg:48.13 psnr_y:48.13 \n")
        self.assertEqual(fx._scores(stats, 2), [float("inf"), 48.13])
        self.assertIsNone(fx._scores(stats, 3))   # one line per frame or nothing
        stats.write_text("n:1 Y:0.847458 All:0.847458 (8.166098)\n")
        self.assertEqual(fx._scores(stats, 1), [0.847458])

    def test_exposure_reports_the_frame_the_effect_washes_out(self):
        width, height = fx.EXPOSURE_TILE

        def strip(*tiles):   # one row of uniform grey tiles
            return bytes(value for _ in range(height) for tile in tiles for value in [tile] * width)
        washed = fx._exposure(strip(100, 250, 100), strip(100, 100, 100), 3, 3, 2)
        self.assertEqual((washed["exposure"]["peak"]["frame"], washed["exposure"]["added_white_points"]), (2, 100.0))
        self.assertRegex(washed["warnings"][0], "Frame 2 is 100.0 % near-white against 0.0 %")
        bright = fx._exposure(strip(250, 250), strip(250, 250), 2, 2, 1)   # already white without the effect: not its doing
        self.assertEqual((bright["exposure"]["added_white_points"], bright["warnings"]), (0.0, []))

    def test_preview_refuses_what_it_cannot_render_before_running_ffmpeg(self):
        source, cache = self.base / "clip.mp4", self.base / "media-cache"
        source.write_bytes(b"x")

        def meta(**video):
            return {"duration": 2.0, "streams": [{"type": "video", "fps": 30.0, "variable_rate": False, **video}]}
        with patch.object(media, "_run", side_effect=AssertionError("FFmpeg must not run")):
            with patch.object(media, "info", return_value=meta(variable_rate=True)), self.assertRaisesRegex(ToolError, "constant frame rate"):
                fx.preview(cache, self.home, source, 0, [{"effect": "dim"}])
            with patch.object(media, "info", return_value=meta()), self.assertRaisesRegex(ToolError, "past the end"):
                fx.preview(cache, self.home, source, 1.6, [{"effect": "dim"}])
            with patch.object(media, "info", return_value=meta()), self.assertRaisesRegex(ToolError, "no level"):
                fx.preview(cache, self.home, source, 0, [{"effect": "dim", "level": "none"}])

    def test_tool_arguments(self):
        here = str(Path(__file__))
        self.assertEqual(validate_tool("cutbridge_fx_preview", {}), {})
        validate_tool("cutbridge_fx_preview", {"source": here, "start": 1.5, "frames": 12.0, "chain": [
            {"effect": "dim", "level": "dark", "anchor_frame": -3, "params": {"gain": [[0, 1], [4, 0, "smooth"]]}}]})
        for arguments, reason in (({"chain": [{"effect": "dim"}]}, "source, start and chain"), ({"source": here, "start": 0}, "source, start and chain"),
                                  ({"frames": 5}, "source, start and chain"),
                                  ({"source": here + ".missing", "start": 0, "chain": [{"effect": "dim"}]}, "does not exist"),
                                  ({"source": here, "start": 0, "chain": []}, "items"), ({"source": here, "start": 0, "chain": [{"effect": "../dim"}]}, "invalid format"),
                                  ({"source": here, "start": 0, "chain": [{"effect": "dim", "shader": "x"}]}, "unexpected fields"),
                                  ({"source": here, "start": 0, "chain": [{"effect": "dim"}], "frames": 37}, "at most 36"),
                                  ({"source": "clip.mp4", "start": 0, "chain": [{"effect": "dim"}]}, "absolute"),
                                  ({"source": here, "start": 0, "chain": [{"effect": "dim"}], "output": "clip", "frames": 601}, "at most 600"),
                                  ({"source": here, "start": 0, "chain": [{"effect": "dim"}], "output": "both"}, "must be one of"),
                                  ({"source": here, "start": 0, "chain": [{"effect": "dim"}], "output": "clip", "step": 2}, "step applies to a strip"),
                                  ({"source": here, "start": 0, "chain": [{"effect": "dim"}], "output": "clip", "columns": 3}, "columns applies to a strip"),
                                  ({"source": here, "start": 0, "chain": [{"effect": "dim"}], "audio": True}, "needs output clip"),
                                  ({"source": here, "start": 0, "chain": [{"effect": "dim"}], "beside": {"path": "clip.mp4", "start": 0}}, "absolute"),
                                  ({"source": here, "start": 0, "chain": [{"effect": "dim"}], "beside": {"path": here + ".missing", "start": 0}}, "does not exist"),
                                  ({"source": here, "start": 0, "chain": [{"effect": "dim"}], "beside": {"path": here}}, "start is required"),
                                  ({"source": here, "start": 0, "chain": [{"effect": "dim"}], "roi": [{"x": 0.8, "y": 0, "width": 0.5, "height": 0.5}]}, "inside the frame"),
                                  ({"source": here, "start": 0, "chain": [{"effect": "dim"}], "roi": [{"x": 0, "y": 0, "width": 0.005, "height": 0.5}]}, "at least 0.01"),
                                  ({"source": here, "start": 0, "chain": [{"effect": "dim"}], "roi": [{"x": 0, "y": 0, "width": 0.1, "height": 0.1}] * 5}, "items")):
            with self.assertRaisesRegex(ToolError, reason, msg=reason):
                validate_tool("cutbridge_fx_preview", arguments)
        validate_tool("cutbridge_fx_preview", {"source": here, "start": 0, "chain": [{"effect": "dim"}], "output": "clip", "frames": 600, "step": 1, "audio": True,
                                               "beside": {"path": here, "start": 0}, "roi": [{"x": 0.25, "y": 0.5, "width": 0.5, "height": 0.5}]})

    def test_the_tool_lists_effects_without_ffmpeg(self):
        with patch.object(media, "_run", side_effect=AssertionError("FFmpeg must not run")):
            listed = Bridge(self.home).call("cutbridge_fx_preview", {})
        self.assertEqual([entry["name"] for entry in listed["effects"]], sorted(["dim", "lut", *BUILT_IN]))
        self.assertEqual(listed["folders"], [str(self.effects), str(fx.BUILTIN)])


class FakeTools:
    """Stands in for ffmpeg and ffprobe: ffmpeg "writes" the clip it was asked for, ffprobe describes the source or that clip."""
    def __init__(self, frames, colour=None, written=None, log=b"", failing=(), during=None):
        self.frames, self.colour = frames, colour or {}
        self.written = self.colour if written is None else written
        self.log, self.failing, self.during, self.commands = log, failing, during, []

    def run(self, command, timeout, cwd=None):
        self.commands.append((command, cwd))
        if command[0] == "ffprobe":
            counted = "-count_frames" in command
            stream = {**(self.written if counted else self.colour), **({"nb_read_frames": str(self.frames)} if counted else {})}
            return SimpleNamespace(stdout=json.dumps({"streams": [stream]}).encode(), stderr=b"", returncode=0)
        if self.during:
            self.during()
        if command[command.index("-c:v") + 1] in self.failing:
            raise ToolError("ffmpeg failed: no such encoder here")
        Path(command[-1]).write_bytes(b"clip")
        return SimpleNamespace(stdout=b"", stderr=self.log, returncode=0)

    def encodes(self):
        return [command for command, _ in self.commands if command[0] == "ffmpeg"]


class BakeTests(unittest.TestCase):
    """Bakes with stand-ins for ffmpeg and ffprobe: what is written, when, and what a failure leaves."""
    META = {"duration": 10.0, "source": "ffprobe version test", "streams": [{"type": "video", "fps": 30.0, "variable_rate": False, "start_time": 0.0,
                                                                              "width": 160, "height": 90, "pix_fmt": "yuv420p"}]}

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.home, self.cache, self.out = self.base / "bridge", self.base / "media-cache", self.base / "fx"
        self.out.mkdir()
        write_effect(self.base / "effects", DIM)
        self.source = self.base / "clip one.mp4"
        self.source.write_bytes(b"source bytes")
        self.bridge = Bridge(self.home)
        for patcher in (patch.object(media, "info", return_value=self.META), patch.object(media, "_tool", side_effect=lambda name: name)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def item(self, **changes):
        return {"source": str(self.source), "start": 2.0, "frames": 4, "chain": [{"effect": "dim", "level": "dark"}], **changes}

    def tools(self, **options):
        tools = FakeTools(options.pop("frames", 4), **options)
        patcher = patch.object(media, "_run", tools.run)
        patcher.start()
        self.addCleanup(patcher.stop)
        return tools

    def job(self, bakes, wait=0.0):
        receipt = self.bridge.call("cutbridge_fx_bake", {"output_dir": str(self.out), "bakes": bakes}, wait)
        for owner in list(self.bridge._bakes.values()):
            owner.join(30)
        return receipt, self.bridge.job_status(receipt["job_id"])

    def test_a_bake_warns_of_hdr_and_alpha_it_does_not_keep(self):
        self.tools(colour={"color_transfer": "smpte2084", "color_primaries": "bt2020"})
        receipt = fx.bake(self.cache, self.home, self.item(), self.out)
        self.assertEqual([warning for warning in receipt["warnings"] if "smpte2084" in warning],
                         ["The source's transfer is smpte2084 (HDR): the clip carries the same tags, but its pixels went through an 8-bit "
                          "path without tone mapping; check it before use."])
        alpha = {**self.META, "streams": [{**self.META["streams"][0], "pix_fmt": "yuva420p"}]}
        self.tools()
        with patch.object(media, "info", return_value=alpha):
            receipt = fx.bake(self.cache, self.home, self.item(start=3.0), self.out)
        self.assertIn("The source has an alpha channel (yuva420p); the clip has none.", receipt["warnings"])
        self.assertFalse(any("HDR" in warning for warning in receipt["warnings"]))

    def test_a_reused_clip_carries_the_current_warnings_of_its_source(self):
        # A receipt written before a warning existed: the reply on reuse adds it, without encoding or writing anything.
        streams = self.META["streams"][0]
        cases = ((self.META, {"color_transfer": "smpte2084", "color_primaries": "bt2020"}, "smpte2084"),
                 (self.META, {"color_transfer": "arib-std-b67"}, "arib-std-b67"),
                 ({**self.META, "streams": [{**streams, "pix_fmt": "yuva420p"}]}, {}, "alpha channel"),
                 ({**self.META, "streams": [{**streams, "pix_fmt": "yuv420p10le"}]}, {}, "yuv420p10le"))
        for start, (meta, colour, word) in enumerate(cases, 1):
            with self.subTest(word=word), patch.object(media, "info", return_value=meta):
                tools = self.tools(colour=colour, failing=("h264_nvenc",))   # the processor fallback: a warning of that run, kept
                fresh = fx.bake(self.cache, self.home, self.item(start=float(start)), self.out)
                current = [warning for warning in fresh["warnings"] if word in warning]
                self.assertEqual(len(current), 1, fresh["warnings"])
                clip, receipt = Path(fresh["output"]), Path(fresh["output"]).with_suffix(".json")
                old = json.loads(receipt.read_text("utf-8"))
                old["warnings"] = [warning for warning in old["warnings"] if word not in warning]
                receipt.write_text(json.dumps(old), "utf-8")
                before = (receipt.read_bytes(), clip.read_bytes(), clip.stat().st_mtime_ns)
                again = fx.bake(self.cache, self.home, self.item(start=float(start)), self.out)
                self.assertEqual((again["cache_hit"], again["warnings"]), (True, old["warnings"] + current))
                self.assertTrue(any("Encoded on the processor" in warning for warning in again["warnings"]))
                self.assertEqual((len(tools.encodes()), (receipt.read_bytes(), clip.read_bytes(), clip.stat().st_mtime_ns)), (2, before))
        self.tools(colour={"color_range": "tv"})   # an opaque 8-bit SDR source gains nothing on reuse
        fresh = fx.bake(self.cache, self.home, self.item(start=6.0), self.out)
        self.assertEqual((fresh["warnings"], fx.bake(self.cache, self.home, self.item(start=6.0), self.out)["warnings"]), ([], []))

    def test_a_bake_writes_the_clip_and_its_receipt_and_the_same_request_reuses_them(self):
        tools = self.tools(colour={"color_range": "tv", "color_space": "bt709"})
        receipt = fx.bake(self.cache, self.home, self.item(), self.out)
        output = Path(receipt["output"])
        self.assertRegex(output.name, r"^clip one\.fx-[0-9a-f]{12}\.mp4$")
        self.assertEqual(sorted(path.name for path in self.out.iterdir()), [output.with_suffix(".json").name, output.name])
        self.assertEqual(output.read_bytes(), b"clip")
        self.assertEqual((receipt["frames"], receipt["fps"], receipt["duration"], receipt["width"], receipt["height"], receipt["encoder"], receipt["cache_hit"]),
                         (4, 30.0, round(4 / 30, 6), 160, 90, "h264_nvenc", False))
        self.assertEqual(receipt["source"], {"path": str(self.source), "bytes": 12, "modified_ns": self.source.stat().st_mtime_ns, "start": 2.0, "start_frame": 60})
        self.assertEqual((receipt["colour"], receipt["warnings"], receipt["chain"][0]["params"]["gain"]), ({"color_range": "tv", "color_space": "bt709"}, [], 0.25))
        stored = json.loads(output.with_suffix(".json").read_text("utf-8"))
        self.assertEqual(stored, {key: value for key, value in receipt.items() if key != "cache_hit"})
        (command, cwd), = [entry for entry in tools.commands if entry[0][0] == "ffmpeg"]
        self.assertEqual(cwd, self.out)
        self.assertRegex(command[command.index("-vf") + 1],
                         r"^trim=end_frame=4,libplacebo=custom_shader_path=\.[0-9a-f]{32}\.cutbridge-fx\.hook,setpts=N\*1/\(30\*TB\),format=yuv420p$")
        self.assertEqual(command[command.index("-ss") + 1], f"{59.5 / 30:.6f}")
        for option, value in (("-c:v", "h264_nvenc"), ("-fps_mode", "cfr"), ("-r", "30/1"), ("-pix_fmt", "yuv420p"), ("-color_range", "tv"), ("-colorspace", "bt709"), ("-map", "0:v:0")):
            self.assertEqual(command[command.index(option) + 1], value)
        self.assertNotIn("-color_trc", command)   # a tag the source does not carry is not invented
        self.assertEqual(self.source.read_bytes(), b"source bytes")
        again = fx.bake(self.cache, self.home, self.item(), self.out)
        self.assertEqual((again["cache_hit"], again["output"], len(tools.encodes())), (True, receipt["output"], 1))

    def test_the_clip_is_named_by_everything_that_changes_its_picture(self):
        self.tools()
        name = lambda **changes: fx.plan_bake(self.cache, self.home, self.item(**changes), self.out)["output"].name
        same = name()
        self.assertEqual(name(), same)
        self.assertEqual(name(start=2.004), same, "a start inside the same frame is the same clip")
        for changes in ({"start": 2.1}, {"frames": 5}, {"chain": [{"effect": "dim"}]}, {"chain": [{"effect": "dim", "level": "dark", "anchor_frame": 1}]},
                        {"chain": [{"effect": "dim", "level": "dark"}, {"effect": "identity"}]}):
            self.assertNotEqual(name(**changes), same, changes)
        write_effect(self.base / "effects", DIM, DIM_SHADER.replace("P_TINT", "P_TINT * 0.5"))
        self.assertNotEqual(name(), same, "an edited shader is another clip")
        write_effect(self.base / "effects", DIM)
        self.source.write_bytes(b"other source bytes")
        self.assertNotEqual(name(), same, "a changed source file is another clip")

    def test_the_processor_encoder_is_the_fallback_and_says_so(self):
        tools = self.tools(failing=("h264_nvenc",))
        receipt = fx.bake(self.cache, self.home, self.item(), self.out)
        self.assertEqual((receipt["encoder"], [command[command.index("-c:v") + 1] for command in tools.encodes()]), ("libx264", ["h264_nvenc", "libx264"]))
        self.assertRegex(receipt["warnings"][0], r"Encoded on the processor \(libx264\): h264_nvenc: ffmpeg failed")

    def test_frames_are_counted_and_stamped_at_the_nominal_rate(self):
        # A 60 fps recording stamped in whole milliseconds averages 60.0006 fps, whose nearest fraction is 60061/1001 (measured on an OBS file).
        tools = self.tools()
        for video, rate, option in (({"fps": 2029400 / 33823, "nominal_fps": 60.0}, 60, "60/1"), ({"fps": 59.94, "nominal_fps": 60000 / 1001}, 60000 / 1001, "60000/1001")):
            with patch.object(media, "info", return_value={**self.META, "streams": [{**self.META["streams"][0], **video}]}):
                receipt = fx.bake(self.cache, self.home, self.item(start=7.0), self.out)
            command = tools.encodes()[-1]
            self.assertEqual((receipt["fps"], receipt["source"]["start_frame"], command[command.index("-r") + 1]), (round(rate, 3), round(7 * rate), option))
            self.assertEqual(command[command.index("-ss") + 1], f"{(round(7 * rate) - 0.5) / rate:.6f}")

    def test_a_lone_limited_range_tag_and_no_tag_say_the_same(self):
        self.tools(colour={"color_range": "tv"}, written={})   # NVENC does not write a lone "tv" (measured); H.264 without it is limited range
        self.assertEqual(fx.bake(self.cache, self.home, self.item(), self.out)["colour"], {"color_range": "tv"})
        self.tools(colour={"color_range": "pc"}, written={})
        with self.assertRaisesRegex(ToolError, "colour tags"):
            fx.bake(self.cache, self.home, self.item(start=3.0), self.out)

    def test_a_source_that_is_not_8_bit_420_is_named_in_the_warnings(self):
        self.tools()
        meta = {**self.META, "streams": [{**self.META["streams"][0], "pix_fmt": "yuv420p10le"}]}
        with patch.object(media, "info", return_value=meta):
            self.assertRegex(fx.bake(self.cache, self.home, self.item(), self.out)["warnings"][0], "yuv420p10le; the clip is 8-bit")

    def test_a_failed_bake_leaves_nothing_in_the_folder(self):
        for options, reason in (({"log": SHADERC_LOG.encode()}, "did not compile.*line 6"), ({"frames": 3}, "3 frames instead of 4"),
                                ({"colour": {"color_space": "bt709"}, "written": {"color_space": "smpte170m"}}, "colour tags"),
                                ({"failing": ("h264_nvenc", "libx264")}, "No encoder worked: h264_nvenc: .* libx264: ")):
            tools = self.tools(**options)
            with self.assertRaisesRegex(ToolError, reason, msg=reason):
                fx.bake(self.cache, self.home, self.item(), self.out)
            self.assertEqual(list(self.out.iterdir()), [], reason)
            self.assertLessEqual(len(tools.encodes()), 2)
        self.assertEqual(self.source.read_bytes(), b"source bytes")

    def test_an_existing_file_is_never_replaced(self):
        tools = self.tools()
        output = fx.plan_bake(self.cache, self.home, self.item(), self.out)["output"]
        output.write_bytes(b"someone else's file")
        with self.assertRaisesRegex(ToolError, "exists without the receipt"):
            fx.bake(self.cache, self.home, self.item(), self.out)
        output.with_suffix(".json").write_text(json.dumps({"key": "another request"}), "utf-8")
        with self.assertRaisesRegex(ToolError, "exists without the receipt"):
            fx.bake(self.cache, self.home, self.item(), self.out)
        self.assertEqual((output.read_bytes(), tools.encodes()), (b"someone else's file", []))

    def test_a_receipt_that_cannot_be_written_takes_the_clip_back(self):
        self.tools()
        output = fx.plan_bake(self.cache, self.home, self.item(), self.out)["output"]
        output.with_suffix(".json").write_text("{}", "utf-8")   # an orphan receipt: the sidecar is never replaced either
        with self.assertRaisesRegex(ToolError, "receipt .* could not be written"):
            fx.bake(self.cache, self.home, self.item(), self.out)
        self.assertEqual([path.name for path in self.out.iterdir()], [output.with_suffix(".json").name])

    def test_what_cannot_be_baked_is_refused_before_any_work(self):
        tools = self.tools()
        with self.assertRaisesRegex(ToolError, "past the end"):
            fx.plan_bake(self.cache, self.home, self.item(start=9.95), self.out)
        with patch.object(fx.shutil, "disk_usage", return_value=SimpleNamespace(free=1000)), self.assertRaisesRegex(ToolError, "Not enough free space"):
            fx.plan_bake(self.cache, self.home, self.item(), self.out)
        self.cache.mkdir()
        cache_child = self.bridge.media_cache() / "clips"
        cache_child.mkdir()
        with self.assertRaisesRegex(ToolError, "media cache"):
            self.bridge.call("cutbridge_fx_bake", {"output_dir": str(self.bridge.media_cache()), "bakes": [self.item()]})
        with self.assertRaisesRegex(ToolError, "media cache"):
            self.bridge.call("cutbridge_fx_bake", {"output_dir": str(cache_child), "bakes": [self.item()]})
        with self.assertRaisesRegex(ToolError, "no level"):   # the second bake is wrong: the first is not started either
            self.bridge.call("cutbridge_fx_bake", {"output_dir": str(self.out), "bakes": [self.item(), self.item(chain=[{"effect": "dim", "level": "none"}])]})
        self.assertEqual((tools.commands, list(self.out.iterdir()), list(cache_child.iterdir()), self.bridge._bakes), ([], [], [], {}))

    def test_tool_arguments(self):
        valid = {"output_dir": str(self.out), "bakes": [self.item(frames=4.0, chain=[{"effect": "dim", "anchor_frame": 2.0}])]}
        checked = validate_tool("cutbridge_fx_bake", valid)
        self.assertEqual((checked["bakes"][0]["frames"], checked["bakes"][0]["chain"][0]["anchor_frame"]), (4, 2))
        for changes, reason in (({"output_dir": str(self.out / "missing")}, "directory does not exist"), ({"output_dir": "fx"}, "absolute"),
                                ({"bakes": []}, "items"), ({"bakes": [self.item()] * 33}, "items"), ({"bakes": [self.item(frames=0)]}, "at least 1"),
                                ({"bakes": [self.item(frames=3601)]}, "at most 3600"), ({"bakes": [self.item(source=str(self.source) + ".missing")]}, "does not exist"),
                                ({"bakes": [self.item(chain=[{"effect": "dim", "shader": "x"}])]}, r"bakes\[0\]\.chain\[0\] has unexpected fields"),
                                ({"bakes": [self.item(chain=[{"effect": "../dim"}])]}, "invalid format"), ({"bakes": [self.item(chain=[])]}, "items"),
                                ({"bakes": [{**self.item(), "output": "x.mp4"}]}, "unexpected fields"), ({"overwrite": True}, "unexpected fields")):
            with self.assertRaisesRegex(ToolError, reason, msg=reason):
                validate_tool("cutbridge_fx_bake", {**valid, **changes})
        with patch.dict(os.environ, {"CUTBRIDGE_OUTPUT_ROOT": str(self.base / "root")}), self.assertRaisesRegex(ToolError, "CUTBRIDGE_OUTPUT_ROOT"):
            validate_tool("cutbridge_fx_bake", valid)

    def test_a_job_bakes_every_range_in_order_and_answers_in_the_call(self):
        tools = self.tools()
        other = self.base / "clip two.mp4"
        other.write_bytes(b"second source")
        receipt, reply = self.job([self.item(), self.item(source=str(other))])
        self.assertEqual((receipt["state"], receipt["bakes"], receipt["frames"], reply["state"], reply["kind"]), ("running", 2, 8, "completed", "fx_bake"))
        self.assertEqual([Path(bake["output"]).name[:8] for bake in reply["result"]["bakes"]], ["clip one", "clip two"])
        self.assertEqual(len(tools.encodes()), 2)
        waited = self.bridge.call("cutbridge_fx_bake", {"output_dir": str(self.out), "bakes": [self.item()]}, 10)
        self.assertEqual((waited["state"], waited["result"]["bakes"][0]["cache_hit"], len(tools.encodes())), ("completed", True, 2))
        self.assertRegex(waited["job_id"], r"^[0-9a-f]{32}$")

    def test_a_failure_keeps_the_clips_already_written_and_nothing_is_retried(self):
        tools = self.tools()   # every clip "decodes" to 4 frames, so the second request of 5 fails after its encode
        receipt, reply = self.job([self.item(), self.item(frames=5), self.item(start=5.0)])
        self.assertEqual((reply["state"], reply["result"]["bakes_requested"], len(reply["result"]["bakes"])), ("failed", 3, 1))
        self.assertIn("4 frames instead of 5", reply["error"])
        kept = Path(reply["result"]["bakes"][0]["output"])
        self.assertEqual(sorted(path.name for path in self.out.iterdir()), [kept.with_suffix(".json").name, kept.name])
        self.assertEqual(len(tools.encodes()), 2, "the third range is not started and the second is not tried again")
        self.assertEqual(self.bridge.job_status(receipt["job_id"])["state"], "failed")

    def test_one_graphics_card_job_at_a_time(self):
        import threading
        entered, release = threading.Event(), threading.Event()
        self.tools(during=lambda: (entered.set(), release.wait(30)))
        receipt = self.bridge.call("cutbridge_fx_bake", {"output_dir": str(self.out), "bakes": [self.item()]})
        self.addCleanup(release.set)
        self.assertTrue(entered.wait(30))
        self.assertEqual(self.bridge.job_status(receipt["job_id"])["progress"], {"stage": "bake", "fraction": 0.0})
        with self.assertRaisesRegex(ToolError, "bake is already running"):
            self.bridge.call("cutbridge_fx_bake", {"output_dir": str(self.out), "bakes": [self.item(start=3.0)]})
        with self.assertRaisesRegex(ToolError, "bake is already running"):
            self.bridge._graphics_card_free()   # what cutbridge_interpolate checks before it starts
        release.set()
        for owner in list(self.bridge._bakes.values()):
            owner.join(30)
        self.assertEqual(self.bridge.job_status(receipt["job_id"])["state"], "completed")
        self.bridge._graphics_card_free()

    def test_a_job_already_reported_failed_publishes_nothing_more(self):
        from cutbridge.assets import finish_download

        def poller_gives_up():
            # While the owner still encodes, a poll in another process finds the job past its deadline and stores a failure.
            for stored in (self.home / "responses").glob("*.json"):
                finish_download(stored, {"id": stored.stem, "state": "failed", "kind": "fx_bake", "error": "lost"})
        self.tools(during=poller_gives_up)
        _, reply = self.job([self.item()])
        self.assertEqual((reply["state"], reply["error"]), ("failed", "lost"))
        self.assertEqual(list(self.out.iterdir()), [])


@unittest.skipUnless(HAVE_PLACEBO, SKIP_REASON + ", with a libplacebo filter that can run (a Vulkan device)")
class RenderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        base = cls.base = Path(cls.temp.name)
        cls.grey = base / "grey.mp4"       # flat mid grey: a tile's luma is the gain applied to it
        ffmpeg("-f", "lavfi", "-i", "color=c=0x808080:s=160x90:r=30:d=2", "-c:v", "mpeg4", "-q:v", "2", "-g", "30", str(cls.grey))
        cls.steps = base / "steps.mp4"     # luma steps by 25 every second, so a tile's luma proves which frame it shows
        ffmpeg("-f", "lavfi", "-i", "nullsrc=s=160x90:r=30:d=5,geq=lum='25*floor(T)':cb=128:cr=128,format=yuv420p", "-c:v", "mpeg4", "-q:v", "2", "-g", "30", str(cls.steps))
        cls.pattern = base / "pattern.mp4"
        ffmpeg("-f", "lavfi", "-i", "testsrc2=s=160x90:r=30:d=2", "-c:v", "mpeg4", "-q:v", "2", "-g", "30", str(cls.pattern))
        cls.white = base / "white.mp4"     # flat white: any black let in at an edge lowers the mean
        ffmpeg("-f", "lavfi", "-i", "color=c=white:s=160x90:r=30:d=2", "-c:v", "mpeg4", "-q:v", "2", "-g", "30", str(cls.white))
        cls.halves = base / "halves.mp4"   # left half black, right half white: the mean says how far the picture moved sideways
        ffmpeg("-f", "lavfi", "-i", "color=c=black:s=160x90:r=30:d=2,drawbox=x=80:y=0:w=80:h=90:color=white:t=fill", "-c:v", "mpeg4", "-q:v", "2", "-g", "30", str(cls.halves))
        cls.steps15 = base / "steps15.mp4"   # the same luma steps at 15 fps: a range shown beside must match by time, not by rank
        ffmpeg("-f", "lavfi", "-i", "nullsrc=s=160x90:r=15:d=5,geq=lum='25*floor(T)':cb=128:cr=128,format=yuv420p", "-c:v", "mpeg4", "-q:v", "2", "-g", "15", str(cls.steps15))
        # 60 fps on a 1/90000 time base, like OBS recordings and most cameras; every frame has its own luma.
        cls.frames90k = base / "frames90k.mp4"
        ffmpeg("-f", "lavfi", "-i", "nullsrc=s=160x90:r=60:d=1,geq=lum='20+mod(8*N,200)':cb=128:cr=128,format=yuv420p", "-c:v", "mpeg4", "-q:v", "2",
               "-g", "60", "-video_track_timescale", "90000", str(cls.frames90k))
        cls.sound = base / "sound.mp4"       # grey picture with a tone
        ffmpeg("-f", "lavfi", "-i", "color=c=0x808080:s=160x90:r=30:d=1", "-f", "lavfi", "-i", "sine=frequency=440:duration=1", "-c:v", "mpeg4", "-q:v", "2",
               "-c:a", "aac", "-shortest", str(cls.sound))
        # Both streams start at 0.5 s in Matroska, and every frame has its own luma (10 + 2.5 n): which frame a tile shows is read off it.
        cls.late = base / "late.mkv"
        ffmpeg("-itsoffset", "0.5", "-f", "lavfi", "-i", "nullsrc=s=160x90:r=30:d=3,geq=lum='10+2.5*N':cb=128:cr=128,format=yuv420p",
               "-itsoffset", "0.5", "-f", "lavfi", "-i", "sine=f=440:r=48000:d=3", "-c:v", "mpeg4", "-q:v", "2", "-g", "30", "-c:a", "aac",
               "-f", "matroska", str(cls.late))
        cls.home = base / "bridge"
        cls.bridge = Bridge(cls.home)
        write_effect(base / "effects", DIM)
        write_effect(base / "effects", {**DIM, "name": "broken"}, DIM_SHADER.replace("return vec4(c, 1.0);", "return vec4(nope, 1.0);"))
        # A twentieth of the picture turned black on the left from the anchor frame: what the edge check must catch.
        write_effect(base / "effects", {**DIM, "name": "edge"}, "//!HOOK MAIN\n//!BIND HOOKED\nvec4 hook() {\n"
                     "    if (HOOKED_pos.x < 0.05 && CB_REL >= 0.0) return vec4(0.0, 0.0, 0.0, 1.0);\n    return HOOKED_tex(HOOKED_pos) * P_GAIN(CB_REL);\n}\n")
        # A box blur: what the region measurement must catch.
        write_effect(base / "effects", {**DIM, "name": "soften"}, "//!HOOK MAIN\n//!BIND HOOKED\nvec4 hook() {\n    vec4 sum = vec4(0.0);\n"
                     "    for (int x = -1; x <= 1; x++)\n        for (int y = -1; y <= 1; y++)\n            sum += HOOKED_tex(HOOKED_pos + vec2(x, y) * 3.0 * HOOKED_pt);\n"
                     "    return sum / 9.0 * P_GAIN(CB_REL);\n}\n")

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def preview(self, source, **arguments):
        return self.bridge.call("cutbridge_fx_preview", {"source": str(source), "start": 0, "tile_width": 160, **arguments})

    def clip(self, source, bridge=None, **arguments):
        return (bridge or self.bridge).call("cutbridge_fx_preview", {"source": str(source), "start": 0, "output": "clip", **arguments})

    @staticmethod
    def streams(path):
        return json.loads(subprocess.run([shutil.which("ffprobe"), "-v", "error", "-count_frames", "-show_entries",
                                          "stream=codec_type,codec_name,width,height,r_frame_rate,nb_read_frames,duration,time_base", "-of", "json", str(path)],
                                         capture_output=True, text=True, check=True).stdout)["streams"]

    @staticmethod
    def frame_luma(path, index, crop=None):
        """Mean luma of frame `index` of a video or image, or of a crop of it."""
        done = subprocess.run([FFMPEG, "-v", "error", "-i", str(path), "-vf", f"select=eq(n\\,{index})" + (f",{crop}" if crop else ""), "-frames:v", "1",
                               "-pix_fmt", "gray", "-f", "rawvideo", "-"], capture_output=True, check=True)
        return sum(done.stdout) / len(done.stdout)

    @staticmethod
    def decoded(path):
        return subprocess.run([FFMPEG, "-v", "error", "-i", str(path), "-map", "0:v:0", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True, check=True).stdout

    def source_luma(self, source, time):
        return cell_luma(self.bridge.call("cutbridge_extract_frame", {"path": str(source), "time": time, "width": 160})["path"], 0, 1)

    def test_a_clip_holds_every_frame_from_start_at_the_sources_rate(self):
        clip = self.clip(self.steps, start=89 / 30, chain=[{"effect": "identity"}], frames=12)
        self.assertEqual((clip["kind"], clip["frames"], clip["fps"], clip["duration"], clip["width"], clip["height"], clip["audio"], clip["start_frame"]),
                         ("video", 12, 30.0, 0.4, 160, 90, False, 89))
        self.assertIn(clip["encoder"], ("h264_nvenc", "libx264"))
        self.assertEqual(Path(clip["path"]).suffix, ".mp4")
        (video,) = self.streams(clip["path"])   # one stream: no sound unless asked
        self.assertEqual((video["codec_name"], video["r_frame_rate"], video["nb_read_frames"]), ("h264", "30/1", "12"))
        # Frame 89 is the last of second 2 and frame 90 the first of second 3: the clip's first two frames, one luma step apart.
        before, after = self.source_luma(self.steps, 89 / 30), self.source_luma(self.steps, 90 / 30)
        self.assertGreater(after - before, 15)
        self.assertAlmostEqual(self.frame_luma(clip["path"], 0), before, delta=4)
        self.assertAlmostEqual(self.frame_luma(clip["path"], 1), after, delta=4)
        self.assertAlmostEqual(self.frame_luma(clip["path"], 11), after, delta=4)
        self.assertTrue(clip["checks"]["edges"]["ok"] and clip["checks"]["outside_window"]["ok"], clip["checks"])

    def test_a_clip_can_carry_the_sources_sound(self):
        clip = self.clip(self.sound, start=0.2, chain=[{"effect": "identity"}], frames=15, audio=True)
        self.assertTrue(clip["audio"])
        kinds = {stream["codec_type"]: stream for stream in self.streams(clip["path"])}
        self.assertEqual((sorted(kinds), kinds["audio"]["codec_name"], kinds["video"]["nb_read_frames"]), (["audio", "video"], "aac", "15"))
        self.assertAlmostEqual(float(kinds["audio"]["duration"]), 0.5, delta=1 / 30)   # the sound lasts as long as the picture, within a frame
        # The picture 0.3 s after the sound: the clip's sound starts with its first frame (first loud kick at 0.45 s, see test_evidence).
        late = self.clip(shifted(self.base / "picture-late.mov", 0.3, 0), chain=[{"effect": "identity"}], frames=30, audio=True)
        self.assertAlmostEqual(first_loud(late["path"]), 0.45, delta=0.02)
        # A sound that starts 0.8 s after the picture keeps its place: 0.8 s into a clip from 0, 0.3 s into one from 0.5 s.
        delayed = delayed_sound(self.base / "delayed-sound.mov")
        for start, expected in ((0, 0.8), (0.5, 0.3)):
            with self.subTest(start=start):
                moved = self.clip(delayed, start=start, chain=[{"effect": "identity"}], frames=60, audio=True)
                self.assertAlmostEqual(first_loud(moved["path"], 0.05), expected, delta=0.02)
        silent = self.clip(self.grey, chain=[{"effect": "identity"}], frames=5, audio=True)
        self.assertEqual((silent["audio"], [stream["codec_type"] for stream in self.streams(silent["path"])]), (False, ["video"]))
        self.assertIn("no audio stream", " ".join(silent["warnings"]))

    def test_beside_shows_the_untouched_source_or_another_file_at_the_same_time(self):
        # Frames 48, 56 and 64 of a 30 fps file (1.6, 1.87 and 2.13 s); beside, the same times of the 30 fps file itself and of a 15 fps copy.
        expected = [self.source_luma(self.steps, frame / 30) for frame in (48, 56, 64)]
        self.assertGreater(expected[2] - expected[1], 15)
        for other in (self.steps, self.steps15):
            strip = self.preview(self.steps, start=1.6, chain=[{"effect": "dim", "params": {"gain": 0.5}}], frames=3, step=8, beside={"path": str(other), "start": 1.6})
            self.assertEqual((strip["width"], strip["height"], strip["beside"]["start"], strip["beside"]["fps"]), (960, 90, 1.6, 30.0 if other == self.steps else 15.0))
            for index, luma in enumerate(expected):
                left, right = (self.frame_luma(strip["path"], 0, f"crop=160:90:{index * 320 + offset}:0") for offset in (0, 160))
                self.assertAlmostEqual(right, luma, delta=4, msg=f"{other.name} tile {index}")   # beside: the picture at that time
                self.assertAlmostEqual(left, luma / 2, delta=6, msg=f"{other.name} tile {index}")   # the result: dimmed
        clip = self.clip(self.steps, start=1.6, chain=[{"effect": "identity"}], frames=21, beside={"path": str(self.steps15), "start": 1.6})
        self.assertEqual((clip["width"], clip["height"], clip["frames"]), (320, 90, 21))
        self.assertAlmostEqual(self.frame_luma(clip["path"], 20, "crop=160:90:160:0"), expected[2], delta=4)
        with self.assertRaisesRegex(ToolError, "run past the end"):
            self.preview(self.steps, start=0, chain=[{"effect": "identity"}], frames=3, beside={"path": str(self.grey), "start": 1.95})

    def test_beside_stays_in_step_on_a_90000_time_base(self):
        # N*1/(60*TB) truncates on a 1/90000 time base (1499 ticks instead of 1500): the two sides of hstack then drifted
        # apart and the clip doubled frames (measured on an OBS recording). Every frame of both sides must be frame 30 + k.
        self.assertEqual(self.streams(self.frames90k)[0]["time_base"], "1/90000")
        clip = self.clip(self.frames90k, start=0.5, chain=[{"effect": "identity"}], frames=12, beside={"path": str(self.frames90k), "start": 0.5})
        strip = self.preview(self.frames90k, start=0.5, chain=[{"effect": "identity"}], frames=4, columns=4, beside={"path": str(self.frames90k), "start": 0.5})
        for k in range(12):
            expected = self.frame_luma(self.frames90k, 30 + k)   # neighbouring frames differ by about 9
            for side, x in (("result", 0), ("beside", 160)):
                self.assertAlmostEqual(self.frame_luma(clip["path"], k, f"crop=160:90:{x}:0"), expected, delta=3, msg=f"clip frame {k}, {side}")
                if k < 4:
                    self.assertAlmostEqual(self.frame_luma(strip["path"], 0, f"crop=160:90:{k * 320 + x}:0"), expected, delta=3, msg=f"strip tile {k}, {side}")

    def test_the_edge_check_catches_black_entering(self):
        strip = self.preview(self.white, chain=[{"effect": "edge", "anchor_frame": 1}], frames=3)
        edges = strip["checks"]["edges"]
        self.assertEqual((edges["ok"], {row["side"] for row in edges["found"]}, [row["frame"] for row in edges["found"]]), (False, {"left"}, [1, 2]))
        self.assertIn("Black enters at the edges", " ".join(strip["warnings"]))
        self.assertTrue(self.preview(self.white, chain=[{"effect": "identity"}], frames=3)["checks"]["edges"]["ok"])

    def test_the_window_check_reports_frames_changed_outside_it(self):
        # dim declares 0 to 4 frames after its anchor; this curve halves frame 6 only.
        strip = self.preview(self.grey, chain=[{"effect": "dim", "params": {"gain": [[5, 1], [6, 0.5, "hold"], [7, 1, "hold"]]}}], frames=10)
        check = strip["checks"]["outside_window"]
        self.assertEqual((check["ok"], check["windows"], [row["frame"] for row in check["changed"]]), (False, [[0, 4]], [6]))
        self.assertIn("outside the effects' declared windows", " ".join(strip["warnings"]))
        plain = self.preview(self.grey, chain=[{"effect": "identity"}], frames=10)["checks"]["outside_window"]
        self.assertEqual((plain["ok"], plain["no_window"]), (True, ["identity"]))
        inside = self.preview(self.grey, chain=[{"effect": "dim", "params": {"gain": [[0, 1], [2, 0.5], [4, 1]]}}], frames=10)["checks"]["outside_window"]
        self.assertTrue(inside["ok"], inside)

    def test_regions_and_flicker_are_measured(self):
        region = {"x": 0.25, "y": 0.25, "width": 0.5, "height": 0.5}
        soft, sharp = (self.preview(self.pattern, chain=[{"effect": name}], frames=2, roi=[region])["observations"]["roi"] for name in ("soften", "identity"))
        self.assertLess(soft[0]["ssim_min"], 0.9, soft)
        self.assertGreater(sharp[0]["ssim_min"], 0.98, sharp)
        self.assertEqual({key: sharp[0][key] for key in region}, region)
        alternate = [[0, 1], [1, 0.5, "hold"], [2, 1, "hold"], [3, 0.5, "hold"], [4, 1, "hold"], [5, 0.5, "hold"]]
        flicker = self.preview(self.grey, chain=[{"effect": "dim", "params": {"gain": alternate}}], frames=6)["observations"]["flicker"]
        self.assertEqual((flicker["reversals"], flicker["source_reversals"]), (4, 0))
        self.assertGreater(flicker["largest_change"], 40)
        steady = self.preview(self.grey, chain=[{"effect": "identity"}], frames=6)["observations"]["flicker"]
        self.assertEqual((steady["reversals"], steady["source_reversals"]), (0, 0))

    def test_the_same_request_renders_the_same_pictures_twice(self):
        chain = [{"effect": "chroma_zoom", "anchor_frame": 2}, {"effect": "impact_bloom", "anchor_frame": 2}]
        for options in ({"frames": 4}, {"frames": 8, "output": "clip"}):
            results = []
            for run in range(2):   # two empty caches: both render
                bridge = Bridge(self.base / f"twice-{options['frames']}-{run}" / "bridge")
                results.append(bridge.call("cutbridge_fx_preview", {"source": str(self.pattern), "start": 0.5, "chain": chain, **options}))
            first, second = results
            self.assertFalse(first["cached"] or second["cached"])
            self.assertNotEqual(first["path"], second["path"])
            self.assertEqual(self.decoded(first["path"]), self.decoded(second["path"]), options)
            for key in ("kind", "width", "height", "frames", "fps", "exposure", "checks", "observations"):
                self.assertEqual(first[key], second[key], (options, key))

    def test_a_clip_is_cached_and_a_failed_one_leaves_nothing(self):
        first, again = (self.clip(self.pattern, chain=[{"effect": "identity"}], frames=6) for _ in range(2))
        self.assertEqual((first["cached"], again["cached"], again["path"]), (False, True, first["path"]))
        cache = self.bridge.media_cache()
        self.assertTrue(Path(first["path"]).is_file() and Path(first["path"]).parent == cache)
        before = set(cache.iterdir())
        with self.assertRaisesRegex(ToolError, "did not compile.*line 7: 'nope'"):
            self.clip(self.grey, chain=[{"effect": "broken"}], frames=3)
        self.assertEqual({path for path in cache.iterdir() if path.suffix != ".json"} - before, set())
        self.assertFalse(any(path.name.startswith(".") for path in cache.iterdir()), "no staging file left")

    def test_a_curve_animates_with_the_frame_counter(self):
        strip = self.preview(self.grey, chain=[{"effect": "dim", "params": {"gain": [[0, 1], [4, 0]]}}], frames=5)
        self.assertEqual((strip["kind"], strip["width"], strip["height"], strip["columns"], strip["rows"]), ("image", 800, 90, 5, 1))
        self.assertEqual(strip["chain"], [{"effect": "dim", "version": 2, "anchor_frame": 0,
                                           "params": {"gain": [[0, 1, "linear"], [4, 0, "linear"]], "tint": "#ffffff", "taps": 2, "invert": False}}])
        for index, expected in enumerate((128, 96, 64, 32, 0)):
            self.assertAlmostEqual(cell_luma(strip["path"], index, 5), expected, delta=6, msg=f"tile {index}")

    def test_the_anchor_frame_shifts_the_curve_and_step_skips_frames(self):
        strip = self.preview(self.grey, chain=[{"effect": "dim", "anchor_frame": 4, "params": {"gain": [[0, 1], [4, 0]]}}], frames=5, step=2)
        for index, expected in enumerate((128, 128, 128, 64, 0)):   # frames 0, 2, 4, 6, 8
            self.assertAlmostEqual(cell_luma(strip["path"], index, 5), expected, delta=6, msg=f"tile {index}")

    def test_levels_booleans_and_colours_reach_the_shader(self):
        dark = self.preview(self.grey, chain=[{"effect": "dim", "level": "dark"}], frames=1)
        self.assertAlmostEqual(cell_luma(dark["path"], 0, 1), 32, delta=6)
        inverted = self.preview(self.grey, chain=[{"effect": "dim", "level": "dark", "params": {"invert": True}}], frames=1)
        self.assertAlmostEqual(cell_luma(inverted["path"], 0, 1), 223, delta=6)
        green = self.preview(self.grey, chain=[{"effect": "dim", "params": {"tint": "#00ff00"}}], frames=1)
        self.assertTrue(60 < cell_luma(green["path"], 0, 1) < 105)   # only green is left: 0.59 to 0.72 of the grey, by colour matrix

    def test_a_chain_applies_every_effect_and_keeps_each_ones_timing(self):
        strip = self.preview(self.grey, chain=[{"effect": "dim", "params": {"gain": 0.5}}, {"effect": "identity"}, {"effect": "dim", "params": {"gain": 0.5}}], frames=1)
        self.assertAlmostEqual(cell_luma(strip["path"], 0, 1), 32, delta=6)
        # libplacebo counts passes, not pictures: a curve must read the same frame whether its pass runs first, in the middle or last.
        fade = {"effect": "dim", "params": {"gain": [[0, 1], [4, 0]]}}
        for chain in ([fade, {"effect": "identity"}], [{"effect": "identity"}, {"effect": "identity"}, fade], [{"effect": "identity"}, fade, {"effect": "identity"}]):
            strip = self.preview(self.grey, chain=chain, frames=5)
            for index, expected in enumerate((128, 96, 64, 32, 0)):
                self.assertAlmostEqual(cell_luma(strip["path"], index, 5), expected, delta=6, msg=f"tile {index} of {[item['effect'] for item in chain]}")

    def test_the_first_tile_is_the_frame_at_start(self):
        strip = self.preview(self.steps, start=89 / 30, chain=[{"effect": "identity"}], frames=2)
        self.assertEqual((strip["start_frame"], strip["start"], strip["fps"]), (89, round(89 / 30, 6), 30.0))
        # Frame 89 is the last of second 2 and frame 90 the first of second 3: one luma step apart, as cutbridge_extract_frame sees them.
        before, after = (cell_luma(self.bridge.call("cutbridge_extract_frame", {"path": str(self.steps), "time": at, "width": 160})["path"], 0, 1)
                         for at in (89 / 30, 90 / 30))
        self.assertGreater(after - before, 15)
        self.assertAlmostEqual(cell_luma(strip["path"], 0, 2), before, delta=4)
        self.assertAlmostEqual(cell_luma(strip["path"], 1, 2), after, delta=4)
        snapped = self.preview(self.steps, start=2.99, chain=[{"effect": "identity"}], frames=1)
        self.assertEqual(snapped["start_frame"], 90)
        self.assertAlmostEqual(cell_luma(snapped["path"], 0, 1), after, delta=4)

    def test_identity_leaves_the_picture_unchanged(self):
        strip = self.preview(self.pattern, start=0.5, chain=[{"effect": "identity"}], frames=3)
        reference = self.base / "reference.jpg"
        ffmpeg("-ss", f"{14.5 / 30:.6f}", "-i", str(self.pattern), "-vf", "trim=end_frame=3,scale=160:-2,tile=3x1", "-frames:v", "1", "-q:v", "4", str(reference))
        done = subprocess.run([FFMPEG, "-hide_banner", "-i", strip["path"], "-i", str(reference), "-lavfi", "psnr", "-f", "null", "-"], capture_output=True, text=True)
        # Luma comes back nearly exact. Colour is resampled on the way to RGB and back, which costs most on this pattern's one-pixel
        # colour edges at 160x90 (measured 2026-11-09: y 59 dB, u 33, v 30 before the JPEG; 41 and 37 at 1080p).
        y, average = (float(done.stderr.split(key)[1].split()[0]) for key in ("PSNR y:", "average:"))
        self.assertGreater(y, 38, done.stderr[-300:])
        self.assertGreater(average, 30, done.stderr[-300:])

    def test_a_shader_that_does_not_compile_fails_with_its_line_and_leaves_nothing(self):
        before = set(self.bridge.media_cache().glob("*")) if self.bridge.media_cache().is_dir() else set()
        with self.assertRaisesRegex(ToolError, "did not compile.*line 7: 'nope'"):
            self.preview(self.grey, chain=[{"effect": "broken"}], frames=1)
        self.assertEqual({path for path in self.bridge.media_cache().glob("*") if path.suffix != ".json"} - before, set())

    def test_every_level_of_every_built_in_effect_compiles_and_renders(self):
        for name in BUILT_IN:
            for level in [None, *fx.load(name)["levels"]]:
                item = {"effect": name, "anchor_frame": 1, **({"level": level} if level else {})}
                strip = self.preview(self.pattern, chain=[item], frames=2)
                self.assertEqual((strip["width"], strip["height"]), (320, 90), (name, level))

    def test_exposure_bump_adds_stops_only_on_the_hit_and_optional_tail(self):
        for level, stops in (("light", (0.5, 0)), ("medium", (1, 0)), ("strong", (2, 0.75))):
            strip = self.preview(self.grey, chain=[{"effect": "exposure_bump", "level": level, "anchor_frame": 1}], frames=4)
            self.assertTrue(strip["checks"]["edges"]["ok"] and strip["checks"]["outside_window"]["ok"], strip["checks"])
            for k, gain in enumerate((0, *stops, 0)):
                self.assertAlmostEqual(cell_luma(strip["path"], k, 4), 128 * 2 ** (gain / 2.2), delta=5, msg=(level, k))

    def test_vignette_keeps_the_centre_and_falls_off_to_the_corners_only_in_its_window(self):
        for level, amount in (("light", 0.15), ("medium", 0.3), ("strong", 0.5)):
            for anchor in (1, -3599):  # cross the start and end of the window in two short strips
                strip = self.preview(self.grey, chain=[{"effect": "vignette_soft", "level": level, "anchor_frame": anchor}], frames=2)
                self.assertTrue(strip["checks"]["edges"]["ok"] and strip["checks"]["outside_window"]["ok"], strip["checks"])
                x = 160 if anchor == 1 else 0
                centre = self.frame_luma(strip["path"], 0, f"crop=8:8:{x + 76}:40")
                side = self.frame_luma(strip["path"], 0, f"crop=8:8:{x}:40")
                corner = self.frame_luma(strip["path"], 0, f"crop=8:8:{x}:0")
                self.assertAlmostEqual(centre, 128, delta=4)
                self.assertTrue(centre > side > corner, (level, centre, side, corner))
                self.assertAlmostEqual(corner, 128 * (1 - amount), delta=5)

    def test_an_effect_that_is_over_or_not_started_leaves_the_frame_alone(self):
        plain = self.preview(self.pattern, start=0.5, chain=[{"effect": "identity"}], frames=4)
        for name, params in (("chroma_zoom", {"decay_frames": 1, "amount": 0.2}), ("impact_bloom", {"decay_frames": 1, "intensity": 4, "flash": 1}),
                             ("transform_blur", {"zoom": [[-1, 1], [0, 1.5, "hold"], [1, 1, "hold"]], "shutter": 0})):   # a blur would reach across the jump
            strip = self.preview(self.pattern, start=0.5, chain=[{"effect": name, "anchor_frame": 2, "params": params}], frames=4)
            scores = [cell_psnr(strip["path"], plain["path"], index, 4) for index in range(4)]
            self.assertLess(scores[2], 30, (name, scores))                                   # the anchor frame is changed
            self.assertTrue(all(scores[index] > 40 for index in (0, 1, 3)), (name, scores))  # the others are the source's

    def test_no_black_enters_at_the_edges(self):
        for chain in ([{"effect": "chroma_zoom", "level": "strong"}],
                      [{"effect": "transform_blur", "params": {"zoom": 0.5, "rotate": 30, "shift_x": 0.7, "shift_y": -1.4, "shake": 0.2}}],
                      [{"effect": "transform_blur", "level": "whip_in"}], [{"effect": "transform_blur", "level": "whip_out", "anchor_frame": 1}]):
            strip = self.preview(self.white, chain=chain, frames=2)
            for index in range(2):
                self.assertGreater(cell_luma(strip["path"], index, 2), 245, chain)
            self.assertTrue(strip["checks"]["edges"]["ok"], (chain, strip["checks"]["edges"]))

    def test_transform_blur_moves_the_picture_by_the_share_asked(self):
        still = {"shutter": 0, "taps": 1}
        for params, expected in (({}, 128), ({"shift_x": 0.25}, 64), ({"shift_x": -0.25}, 191), ({"zoom": 2}, 128), ({"rotate": 180}, 128), ({"shift_y": 0.5}, 128)):
            strip = self.preview(self.halves, chain=[{"effect": "transform_blur", "params": {**still, **params}}], frames=1)
            self.assertAlmostEqual(cell_luma(strip["path"], 0, 1), expected, delta=8, msg=params)
        # A move blurred over the whole frame interval smears the edge between the halves: mid greys appear where there were none.
        moving = self.preview(self.halves, chain=[{"effect": "transform_blur", "params": {"shift_x": [[0, 0], [2, 0.5]], "shutter": 1, "taps": 32}, "anchor_frame": 0}],
                              frames=2, tile_width=160)
        done = subprocess.run([FFMPEG, "-v", "error", "-i", moving["path"], "-vf", "crop=iw/2:ih:iw/2:0", "-frames:v", "1", "-pix_fmt", "gray", "-f", "rawvideo", "-"],
                              capture_output=True, check=True)
        self.assertGreater(sum(1 for value in done.stdout if 60 < value < 195) / len(done.stdout), 0.1)

    def test_impact_bloom_lights_the_anchor_frame_only(self):
        strip = self.preview(self.grey, chain=[{"effect": "impact_bloom", "anchor_frame": 1, "params": {"decay_frames": 1}}], frames=3)
        before, at, after = (cell_luma(strip["path"], index, 3) for index in range(3))
        self.assertAlmostEqual(before, 128, delta=6)
        self.assertAlmostEqual(after, 128, delta=6)
        self.assertGreater(at, before + 20)
        tinted = self.preview(self.grey, chain=[{"effect": "impact_bloom", "params": {"accent": "#ff0000", "flash": 2, "flash_radius": 4, "intensity": 0}}], frames=1)
        done = subprocess.run([FFMPEG, "-v", "error", "-i", tinted["path"], "-frames:v", "1", "-pix_fmt", "rgb24", "-f", "rawvideo", "-"], capture_output=True, check=True)
        red, green = sum(done.stdout[0::3]) / (len(done.stdout) / 3), sum(done.stdout[1::3]) / (len(done.stdout) / 3)
        self.assertGreater(red - green, 60)   # the accent colours the light: red rises, green stays the grey's

    def bake(self, source, **item):
        out = self.base / self.id().rsplit(".", 1)[-1]
        out.mkdir(exist_ok=True)
        request = {"output_dir": str(out), "bakes": [{"source": str(source), "start": 0, "frames": 6, "chain": [{"effect": "identity"}], **item}]}
        return out, self.bridge.call("cutbridge_fx_bake", request, 50)

    def test_a_baked_clip_has_the_requested_frames_and_the_sources_picture(self):
        digest = hashlib.sha256(self.pattern.read_bytes()).hexdigest()
        out, reply = self.bake(self.pattern, start=0.5, frames=12)
        self.assertEqual(reply["state"], "completed", reply)
        clip = reply["result"]["bakes"][0]
        self.assertEqual((clip["frames"], clip["fps"], clip["duration"], clip["width"], clip["height"], clip["cache_hit"], clip["source"]["start_frame"]),
                         (12, 30.0, 0.4, 160, 90, False, 15))
        self.assertIn(clip["encoder"], ("h264_nvenc", "libx264"))
        described = subprocess.run([shutil.which("ffprobe"), "-v", "error", "-count_frames", "-show_entries", "stream=codec_type,codec_name,pix_fmt,r_frame_rate,nb_read_frames",
                                    "-of", "csv=p=0", clip["output"]], capture_output=True, text=True, check=True).stdout.split()
        self.assertEqual(described, ["h264,video,yuv420p,30/1,12"])   # one stream: no sound
        done = subprocess.run([FFMPEG, "-hide_banner", "-i", clip["output"], "-ss", f"{14.5 / 30:.6f}", "-i", str(self.pattern), "-lavfi",
                               "[1:v]trim=end_frame=12,setpts=PTS-STARTPTS[source];[0:v][source]psnr", "-f", "null", "-"], capture_output=True, text=True)
        y, average = (float(done.stderr.split(key)[1].split()[0]) for key in ("PSNR y:", "average:"))
        self.assertGreater(y, 35, done.stderr[-300:])       # measured 44 dB; a clip one frame off scores 25 on this moving pattern
        self.assertGreater(average, 28, done.stderr[-300:])
        self.assertEqual(sorted(path.name for path in out.iterdir()), sorted([Path(clip["output"]).name, Path(clip["output"]).with_suffix(".json").name]))
        self.assertEqual(hashlib.sha256(self.pattern.read_bytes()).hexdigest(), digest)   # the source is never written
        _, again = self.bake(self.pattern, start=0.5, frames=12)
        self.assertEqual((again["result"]["bakes"][0]["cache_hit"], again["result"]["bakes"][0]["output"]), (True, clip["output"]))

    def test_an_identity_bake_of_a_pq_tagged_source_measures_and_warns_on_reuse(self):
        # The one finishing path (H.264, 8-bit 4:2:0), identity against a synthetic 8-bit source: measured 2026-11-12 with NVENC,
        # PSNR y 54.0, u 34.5, v 32.0 dB and SSIM 0.989 (the chroma is resampled through RGB); thresholds 3 dB and 0.01 below.
        # The tags are PQ but the pixels are 8-bit SDR test pictures: this measures the path, not HDR fidelity.
        pq = self.base / "pq.mp4"
        ffmpeg("-f", "lavfi", "-i", "testsrc2=s=320x180:r=30:d=2,setparams=color_primaries=bt2020:color_trc=smpte2084:colorspace=bt2020nc",
               "-c:v", "libx264", "-crf", "10", "-pix_fmt", "yuv420p", str(pq))
        tags = subprocess.run([shutil.which("ffprobe"), "-v", "error", "-select_streams", "v:0", "-show_entries",
                               "stream=color_transfer,color_primaries", "-of", "json", str(pq)], capture_output=True, check=True).stdout
        self.assertEqual(json.loads(tags)["streams"][0], {"color_transfer": "smpte2084", "color_primaries": "bt2020"})   # the source really is tagged
        _, reply = self.bake(pq, start=0.5, frames=30)
        self.assertEqual(reply["state"], "completed", reply)
        clip = reply["result"]["bakes"][0]
        hdr = [warning for warning in clip["warnings"] if "smpte2084" in warning]
        self.assertEqual(len(hdr), 1, clip["warnings"])
        done = subprocess.run([FFMPEG, "-hide_banner", "-i", clip["output"], "-ss", f"{14.5 / 30:.6f}", "-i", str(pq), "-lavfi",
                               "[1:v]trim=end_frame=30,setpts=PTS-STARTPTS,split[a][b];[0:v]split[c][d];[c][a]psnr;[d][b]ssim", "-f", "null", "-"],
                              capture_output=True, text=True).stderr
        psnr = {key: float(value) for key, value in re.findall(r"\b([yuv]):([\d.]+)", done.split("PSNR ", 1)[-1].splitlines()[0])}
        self.assertTrue(psnr and psnr["y"] > 51 and psnr["u"] > 31.5 and psnr["v"] > 29, (psnr, done[-300:]))
        self.assertGreater(float(done.split("All:")[1].split()[0]), 0.978, done[-300:])
        # A receipt from before the HDR warning existed: the reused clip's reply carries it, and nothing is rewritten.
        receipt = Path(clip["output"]).with_suffix(".json")
        old = json.loads(receipt.read_text("utf-8"))
        old["warnings"] = [warning for warning in old["warnings"] if warning not in hdr]
        receipt.write_text(json.dumps(old), "utf-8")
        before = (receipt.read_bytes(), Path(clip["output"]).read_bytes())
        _, again = self.bake(pq, start=0.5, frames=30)
        reused = again["result"]["bakes"][0]
        self.assertEqual((reused["cache_hit"], reused["warnings"]), (True, old["warnings"] + hdr))
        self.assertEqual((receipt.read_bytes(), Path(clip["output"]).read_bytes()), before)

    def test_a_file_that_does_not_start_at_0_shows_the_frame_asked(self):
        # Neighbouring frames of late.mkv differ by about 3 levels; the old seek (absolute start_time added) showed frame 75.
        expected = [self.frame_luma(self.late, 60 + index) for index in range(3)]
        self.assertGreater(self.frame_luma(self.late, 75) - expected[0], 30)
        strip = self.preview(self.late, start=2.0, chain=[{"effect": "identity"}], frames=1)
        self.assertEqual(strip["start_frame"], 60)
        self.assertAlmostEqual(cell_luma(strip["path"], 0, 1), expected[0], delta=1.5)
        beside = self.preview(self.grey, start=0, chain=[{"effect": "identity"}], frames=1, beside={"path": str(self.late), "start": 2.0})
        self.assertEqual(beside["beside"]["start_frame"], 60)
        self.assertAlmostEqual(self.frame_luma(beside["path"], 0, "crop=160:90:160:0"), expected[0], delta=1.5)
        _, reply = self.bake(self.late, start=2.0, frames=3)
        self.assertEqual(reply["state"], "completed", reply)
        clip = reply["result"]["bakes"][0]
        self.assertEqual(clip["source"]["start_frame"], 60)
        for index in range(3):
            self.assertAlmostEqual(self.frame_luma(clip["output"], index), expected[index], delta=1.5, msg=f"frame {index}")

    def test_a_strip_keeps_the_display_shape(self):
        # 160x90 stored with pixels twice as wide as high: shown 32:9, so a 160-wide tile is 45 high, 46 once even (44 beside).
        anamorphic = white_source(self.base / "anamorphic.mp4", "160x90", "2/1")
        strip = self.preview(anamorphic, chain=[{"effect": "identity"}], frames=2)
        self.assertEqual((strip["width"], strip["height"]), (320, 46))
        beside = self.preview(anamorphic, chain=[{"effect": "identity"}], frames=1, beside={"path": str(anamorphic), "start": 0})
        self.assertEqual((beside["width"], beside["height"]), (160 + 156, 44))   # beside keeps its own shape at that height: 44 * 32/9, even

    def test_a_baked_curve_lands_on_its_frames(self):
        _, reply = self.bake(self.grey, chain=[{"effect": "dim", "anchor_frame": 1, "params": {"gain": [[0, 1], [4, 0]]}}])
        self.assertEqual(reply["state"], "completed", reply)
        for index, expected in enumerate((128, 128, 96, 64, 32, 0)):
            done = subprocess.run([FFMPEG, "-v", "error", "-i", reply["result"]["bakes"][0]["output"], "-vf", f"select=eq(n\\,{index})", "-frames:v", "1",
                                   "-pix_fmt", "gray", "-f", "rawvideo", "-"], capture_output=True, check=True)
            self.assertAlmostEqual(sum(done.stdout) / len(done.stdout), expected, delta=8, msg=f"frame {index}")

    def test_a_bake_whose_shader_does_not_compile_fails_and_writes_nothing(self):
        out, reply = self.bake(self.grey, chain=[{"effect": "broken"}])
        self.assertEqual(reply["state"], "failed")
        self.assertRegex(reply["error"], "did not compile.*line 7: 'nope'")
        self.assertEqual((reply["result"]["bakes"], list(out.iterdir())), ([], []))

    def test_colour_tags_are_the_sources_own(self):
        tagged = self.base / "tagged.mp4"
        try:
            ffmpeg("-f", "lavfi", "-i", "testsrc2=s=160x90:r=30:d=1", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-colorspace", "bt709", "-color_range", "tv", str(tagged))
        except subprocess.CalledProcessError:
            self.skipTest("this FFmpeg has no libx264 to write a tagged source")
        colour, _ = fx._probe(tagged)
        self.assertEqual(colour.get("color_space"), "bt709")
        _, reply = self.bake(tagged)
        clip = reply["result"]["bakes"][0]
        self.assertEqual((clip["colour"], fx._probe(Path(clip["output"]))[0]), (colour, colour))
        _, untagged = self.bake(self.pattern)
        self.assertEqual((untagged["result"]["bakes"][0]["colour"], fx._probe(Path(untagged["result"]["bakes"][0]["output"]))[0]), ({}, {}))
        full = self.base / "full.mp4"   # full range: the clip must say so too, or an editor would read it darker and flatter
        ffmpeg("-f", "lavfi", "-i", "testsrc2=s=160x90:r=30:d=1", "-vf", "scale=out_range=pc,format=yuvj420p", "-c:v", "libx264", "-color_range", "pc", "-colorspace", "bt709", str(full))
        _, reply = self.bake(full)
        clip = reply["result"]["bakes"][0]
        self.assertEqual((clip["colour"].get("color_range"), fx._probe(Path(clip["output"]))[0].get("color_range"), clip["warnings"]), ("pc", "pc", []))

    def test_the_same_request_is_served_from_the_cache_until_the_effect_changes(self):
        arguments = {"chain": [{"effect": "dim", "params": {"gain": 0.75}}], "frames": 2}
        first, again = self.preview(self.grey, **arguments), self.preview(self.grey, **arguments)
        self.assertEqual((first["cached"], again["cached"], again["path"]), (False, True, first["path"]))
        other = self.preview(self.grey, chain=[{"effect": "dim", "params": {"gain": 0.5}}], frames=2)
        self.assertNotEqual(other["path"], first["path"])
        self.assertFalse(any(path.suffix == ".hook" for path in self.bridge.media_cache().iterdir()))


def cube(size, text=""):
    """A valid .cube of `size`, with `text` (extra lines) placed after its header."""
    steps = max(size - 1, 1)
    rows = [f"{r / steps:.6f} {g / steps:.6f} {b / steps:.6f}" for b in range(size) for g in range(size) for r in range(size)]
    return f"# test look\nTITLE \"look\"\n{text}LUT_3D_SIZE {size}\n" + "\n".join(rows) + "\n"


class LutFileTests(unittest.TestCase):
    """A 3D LUT is checked before FFmpeg sees it; the chain records its path, content hash and size, and a folder named lut is ignored."""
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.home = self.base / "bridge"
        self.folder = self.base / "looks" / "Ana's, [teal] \u00e9 v2"   # an apostrophe, a comma, brackets and an accent
        self.folder.mkdir(parents=True)
        self.look = self.folder / "look \u00e9.cube"
        self.look.write_text(cube(2), "ascii")
        write_effect(self.base / "effects", DIM)

    def test_a_valid_cube_is_read_once_and_hashed(self):
        lut = fx.read_lut(str(self.look))
        data = self.look.read_bytes()
        self.assertEqual((lut["size"], lut["bytes"], lut["sha256"], lut["data"]), (2, len(data), hashlib.sha256(data).hexdigest(), data))

    def test_malformed_cubes_are_refused_before_ffmpeg_with_the_reason(self):
        cases = [("look.txt", cube(2), "must be a .cube file"), ("look.cube", "TITLE \"x\"\n", "has no LUT_3D_SIZE"),
                 ("look.cube", cube(1), "from 2 to 65"), ("look.cube", "LUT_3D_SIZE 66\n0 0 0\n", "from 2 to 65"),
                 ("look.cube", "LUT_1D_SIZE 2\n0 0 0\n1 1 1\n", "1D LUT"), ("look.cube", cube(2, "DOMAIN_MAX 2 2 2\n"), "DOMAIN_MAX must be 1 1 1"),
                 ("look.cube", cube(2, "DOMAIN_MIN 0.1 0 0\n"), "DOMAIN_MIN must be 0 0 0"),
                 ("look.cube", "\n".join(cube(2).splitlines()[:-1]) + "\n", "data lines, expected 8"),("look.cube", cube(2).replace("1.000000 1.000000 1.000000", "nan 1 1"), "not three finite numbers"),
                 ("look.cube", cube(2).replace("1.000000 1.000000 1.000000", "1 1"), "not three finite numbers"),
                 ("look.cube", cube(2, "FOO 3\n"), "keyword FOO is not supported"), ("look.cube", "0 0 0\nLUT_3D_SIZE 2\n", "before LUT_3D_SIZE")]
        for name, text, reason in cases:
            path = self.folder / name
            path.write_text(text, "ascii")
            with self.subTest(reason=reason), self.assertRaisesRegex(ToolError, reason):
                fx.read_lut(str(path))
        big = self.folder / "big.cube"
        big.write_bytes(b"#" * (fx.LUT_MAX_BYTES + 1))
        with self.assertRaisesRegex(ToolError, "larger than 4 MiB"):
            fx.read_lut(str(big))
        bad = self.folder / "bad.cube"
        bad.write_bytes(b"LUT_3D_SIZE 2\n\xff\xfe\x00")
        with self.assertRaisesRegex(ToolError, "UTF-8"):
            fx.read_lut(str(bad))
        with self.assertRaisesRegex(ToolError, "absolute"):
            fx.read_lut("look.cube")

    def test_the_chain_takes_only_a_path_and_records_it_with_its_hash(self):
        lut = {"effect": "lut", "params": {"path": str(self.look)}}
        for entry, reason in (({**lut, "level": "light"}, "no level"), ({**lut, "anchor_frame": 3}, "no anchor_frame"),
                              ({"effect": "lut", "params": {"path": str(self.look), "intensity": 0.5}}, 'params {"path"'),
                              ({"effect": "lut"}, 'params {"path"')):
            with self.subTest(entry=entry), self.assertRaisesRegex(ToolError, reason):
                fx.resolve_chain([entry], self.home)
        items = fx.resolve_chain([{"effect": "dim"}, lut, {"effect": "identity"}], self.home)
        self.assertEqual([("lut" in item) for item in items], [False, True, False])
        recorded = fx.receipt_chain(items)[1]
        self.assertEqual(recorded["effect"], "lut")
        self.assertEqual(recorded["params"], {"path": str(self.look), "sha256": hashlib.sha256(self.look.read_bytes()).hexdigest(),
                                              "bytes": self.look.stat().st_size})

    def test_shader_and_lut_stages_keep_their_order(self):
        items = fx.resolve_chain([{"effect": "dim"}, {"effect": "lut", "params": {"path": str(self.look)}}, {"effect": "identity"}], self.home)
        cut = fx.stages(items, 30.0)
        self.assertEqual([kind for kind, _ in cut], ["shader", "lut", "shader"])
        self.assertEqual(cut[0][1], fx.compose(items[:1], 30.0))
        self.assertEqual(cut[2][1], fx.compose(items[2:], 30.0))   # its own pass count: CB_FRAME counts within each hook

    def test_without_a_lut_the_key_text_is_the_hook_text_as_before(self):
        items = fx.resolve_chain([{"effect": "dim", "params": {"gain": 0.5}}, {"effect": "identity"}], self.home)
        self.assertEqual(fx.signature(fx.stages(items, 30.0)), fx.compose(items, 30.0))

    def test_a_lut_whose_content_changes_at_the_same_size_and_date_is_another_key(self):
        chain = [{"effect": "lut", "params": {"path": str(self.look)}}]
        before = fx.signature(fx.stages(fx.resolve_chain(chain, self.home), 30.0))
        stat = self.look.stat()
        text = cube(2).replace("1.000000 0.000000 0.000000", "0.900000 0.000000 0.000000")
        self.assertEqual(len(text), len(cube(2)))
        self.look.write_text(text, "ascii")
        os.utime(self.look, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        self.assertEqual(self.look.stat().st_size, stat.st_size)
        self.assertNotEqual(fx.signature(fx.stages(fx.resolve_chain(chain, self.home), 30.0)), before)

    def test_lut_is_listed_and_a_folder_of_that_name_is_ignored(self):
        broken = self.base / "effects" / "lut"
        broken.mkdir()
        (broken / "effect.json").write_text("{not json", "utf-8")
        listed = {entry["name"]: entry for entry in fx.catalog(self.home)["effects"]}
        self.assertTrue(listed["lut"]["builtin"] and "error" not in listed["lut"])
        self.assertEqual(sorted(listed["lut"]["params"]), ["path"])
        self.assertEqual(fx.load("lut", self.home)["name"], "lut")

    def test_variants_are_checked_before_any_render(self):
        chain = [{"effect": "dim"}]
        source = self.base / "clip.mp4"
        source.write_bytes(b"x")
        with patch.object(fx, "preview", side_effect=AssertionError("no render before the checks")):
            for variants, options, reason in (([{"level": "dark"}], {}, "2 to 4 settings"), ([{"level": "dark"}] * 5, {}, "2 to 4 settings"),
                                              ([{"level": "dark"}, {}], {}, "changes nothing"),
                                              ([{"level": "dark"}, {"shader": "x"}], {}, "unexpected fields"),
                                              ([{"level": "dark"}, {"level": "dark"}], {"output": "clip"}, "variants is for strips"),
                                              ):
                with self.subTest(variants=variants, options=options):
                    with self.assertRaisesRegex(ToolError, reason):
                        fx.preview_variants(self.base / "cache", self.home, source, 0, chain, variants, **options)
            with self.assertRaisesRegex(ToolError, "last chain item, and that item is lut"):
                fx.preview_variants(self.base / "cache", self.home, source, 0, [{"effect": "dim"}, {"effect": "lut", "params": {"path": str(self.look)}}],
                                    [{"level": "dark"}, {"level": "dark"}])


@unittest.skipUnless(HAVE_PLACEBO, SKIP_REASON + ", with a libplacebo filter that can run (a Vulkan device)")
class LookRenderTests(unittest.TestCase):
    """The new looks and the LUT step, rendered by FFmpeg; each class-level source serves several assertions."""
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        base = cls.base = Path(cls.temp.name)
        cls.source = base / "looks.mp4"
        ffmpeg("-f", "lavfi", "-i", "testsrc2=s=160x90:r=30:d=2", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-colorspace", "bt709",
               "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv", str(cls.source))
        cls.red = base / "red.mp4"
        ffmpeg("-f", "lavfi", "-i", "color=c=0xc04040:s=160x90:r=30:d=1", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(cls.red))
        cls.ntsc = base / "ntsc.mp4"
        ffmpeg("-f", "lavfi", "-i", "testsrc2=s=160x90:r=60000/1001:d=1", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(cls.ntsc))
        # The awkward path: an apostrophe, a comma, brackets and an accent in the folder and the name.
        folder = base / "Ana's, [look] \u00e9"
        folder.mkdir()
        cls.identity_lut = folder / "identity \u00e9.cube"
        cls.identity_lut.write_text(cube(9), "ascii")
        inverted = [f"{1 - r / 8:.6f} {g / 8:.6f} {b / 8:.6f}" for b in range(9) for g in range(9) for r in range(9)]
        cls.invert_red = folder / "invert, red [1].cube"
        cls.invert_red.write_text("LUT_3D_SIZE 9\n" + "\n".join(inverted) + "\n", "ascii")
        write_effect(base / "effects", DIM)
        cls.bridge = Bridge(base / "bridge")

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def preview(self, source=None, **arguments):
        return self.bridge.call("cutbridge_fx_preview", {"source": str(source or self.source), "start": 0.5, "tile_width": 160, **arguments})

    @staticmethod
    def red_mean(path):
        """Mean of the red plane of a picture (rgb24 out)."""
        data = subprocess.run([FFMPEG, "-v", "error", "-i", str(path), "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                              capture_output=True, check=True).stdout
        return sum(data[0::3]) / (len(data) // 3)

    def test_level_zero_of_each_new_look_is_the_untouched_picture(self):
        identity = self.preview(chain=[{"effect": "identity"}], frames=3)
        for name in ("film_halation", "film_grain", "color_grade"):
            with self.subTest(effect=name):
                zero = self.preview(chain=[{"effect": name, "level": "0"}], frames=3)
                self.assertEqual(Path(zero["path"]).read_bytes(), Path(identity["path"]).read_bytes())

    def test_a_lut_with_awkward_path_renders_and_keeps_an_identity_table_close_to_the_source(self):
        plain = self.preview(chain=[{"effect": "identity"}], frames=3)
        lut = self.preview(chain=[{"effect": "lut", "params": {"path": str(self.identity_lut)}}], frames=3)
        self.assertTrue(lut["checks"]["edges"]["ok"], lut["checks"])
        self.assertEqual(lut["chain"][0]["params"]["sha256"], hashlib.sha256(self.identity_lut.read_bytes()).hexdigest())
        self.assertGreater(cell_psnr(lut["path"], plain["path"], 0, 1), 35)   # measured 38.8 dB: two pipelines, not one picture

    def test_the_lut_runs_in_its_place_in_the_chain(self):
        # Red 0.75. Invert then halve: 0.25, then 0.125 (32). Halve then invert: 0.375, then 0.625 (159).
        halve = {"effect": "dim", "params": {"gain": 0.5}}
        lut = {"effect": "lut", "params": {"path": str(self.invert_red)}}
        first = self.preview(source=self.red, chain=[lut, halve], frames=1)
        second = self.preview(source=self.red, chain=[halve, lut], frames=1)
        self.assertAlmostEqual(self.red_mean(first["path"]), 32, delta=8)
        self.assertAlmostEqual(self.red_mean(second["path"]), 159, delta=8)

    def test_a_bake_with_a_lut_keeps_its_frames_on_ntsc(self):
        out = self.base / "ntsc-bake"
        out.mkdir()
        chain = [{"effect": "color_grade", "level": "warm"}, {"effect": "lut", "params": {"path": str(self.invert_red)}},
                 {"effect": "film_grain", "level": "light"}]
        reply = self.bridge.call("cutbridge_fx_bake", {"output_dir": str(out), "bakes": [{"source": str(self.ntsc), "start": 0, "frames": 30, "chain": chain}]}, 50)
        self.assertEqual(reply["state"], "completed", reply)
        clip = reply["result"]["bakes"][0]
        self.assertEqual((clip["frames"], clip["fps"]), (30, round(60000 / 1001, 3)))
        video = RenderTests.streams(clip["output"])[0]
        self.assertEqual(video["nb_read_frames"], "30")
        self.assertEqual(clip["chain"][1]["params"]["bytes"], self.invert_red.stat().st_size)

    def test_variants_stack_one_row_per_setting(self):
        plain = self.preview(chain=[{"effect": "film_grain", "level": "light"}], frames=2)
        stacked = self.preview(chain=[{"effect": "film_grain", "level": "light"}], frames=2,
                               variants=[{"level": "0"}, {"level": "strong"}, {"params": {"amount": 0.05}}])
        self.assertEqual((stacked["rows"], stacked["height"], stacked["width"]), (3, 3 * plain["height"], plain["width"]))
        self.assertEqual([variant["setting"] for variant in stacked["variants"]], [{"level": "0"}, {"level": "strong"}, {"params": {"amount": 0.05}}])
        self.assertEqual(stacked["variants"][0]["checks"], self.preview(chain=[{"effect": "film_grain", "level": "0"}], frames=2)["checks"])


if __name__ == "__main__":
    unittest.main()
