"""Effects engine: looks built in-house as GLSL shaders that FFmpeg's libplacebo filter runs on the graphics card.

An effect is a folder of data: effect.json (parameters, levels) and shader.hook (GLSL in mpv's hook format). Parameter values are
checked against the effect's own schema and written into the shader by this module as #define lines and generated functions: a
caller's text never reaches the shader. This module previews a chain of effects as a strip of frames and bakes it into a new clip;
the source is only read and nothing here touches VEGAS. See docs/effects.md.
"""
import hashlib
import json
import math
import os
import re
import shutil
import time
import uuid
from contextlib import nullcontext
from fractions import Fraction
from pathlib import Path

from .schemas import ToolError

FORMAT = 1
NAME = re.compile(r"[a-z0-9_]{1,40}")
PARAM_NAME = re.compile(r"[a-z][a-z0-9_]{0,30}")
COLOR = re.compile(r"#[0-9a-fA-F]{6}")
MAX_FILE_BYTES = 65536
MAX_POINTS = 32
MAX_FRAME = 100000
EFFECT_KEYS = {"cutbridge_effect", "name", "version", "engine", "description", "replaces", "window", "params", "levels"}
PARAM_KEYS = {"type", "min", "max", "default", "curve"}
PARAM_TYPES = ("number", "integer", "boolean", "color")
CURVES = ("linear", "smooth", "hold")
GLSL_ERROR = re.compile(r"input:(\d+): error: (.+)")
BUILTIN = Path(__file__).resolve().parent / "effects"


def effect_dirs(home=None):
    """Folders searched for an effect, the user's own first: CUTBRIDGE_EFFECTS or <mailbox>/../effects, then the built-in ones."""
    configured = os.environ.get("CUTBRIDGE_EFFECTS")
    own = [Path(configured)] if configured else [Path(home).parent / "effects"] if home is not None else []
    return own + [BUILTIN]


def _number(spec, value, label):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ToolError(f"{label} must be a finite number")
    if spec["type"] == "integer":
        if value != int(value):
            raise ToolError(f"{label} must be a whole number (got {value})")
        value = int(value)
    if not spec.get("min", -math.inf) <= value <= spec.get("max", math.inf):
        raise ToolError(f"{label} must be between {spec.get('min', '-inf')} and {spec.get('max', 'inf')} (got {value})")
    return value


def _curve(spec, points, label):
    """[[frame, value, interpolation?], ...] with rising frames; the interpolation names how a point is reached from the one before."""
    if not 2 <= len(points) <= MAX_POINTS:
        raise ToolError(f"{label} takes 2 to {MAX_POINTS} points [frame, value, interpolation?]")
    curve = []
    for index, point in enumerate(points):
        if not isinstance(point, list) or len(point) not in (2, 3):
            raise ToolError(f"{label}[{index}] must be [frame, value] or [frame, value, interpolation]")
        frame = _number({"type": "number", "min": -MAX_FRAME, "max": MAX_FRAME}, point[0], f"{label}[{index}] frame")
        if curve and frame <= curve[-1][0]:
            raise ToolError(f"{label}[{index}] frame must be after the previous point's")
        interpolation = point[2] if len(point) == 3 else "linear"
        if interpolation not in CURVES:
            raise ToolError(f"{label}[{index}] interpolation must be one of: {', '.join(CURVES)}")
        curve.append([frame, _number(spec, point[1], f"{label}[{index}] value"), interpolation])
    return curve


def _value(spec, value, label):
    if spec["type"] == "boolean":
        if not isinstance(value, bool):
            raise ToolError(f"{label} must be true or false")
        return value
    if spec["type"] == "color":
        if not isinstance(value, str) or COLOR.fullmatch(value) is None:
            raise ToolError(f"{label} must be a colour written #rrggbb")
        return value.lower()
    if isinstance(value, list):
        if not spec.get("curve"):
            raise ToolError(f"{label} takes one value, not a curve")
        return _curve(spec, value, label)
    return _number(spec, value, label)


def _passes(text, name):
    """The shader's passes as {headers, body, line}: line is where the body starts in shader.hook, so compile errors point there."""
    passes, current = [], None
    for number, line in enumerate(text.splitlines(), 1):
        if line.startswith("//!"):
            if line[3:].split()[:1] in (["PARAM"], ["TEXTURE"], ["WHEN"]):
                raise ToolError(f"Effect {name}: shader.hook line {number}: //!PARAM, //!TEXTURE and //!WHEN are not supported; declare parameters in effect.json")
            if current is None or current["body"]:
                current = {"headers": [], "body": [], "line": number + 1}
                passes.append(current)
            current["headers"].append(line)
            current["line"] = number + 1
        elif current is not None:
            current["body"].append(line)
        elif line.strip() and not line.lstrip().startswith("//"):
            raise ToolError(f"Effect {name}: shader.hook line {number}: code before the first //!HOOK line would be ignored")
    # One //!HOOK MAIN per pass and no condition: every pass then runs exactly once per frame, which CB_FRAME relies on.
    if not passes or any([header.split() for header in block["headers"] if header.startswith("//!HOOK")] != [["//!HOOK", "MAIN"]]
                         or not any(line.strip() for line in block["body"]) for block in passes):
        raise ToolError(f"Effect {name}: every pass of shader.hook needs one //!HOOK MAIN line and a body")
    return passes


def _read(folder, name):
    """One effect folder, fully checked: a wrong file is refused here, before any frame is rendered."""
    def fail(message):
        raise ToolError(f"Effect {name}: {message}")

    try:
        raw, shader = (folder / "effect.json").read_bytes(), (folder / "shader.hook").read_bytes()
    except OSError as error:
        fail(f"{Path(error.filename or 'a file').name} cannot be read (an effect is effect.json plus shader.hook)")
    if max(len(raw), len(shader)) > MAX_FILE_BYTES:
        fail(f"effect.json and shader.hook are limited to {MAX_FILE_BYTES} bytes each")
    try:
        spec, text = json.loads(raw.decode("utf-8")), shader.decode("utf-8")
    except ValueError:
        fail("effect.json must be JSON and both files UTF-8")
    if not isinstance(spec, dict) or spec.get("cutbridge_effect") != FORMAT:
        fail(f'effect.json must be an object with "cutbridge_effect": {FORMAT}')
    if spec.keys() - EFFECT_KEYS:
        fail(f"effect.json has unexpected fields: {', '.join(sorted(spec.keys() - EFFECT_KEYS))}")
    if spec.get("name") != name:
        fail("the name in effect.json must be the folder's name")
    if isinstance(spec.get("version"), bool) or not isinstance(spec.get("version"), int) or spec["version"] < 1:
        fail("version must be a whole number from 1")
    if spec.get("engine") != "shader":
        fail('engine must be "shader"')
    if not isinstance(spec.get("description", ""), str) or len(spec.get("description", "")) > 400:
        fail("description must be text of at most 400 characters")
    replaces = spec.get("replaces", [])
    if not isinstance(replaces, list) or len(replaces) > 16 or not all(isinstance(item, str) and len(item) <= 80 for item in replaces):
        fail("replaces must be a list of at most 16 names")
    window = spec.get("window", {})
    if (not isinstance(window, dict) or window.keys() - {"pre_frames", "post_frames"}
            or not all(isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= MAX_FRAME for value in window.values())):
        fail("window takes pre_frames and post_frames, whole numbers from 0")
    params = spec.get("params")
    if not isinstance(params, dict) or len(params) > 32:
        fail("params must be an object of at most 32 parameters")
    for key, param in params.items():
        if PARAM_NAME.fullmatch(key) is None or not isinstance(param, dict) or param.keys() - PARAM_KEYS:
            fail(f"parameter {key}: the name is a-z, 0-9 and _ and the fields are {', '.join(sorted(PARAM_KEYS))}")
        if param.get("type") not in PARAM_TYPES or "default" not in param:
            fail(f"parameter {key} needs a type ({', '.join(PARAM_TYPES)}) and a default")
        if param.get("curve") not in (None, False, True) or (param.get("curve") and param["type"] != "number"):
            fail(f"parameter {key}: curve is true or false, and only a number can be a curve")
        for bound in ("min", "max"):
            if bound in param and (isinstance(param[bound], bool) or not isinstance(param[bound], (int, float)) or not math.isfinite(param[bound])):
                fail(f"parameter {key}: {bound} must be a number")
        param["default"] = _value(param, param["default"], f"Effect {name}: parameter {key} default")
    levels = spec.get("levels", {})
    if not isinstance(levels, dict) or len(levels) > 8:
        fail("levels must be an object of at most 8 levels")
    for level, overrides in levels.items():
        if NAME.fullmatch(level) is None or not isinstance(overrides, dict) or overrides.keys() - params.keys():
            fail(f"level {level} must override known parameters only")
        for key, value in overrides.items():
            overrides[key] = _value(params[key], value, f"Effect {name}: level {level}.{key}")
    return {"name": name, "version": spec["version"], "description": spec.get("description", ""), "replaces": replaces, "window": window,
            "params": params, "levels": levels, "passes": _passes(text, name), "builtin": folder.parent == BUILTIN}


def load(name, home=None):
    """The effect of that name, the user's own before a built-in one; ToolError when it is unknown or its files are wrong."""
    if not isinstance(name, str) or NAME.fullmatch(name) is None:
        raise ToolError("An effect name is 1 to 40 characters: a-z, 0-9 and _")
    for folder in effect_dirs(home):
        if (folder / name / "effect.json").is_file():
            return _read(folder / name, name)
    raise ToolError(f"Unknown effect {name}. Call cutbridge_fx_preview without arguments to list the effects.")


def catalog(home=None):
    """Every effect found; a folder whose files are wrong is listed with its error instead of hiding the others."""
    found = {}
    for folder in effect_dirs(home):
        try:
            entries = sorted(entry for entry in folder.iterdir() if (entry / "effect.json").is_file())
        except OSError:
            continue
        for entry in entries:
            if entry.name in found or NAME.fullmatch(entry.name) is None:
                continue
            try:
                effect = _read(entry, entry.name)
                found[entry.name] = {key: effect[key] for key in ("name", "version", "description", "replaces", "window", "params", "levels", "builtin")}
            except ToolError as error:
                found[entry.name] = {"name": entry.name, "error": str(error)}
    return {"kind": "effects", "effects": [found[name] for name in sorted(found)], "folders": [str(folder) for folder in effect_dirs(home)]}


def resolve(effect, level=None, params=None):
    """Every parameter's value: the default, then the level's, then the caller's, each checked against the effect's schema."""
    name, values = effect["name"], {key: spec["default"] for key, spec in effect["params"].items()}
    if level is not None:
        if level not in effect["levels"]:
            raise ToolError(f"Effect {name} has no level {level}; its levels: {', '.join(effect['levels']) or 'none'}")
        values.update(effect["levels"][level])
    for key, value in (params or {}).items():
        if key not in effect["params"]:
            raise ToolError(f"Effect {name} has no parameter {key}; its parameters: {', '.join(effect['params']) or 'none'}")
        values[key] = _value(effect["params"][key], value, f"{name}.{key}")
    return values


def _float(value):
    text = f"{float(value):.8f}".rstrip("0")
    return text + "0" if text.endswith(".") else text


def _prelude(effect, values, anchor, fps, index, total):
    """GLSL written from checked values only: P_<NAME> per parameter, CB_FRAME (frame of the range, from 0), CB_REL (frames since
    the anchor) and CB_FPS.

    libplacebo's `frame` is 1 on the first pass it runs and grows by one per pass, not per picture (measured with FFmpeg 8.1: the
    second of two passes saw 2, 4, 6, 8), so the frame of the range is derived from this pass's rank among the file's passes.
    """
    lines = [f"#define CB_FPS ({_float(fps)})", f"#define CB_FRAME ((frame - {index + 1}) / {total})",
             f"#define CB_REL (float(CB_FRAME) - ({_float(anchor)}))"]
    for key, value in values.items():
        spec, macro = effect["params"][key], "P_" + key.upper()
        if spec["type"] == "boolean":
            lines.append(f"#define {macro} {int(value)}")
        elif spec["type"] == "integer":
            lines.append(f"#define {macro} ({value})")
        elif spec["type"] == "color":
            lines.append(f"#define {macro} vec3({', '.join(_float(int(value[at:at + 2], 16) / 255) for at in (1, 3, 5))})")
        elif not spec.get("curve"):
            lines.append(f"#define {macro} ({_float(value)})")
        elif not isinstance(value, list):
            lines.append(f"#define {macro}(f) ({_float(value)})")
        else:
            lines.append(f"float cb_{key}(float f) {{")
            lines.append(f"    if (f <= {_float(value[0][0])}) return {_float(value[0][1])};")
            for (frame0, value0, _), (frame1, value1, interpolation) in zip(value, value[1:]):
                progress = f"(f - ({_float(frame0)})) / {_float(frame1 - frame0)}"
                if interpolation == "smooth":
                    progress = f"smoothstep(0.0, 1.0, {progress})"
                reached = _float(value0) if interpolation == "hold" else f"mix({_float(value0)}, {_float(value1)}, {progress})"
                lines.append(f"    if (f < {_float(frame1)}) return {reached};")
            lines += [f"    return {_float(value[-1][1])};", "}", f"#define {macro}(f) cb_{key}(f)"]
    return lines


def resolve_chain(chain, home=None):
    items = []
    for entry in chain:
        effect = load(entry["effect"], home)
        items.append({"effect": effect, "values": resolve(effect, entry.get("level"), entry.get("params")), "anchor_frame": entry.get("anchor_frame", 0)})
    return items


def compose(items, fps):
    """One hook file for the chain. Each pass is compiled on its own (measured), so every pass gets its effect's values."""
    blocks = [(item, block) for item in items for block in item["effect"]["passes"]]
    lines = []
    for index, (item, block) in enumerate(blocks):
        lines += block["headers"] + _prelude(item["effect"], item["values"], item["anchor_frame"], fps, index, len(blocks))
        lines += [f"#line {block['line']}"] + block["body"]
    return "\n".join(lines) + "\n"


def shader_error(log):
    """What libplacebo reported, or None. FFmpeg exits 0 and renders the picture without the effect when a shader does not
    compile (measured with FFmpeg 8.1), so its exit code cannot be trusted here; at log level error it prints nothing else."""
    if "[libplacebo" not in log:
        return None
    found = [f"line {line}: {message.strip()}" for line, message in GLSL_ERROR.findall(log)]
    if found:
        return "The shader did not compile (lines of shader.hook; with several effects, preview them one at a time): " + "; ".join(found[:8])
    return "libplacebo failed: " + log.strip()[-300:]


def _range(cache, home, source, start, span, chain):
    """What rendering `span` frames from `start` needs, refused here when the source or the chain cannot be rendered."""
    from .media import _need_video, info
    meta = info(source, cache)
    video = _need_video(meta)
    if not video.get("fps") or video.get("variable_rate"):
        raise ToolError("Effects need a video with a constant frame rate; render it at a constant rate first")
    # The nominal rate, not the average: a 60 fps recording stamped in whole milliseconds averages 60.0006, whose nearest
    # fraction is 60061/1001 (measured on an OBS file). The two differ by under 1 % here, or the file was refused above.
    rate = Fraction(video.get("nominal_fps") or video["fps"]).limit_denominator(1001)
    fps = float(rate)
    first = round(start * fps)
    if (first + span - 0.5) / fps > meta["duration"]:
        raise ToolError(f"{span} frames from {start}s run past the end of the media ({meta['duration']:.3f}s)")
    items = resolve_chain(chain, home)
    return {"meta": meta, "video": video, "fps": fps, "rate": rate, "first": first, "shader": compose(items, fps),
            # Half a frame early, as interpolate.py does, so the seek lands on frame `first` and not on its neighbour.
            "seek": [] if first == 0 else ["-ss", f"{(first - 0.5) / fps + (video.get('start_time') or 0):.6f}"],
            "chain": [{"effect": item["effect"]["name"], "version": item["effect"]["version"], "anchor_frame": item["anchor_frame"],
                       "params": item["values"]} for item in items]}


EXPOSURE_TILE = (64, 36)   # grey size of each frame measured for the exposure check
WHITE = 240                # near-white luma, as in media.frame_stats
WASHED_OUT = 20            # percentage points of near-white pixels the effect may add before it is reported


def _exposure(fx, source, columns, frames, step):
    """Per-frame mean luma and near-white percent with and without the effect, from two grey tile strips: the frame where the
    effect adds the most near-white pixels, and a warning when it washes the picture out (a bloom on an already bright sky)."""
    width, height = EXPOSURE_TILE
    stride = width * columns

    def measure(strip, index):
        row, column = divmod(index, columns)
        pixels = [strip[(row * height + y) * stride + column * width + x] for y in range(height) for x in range(width)]
        return round(sum(pixels) / len(pixels), 1), round(100 * sum(value >= WHITE for value in pixels) / len(pixels), 1)

    rows = []
    for index in range(frames):
        (luma, white), (source_luma, source_white) = measure(fx, index), measure(source, index)
        rows.append({"frame": index * step, "luma": luma, "white_percent": white, "source_luma": source_luma, "source_white_percent": source_white})
    peak = max(rows, key=lambda row: (row["white_percent"] - row["source_white_percent"], row["luma"] - row["source_luma"]))
    added = round(peak["white_percent"] - peak["source_white_percent"], 1)
    warnings = [f"Frame {peak['frame']} is {peak['white_percent']} % near-white against {peak['source_white_percent']} % without the effect: "
                "it washes the picture out; lower intensity or flash, or raise threshold"] if added > WASHED_OUT else []
    return {"exposure": {"peak": peak, "added_white_points": added}, "warnings": warnings}


def preview(cache, home, source, start, chain, frames=15, step=1, columns=5, tile_width=384):
    """One strip of `frames` frames, every `step`-th from `start`, with the chain applied; cached like the other media images."""
    from .media import _cached, _key, _run, _size, _tool
    span = (frames - 1) * step + 1   # every frame in between is rendered: the frame counter drives the animation
    facts = _range(cache, home, source, start, span, chain)
    first, fps, shader = facts["first"], facts["fps"], facts["shader"]
    columns = min(columns, frames)
    rows = math.ceil(frames / columns)

    def build(base):
        out, hook = base.with_suffix(".jpg"), base.with_suffix(".hook")
        grey = {"fx": base.with_suffix(".fx.gray"), "source": base.with_suffix(".src.gray")}
        hook.write_text(shader, "utf-8", newline="\n")
        pick, small = f"select='not(mod(n\\,{step}))'", f"scale={EXPOSURE_TILE[0]}:{EXPOSURE_TILE[1]},format=gray,tile={columns}x{rows}"
        # The shader is named without its folder (FFmpeg runs in the cache): a Windows path would need escaping inside a filter.
        # Small grey copies of the same frames with and without the effect measure what the effect does to the exposure.
        graph = (f"[0:v]trim=end_frame={span},split[raw][plain];[raw]libplacebo=custom_shader_path={hook.name},{pick},split[shown][fx];"
                 f"[shown]scale={tile_width}:-2,tile={columns}x{rows}[strip];[fx]{small}[fxg];[plain]{pick},{small}[srcg]")
        clock = time.monotonic()
        try:
            done = _run([_tool("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error", "-y", *facts["seek"], "-i", str(source), "-an",
                         "-filter_complex", graph, "-map", "[strip]", "-frames:v", "1", "-q:v", "4", str(out),
                         "-map", "[fxg]", "-frames:v", "1", "-f", "rawvideo", grey["fx"].name,
                         "-map", "[srcg]", "-frames:v", "1", "-f", "rawvideo", grey["source"].name], 300, cwd=cache)
            problem = shader_error(done.stderr.decode("utf-8", "replace"))
            if problem:
                raise ToolError(problem)
            if not out.is_file():
                raise ToolError("No frame was produced in that range")
            measured = grey["fx"].is_file() and grey["source"].is_file()
            exposure = _exposure(grey["fx"].read_bytes(), grey["source"].read_bytes(), columns, frames, step) if measured else {}
        finally:
            for path in grey.values():
                path.unlink(missing_ok=True)
        width, height = _size(out)
        return {"kind": "image", "path": str(out), "width": width, "height": height, "bytes": out.stat().st_size, "source": str(source),
                "start": round(first / fps, 6), "start_frame": first, "fps": round(fps, 3), "frames": frames, "step": step,
                "columns": columns, "rows": rows, "seconds": round(time.monotonic() - clock, 2), "chain": facts["chain"],
                "order": "left to right, top to bottom", **exposure,
                "notes": "Frames are samples to look at. An effect is accepted by the user, not by this tool."}
    signature = hashlib.sha256(shader.encode("utf-8")).hexdigest()
    return _cached(cache, _key(source, "fx_preview", first=first, frames=frames, step=step, columns=columns, tile_width=tile_width, shader=signature, exposure=1), build)


ENGINE = 1   # part of a clip's key: raise it when the same request would write a different clip
MAX_BAKE_FRAMES = 3600
# Tried in this order. H.264 in MP4 at the source's size and rate is a format VEGAS 23 opens; 8-bit 4:2:0 is what game recordings are.
ENCODERS = (("h264_nvenc", ["-preset", "p5", "-rc", "vbr", "-cq", "15", "-b:v", "0"]), ("libx264", ["-crf", "14", "-preset", "medium"]))
COLOUR_OPTIONS = {"color_range": "-color_range", "color_space": "-colorspace", "color_transfer": "-color_trc", "color_primaries": "-color_primaries"}
COLOUR_VALUE = re.compile(r"[a-z0-9_-]{1,32}")


def _probe(path, count=False):
    """The first video stream's colour tags (only those that are set) and, with count, the number of frames that decode."""
    from .media import _run, _tool
    fields = ",".join(COLOUR_OPTIONS) + (",nb_read_frames" if count else "")
    done = _run([_tool("ffprobe"), "-v", "error", *(["-count_frames"] if count else []), "-select_streams", "v:0", "-show_entries", f"stream={fields}",
                 "-of", "json", str(path)], 300)
    try:
        stream = (json.loads(done.stdout).get("streams") or [{}])[0]
    except ValueError as error:
        raise ToolError(f"ffprobe could not describe {path.name}") from error
    colour = {field: stream[field] for field in COLOUR_OPTIONS
              if isinstance(stream.get(field), str) and stream[field] not in ("unknown", "unspecified") and COLOUR_VALUE.fullmatch(stream[field])}
    return colour, int(stream["nb_read_frames"]) if str(stream.get("nb_read_frames", "")).isdigit() else None


def plan_bake(cache, home, item, output_dir):
    """Everything about one bake that can be refused before any work, and the name of the clip it writes.

    The name carries a key of the source file (path, size, date), the range, the shader text with its values and the FFmpeg
    version: the same request names the same clip, so a clip that exists is the result and is not rendered again.
    """
    source, frames = Path(item["source"]), item["frames"]
    facts = _range(cache, home, source, item["start"], frames, item["chain"])
    stat, video = source.stat(), facts["video"]
    key = hashlib.sha256(json.dumps([ENGINE, str(source), stat.st_size, stat.st_mtime_ns, facts["first"], frames, facts["shader"],
                                     facts["meta"].get("source")]).encode("utf-8")).hexdigest()
    needed = 2 * frames * (video.get("width") or 1920) * (video.get("height") or 1080)   # twice a generous byte per pixel per frame
    free = shutil.disk_usage(output_dir).free
    if free < needed:
        raise ToolError(f"Not enough free space in {output_dir}: about {needed / 1e9:.1f} GB needed, {free / 1e9:.1f} GB free")
    return {**facts, "source": source, "frames": frames, "key": key, "stat": stat, "output": output_dir / f"{source.stem[:60]}.fx-{key[:12]}.mp4"}


def bake(cache, home, item, output_dir, guard=None, plan=None):
    """Write one clip: `frames` frames of the source from `start` with the chain applied, video only, at the source's size and rate,
    plus its receipt next to it. Returns the receipt; raises ToolError. The source is only read.

    The clip is staged next to its final name and published complete, never over an existing file. `guard()`, when given, is a
    context manager around the publication: a job's owner refuses there once the job has been reported failed.
    """
    from .assets import write_sidecar
    from .bridge import publish_new
    from .media import _run, _tool
    plan = plan or plan_bake(cache, home, item, output_dir)
    source, frames, fps, output = plan["source"], plan["frames"], plan["fps"], plan["output"]
    receipt_path = output.with_suffix(".json")
    if output.exists():
        try:
            stored = json.loads(receipt_path.read_text("utf-8"))
        except (OSError, ValueError):
            stored = None
        if isinstance(stored, dict) and stored.get("key") == plan["key"]:
            return {**stored, "cache_hit": True}
        raise ToolError(f"{output} exists without the receipt of this bake; it was not replaced. Move it away or use another output_dir.")
    token = uuid.uuid4().hex
    staged, hook = output.with_name(f".{output.stem}.{token}.cutbridge-fx.mp4"), output_dir / f".{token}.cutbridge-fx.hook"
    colour, _ = _probe(source)
    warnings = []
    if plan["video"].get("pix_fmt") not in ("yuv420p", "yuvj420p"):   # yuvj420p is yuv420p with the full range, which the tags carry
        warnings.append(f"The source is {plan['video'].get('pix_fmt')}; the clip is 8-bit 4:2:0 (yuv420p).")
    try:
        hook.write_text(plan["shader"], "utf-8", newline="\n")
        # The shader is named without its folder (FFmpeg runs in output_dir), as in preview. Colour tags are the source's own,
        # and none when it has none, so an editor reads the clip exactly as it reads its source. Frames are stamped by their
        # rank at the exact rate: a recording's own timestamps are whole milliseconds (16, 17, 17 ms at 60 fps: measured).
        rate = plan["rate"]
        graph = (f"trim=end_frame={frames},libplacebo=custom_shader_path={hook.name},"
                 f"setpts=N*{rate.denominator}/({rate.numerator}*TB),format=yuv420p")
        tags = [part for field, value in colour.items() for part in (COLOUR_OPTIONS[field], value)]
        clock, errors, used = time.monotonic(), [], None
        for encoder, options in ENCODERS:
            try:
                done = _run([_tool("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error", "-y", *plan["seek"], "-i", str(source), "-map", "0:v:0",
                             "-vf", graph, "-fps_mode", "cfr", "-r", f"{rate.numerator}/{rate.denominator}", "-c:v", encoder, *options, "-g", "15", "-pix_fmt", "yuv420p", *tags,
                             "-movflags", "+faststart", str(staged)], 120 + frames, cwd=output_dir)
            except ToolError as error:
                errors.append(f"{encoder}: {error}")
                staged.unlink(missing_ok=True)
                continue
            problem = shader_error(done.stderr.decode("utf-8", "replace"))
            if problem:
                raise ToolError(problem)
            used = encoder
            break
        if used is None:
            raise ToolError("No encoder worked: " + " | ".join(errors))
        if used != ENCODERS[0][0]:
            warnings.append(f"Encoded on the processor ({used}): {errors[0][:200]}")
        written, decoded = _probe(staged, count=True)
        if decoded != frames:
            raise ToolError(f"The clip has {decoded} frames instead of {frames}; the source's timestamps are not regular enough to bake")
        # H.264 without a range tag is limited range, so "tv" and no tag say the same thing (NVENC drops a lone "tv": measured).
        if {"color_range": "tv", **written} != {"color_range": "tv", **colour}:
            raise ToolError(f"The clip's colour tags {written} differ from the source's {colour}; it was not published")
        receipt = {"kind": "fx_bake", "key": plan["key"], "output": str(output), "bytes": staged.stat().st_size, "frames": frames, "fps": round(fps, 3),
                   "duration": round(frames / fps, 6), "width": plan["video"].get("width"), "height": plan["video"].get("height"),
                   "source": {"path": str(source), "bytes": plan["stat"].st_size, "modified_ns": plan["stat"].st_mtime_ns,
                              "start": round(plan["first"] / fps, 6), "start_frame": plan["first"]},
                   "chain": plan["chain"], "encoder": used, "colour": colour, "ffmpeg": plan["meta"].get("source"),
                   "seconds": round(time.monotonic() - clock, 2), "warnings": warnings}
        with (guard or nullcontext)():
            try:
                publish_new(staged, output)
            except FileExistsError as error:
                raise ToolError(f"{output} appeared while baking; it was not replaced.") from error
            try:
                write_sidecar(receipt_path, receipt)
            except OSError as error:
                output.unlink(missing_ok=True)   # a clip without its receipt would never be recognised again
                raise ToolError(f"The receipt {receipt_path.name} could not be written ({type(error).__name__}); the clip was removed.") from error
    finally:
        staged.unlink(missing_ok=True)
        hook.unlink(missing_ok=True)
    return {**receipt, "cache_hit": False}


def call(cache, home, arguments):
    if "chain" not in arguments:
        return catalog(home)
    options = {key: arguments[key] for key in ("frames", "step", "columns", "tile_width") if key in arguments}
    return preview(cache, home, Path(arguments["source"]), arguments["start"], arguments["chain"], **options)
