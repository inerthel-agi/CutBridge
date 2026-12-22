"""Effects engine: looks built in-house as GLSL shaders that FFmpeg's libplacebo filter runs on the graphics card.

An effect is a folder of data: effect.json (parameters, levels) and shader.hook (GLSL in mpv's hook format). Parameter values are
checked against the effect's own schema and written into the shader by this module as #define lines and generated functions: a
caller's text never reaches the shader. This module previews a chain of effects as a strip of frames or a short clip, measured
against the source, and bakes it into a new clip;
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

from .profiles import leads, seek, sound_filter, sound_offset
from .schemas import ToolError, absolute_path

FORMAT = 1
LUT = "lut"                 # the built-in pseudo effect: a 3D LUT (.cube) as one item of the chain; a folder of that name is ignored
LUT_MAX_BYTES = 4 * 1024 * 1024
LUT_SIZES = (2, 65)         # LUT_3D_SIZE, inclusive
VARIANT_KEYS = {"level", "params"}
MAX_VARIANTS = 4
LUT_GRAPH = 3                # part of a chain's key when it has a LUT: raise it when the LUT graph changes its pixels (3: 16-bit RGB, flags)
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


LUT_SPEC = {"name": LUT, "version": 1, "engine": "lut", "description": "A 3D LUT (.cube) applied to the picture at this point of the chain; "
            "its output is what the next item sees. Its only parameter is path; no level and no anchor_frame.",
            "replaces": ["3D LUT", "look file"], "window": {}, "params": {"path": {"type": "file", "description": "Absolute .cube file."}},
            "levels": {}, "passes": [], "builtin": True}


def _finite(text):
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def read_lut(value, label="lut path"):
    """The .cube file at value, read once and checked before FFmpeg sees it: {path, sha256, bytes, size, data}, where data are the
    bytes that were checked and hashed (the copy FFmpeg reads is written from them). A 3D LUT only: TITLE, LUT_3D_SIZE from 2 to 65,
    the default DOMAIN, then exactly size^3 lines of three finite numbers. Values outside 0 to 1 are kept: the output clips them."""
    path = absolute_path(value, file=True, label=label)
    if path.suffix.lower() != ".cube":
        raise ToolError(f"{label} must be a .cube file")
    if path.is_symlink() or getattr(os.path, "isjunction", lambda _: False)(path):
        raise ToolError(f"{label} is a link; give the file itself")
    with path.open("rb") as handle:
        data = handle.read(LUT_MAX_BYTES + 1)
    if len(data) > LUT_MAX_BYTES:
        raise ToolError(f"{label} is larger than 4 MiB")
    try:
        lines = data.decode("utf-8-sig").splitlines()
    except UnicodeDecodeError as error:
        raise ToolError(f"{label} must be UTF-8 text") from error
    size, lines_read = None, 0
    for number, raw in enumerate(lines, 1):
        words = raw.split("#", 1)[0].split()
        if not words:
            continue
        key = words[0].upper()
        if key == "TITLE":
            continue
        if key == "LUT_3D_SIZE":
            if size is not None or len(words) != 2 or not (words[1].isascii() and words[1].isdigit()) or not LUT_SIZES[0] <= int(words[1]) <= LUT_SIZES[1]:
                raise ToolError(f"{label} has no LUT_3D_SIZE, or it is not a whole number from {LUT_SIZES[0]} to {LUT_SIZES[1]}")
            size = int(words[1])
        elif key == "LUT_1D_SIZE":
            raise ToolError(f"{label} is a 1D LUT (LUT_1D_SIZE); only 3D LUTs are supported")
        elif key in ("DOMAIN_MIN", "DOMAIN_MAX"):
            bounds, expected = [_finite(word) for word in words[1:]], [0.0] * 3 if key == "DOMAIN_MIN" else [1.0] * 3
            if bounds != expected:
                raise ToolError(f"{label} {key} must be {' '.join(str(int(value)) for value in expected)}: other domains are not supported")
        elif key[0].isalpha() and len(words) != 3:   # a three-word line is data (nan refused as data below)
            raise ToolError(f"{label} keyword {words[0]} is not supported")
        else:
            if size is None:
                raise ToolError(f"{label} has data before LUT_3D_SIZE")
            if len(words) != 3 or any(_finite(word) is None for word in words):
                raise ToolError(f"{label} line {number} is not three finite numbers")
            lines_read += 1
    if size is None:
        raise ToolError(f"{label} has no LUT_3D_SIZE")
    if lines_read != size ** 3:
        raise ToolError(f"{label} has {lines_read} data lines, expected {size ** 3} for LUT_3D_SIZE {size}")
    return {"path": str(path), "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data), "size": size, "data": data}


def load(name, home=None):
    """The effect of that name, the user's own before a built-in one; ToolError when it is unknown or its files are wrong."""
    if not isinstance(name, str) or NAME.fullmatch(name) is None:
        raise ToolError("An effect name is 1 to 40 characters: a-z, 0-9 and _")
    if name == LUT:
        return dict(LUT_SPEC)
    for folder in effect_dirs(home):
        if (folder / name / "effect.json").is_file():
            return _read(folder / name, name)
    raise ToolError(f"Unknown effect {name}. Call cutbridge_fx_preview without arguments to list the effects.")


def catalog(home=None):
    """Every effect found; a folder whose files are wrong is listed with its error instead of hiding the others."""
    found = {LUT: {key: LUT_SPEC[key] for key in ("name", "version", "description", "replaces", "window", "params", "levels", "builtin")}}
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


def _lut_item(entry):
    """A chain item {effect: lut, params: {path}} checked: the LUT read once, and no level, anchor or other parameter."""
    if "level" in entry or entry.get("anchor_frame", 0) != 0:
        raise ToolError("lut takes no level and no anchor_frame; its only parameter is path")
    params = entry.get("params")
    if not isinstance(params, dict) or set(params) != {"path"}:
        raise ToolError('lut takes params {"path": "absolute .cube file"} and nothing else')
    return {"effect": LUT_SPEC, "lut": read_lut(params["path"]), "values": {}, "anchor_frame": 0}


def resolve_chain(chain, home=None):
    items = []
    for entry in chain:
        if entry["effect"] == LUT:
            items.append(_lut_item(entry))
            continue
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


def stages(items, fps):
    """The chain cut at each LUT: ("shader", hook text) for a run of shader items, which keeps its own pass count so CB_FRAME is
    counted within it, and ("lut", read_lut result) for a LUT item, in order."""
    out, run = [], []
    for item in items:
        if "lut" in item:
            if run:
                out.append(("shader", compose(run, fps)))
                run = []
            out.append(("lut", item["lut"]))
        else:
            run.append(item)
    if run or not out:
        out.append(("shader", compose(run, fps)))
    return out


def signature(cut):
    """The text that names a chain in keys: the hook text alone when there is no LUT (every earlier key stays the same), else the
    stages as JSON with each LUT's content SHA-256 and size."""
    if len(cut) == 1 and cut[0][0] == "shader":
        return cut[0][1]
    return json.dumps([["graph", LUT_GRAPH]] + [["shader", value] if kind == "shader" else ["lut", value["sha256"], value["bytes"]] for kind, value in cut])


def chain_graph(cut, names, matrix, full, tagged=True):
    """The FFmpeg filters of the chain: one libplacebo per shader stage, and each LUT between a read as 16-bit RGB and a write back,
    in the matrix and range the source is read with (evidence._reads_as). Measured: with accurate_rnd+full_chroma_int the identity
    LUT is exact in gbrp, gbrp16le and gbrpf32le; without the flags 8-bit RGB wraps super-white to black at the edge."""
    pieces = []
    for (kind, _), name in zip(cut, names):
        if kind == "shader":
            pieces.append(f"libplacebo=custom_shader_path={name}")
        else:
            rng, flags = "pc" if full else "tv", "flags=accurate_rnd+full_chroma_int"
            # An untagged source gets no tags: the scale that writes back sets the matrix, so it is reset to unknown (measured: the
            # encoder would tag the clip bt470bg, and the bake refuses a clip whose tags differ from its source's).
            reset = "" if tagged else ",setparams=colorspace=unknown:color_primaries=unknown:color_trc=unknown"
            pieces.append(f"scale=in_color_matrix={matrix}:in_range={rng}:out_range=pc:{flags},format=gbrp16le,lut3d=file={name}:interp=tetrahedral,"
                          f"scale=out_color_matrix={matrix}:in_range=pc:out_range={rng}:{flags},format=yuv420p{reset}")
    return ",".join(pieces)


def receipt_chain(items):
    """The chain as a receipt or a reply records it; a LUT with its path, content SHA-256 and size in bytes."""
    out = []
    for item in items:
        if "lut" in item:
            lut = item["lut"]
            out.append({"effect": LUT, "version": LUT_SPEC["version"], "anchor_frame": 0,
                        "params": {"path": lut["path"], "sha256": lut["sha256"], "bytes": lut["bytes"]}})
        else:
            out.append({"effect": item["effect"]["name"], "version": item["effect"]["version"], "anchor_frame": item["anchor_frame"],
                        "params": item["values"]})
    return out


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
    cut = stages(items, fps)
    # A LUT is read in the matrix and range the source is read with (evidence._reads_as, the rule the scopes use).
    matrix = full = tagged = None
    if any(kind == "lut" for kind, _ in cut):
        from .evidence import _reads_as
        read = _reads_as(source, video)[1]
        matrix, full, tagged = read["value"], _probe(source)[0].get("color_range") == "pc", read["source"] == "file"
    lead = leads(meta)[0]
    return {"meta": meta, "video": video, "fps": fps, "rate": rate, "first": first, "shader": signature(cut), "stages": cut, "matrix": matrix,
            "full": full, "tagged": tagged, "seek": seek(first, rate, lead), "lead": lead,
            # The file's start is not 0: before the shared seek, a range of such a file showed later frames than its start_frame.
            "shifted": round((video.get("start_time") or 0) - float(lead), 6) != 0,
            "chain": receipt_chain(items)}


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


BLACK = 16                 # grey luma at or below which a pixel is black (full-range grey, as media.frame_stats)
BLACK_TABLE = bytes(int(value <= BLACK) for value in range(256))
EDGE_BAND = 0.02           # share of the width or height measured along each edge
EDGE_ADDED = 10            # percentage points of black an edge band may gain over the source before it is reported
UNCHANGED_DB = 40          # PSNR at or above which a frame counts as the source's own
FLICKER_STEP = 2           # luma levels a frame-to-frame change must reach to count as a flicker step
ROI_SIZE = (160, 90)       # a region is cropped at full size, then measured at this size
STAT = re.compile(r"n:(\d+) .*?(?:psnr_avg|All):(\S+)")   # one line per frame of FFmpeg's psnr or ssim stats_file
CLIP_WIDTH = 960
MAX_CLIP_FRAMES = 600
# A preview clip is for looking at: smaller than a bake (the media cache holds 512 MiB), same order of encoders.
CLIP_ENCODERS = (("h264_nvenc", ["-preset", "p4", "-rc", "vbr", "-cq", "20", "-b:v", "0"]), ("libx264", ["-crf", "20", "-preset", "veryfast"]))


def _even(value):
    return 2 * max(1, round(value / 2))


def _scores(path, frames):
    """Per-frame values of a psnr or ssim stats_file in frame order; None unless it holds one line per frame."""
    try:
        values = [float(value) for _, value in STAT.findall(path.read_text("utf-8"))]   # float("inf") for identical frames
    except (OSError, ValueError):
        return None
    return values if len(values) == frames else None


def _edges(fx, source, frames, step):
    """Black entering along each edge: percent of black pixels in a band of each grey frame, with the effect against without it."""
    from .media import STATS_SIZE
    width, height = STATS_SIZE
    size, across, down = width * height, max(2, round(width * EDGE_BAND)), max(2, round(height * EDGE_BAND))

    def bands(data, index):
        frame = data[index * size:(index + 1) * size]
        rows = [frame[y * width:(y + 1) * width] for y in range(height)]
        parts = {"left": b"".join(row[:across] for row in rows), "right": b"".join(row[-across:] for row in rows),
                 "top": frame[:down * width], "bottom": frame[-down * width:]}
        return {side: 100 * part.translate(BLACK_TABLE).count(1) / len(part) for side, part in parts.items()}

    found = []
    for index in range(frames):
        mine, plain = bands(fx, index), bands(source, index)
        found += [{"frame": index * step, "side": side, "added_black_percent": round(mine[side] - plain[side], 1)}
                  for side in mine if mine[side] - plain[side] > EDGE_ADDED]
    return {"ok": not found, "found": found[:20], "found_total": len(found)}


def _outside(scores, windows, step):
    """Frames outside every effect's declared window (anchor - pre_frames .. anchor + post_frames) that differ from the source.
    `window` is information in effect.json, so this reports and refuses nothing; an effect without one declares no frame."""
    spans = [[anchor - window.get("pre_frames", 0), anchor + window.get("post_frames", 0)] for name, window, anchor in windows if window]
    changed = [{"frame": index * step, "psnr_db": round(score, 1)} for index, score in enumerate(scores)
               if score < UNCHANGED_DB and not any(low <= index * step <= high for low, high in spans)]
    return {"ok": not changed, "windows": spans, "no_window": [name for name, window, _ in windows if not window],
            "changed": changed[:20], "changed_total": len(changed)}


def _flicker(lumas):
    """Direction reversals of the mean luma between frames (counting changes of FLICKER_STEP levels or more) and the largest change."""
    deltas = [after - before for before, after in zip(lumas, lumas[1:])]
    steps = [delta for delta in deltas if abs(delta) >= FLICKER_STEP]
    return sum(1 for a, b in zip(steps, steps[1:]) if a * b < 0), round(max((abs(delta) for delta in deltas), default=0.0), 1)


def _beside(cache, beside, span, fps):
    """What showing `span` frames of another range next to the result needs. Its frames are counted at its own nominal rate,
    then timed at the source's: the same elapsed time lands side by side."""
    from .media import _need_video, info
    path = Path(beside["path"])
    meta = info(path, cache)
    video = _need_video(meta)
    if not video.get("fps") or video.get("variable_rate"):
        raise ToolError("beside needs a video with a constant frame rate; render it at a constant rate first")
    rate = Fraction(video.get("nominal_fps") or video["fps"]).limit_denominator(1001)
    first = round(beside["start"] * float(rate))
    if first / float(rate) + (span - 0.5) / fps > meta["duration"]:
        raise ToolError(f"beside: {span} frames from {beside['start']}s run past the end of {path.name} ({meta['duration']:.3f}s)")
    stat = path.stat()
    return {"path": path, "rate": rate, "first": first, "key": [str(path), stat.st_size, stat.st_mtime_ns, first],
            "seek": seek(first, rate, leads(meta)[0])}


def preview(cache, home, source, start, chain, frames=15, step=1, columns=5, tile_width=384, output="strip", beside=None, audio=False, roi=None):
    """`frames` frames from `start` with the chain applied, as one strip (every `step`-th frame) or, with output "clip", an H.264 clip
    of every frame; each measured against the same frames without the chain. Cached like the other media images.

    `beside` ({path, start}) shows another range next to the result (the source's own for the untouched picture); `audio` puts the
    source's first audio stream in a clip; `roi` lists regions (fractions of the frame) whose readability is measured.
    """
    from .media import STATS_SIZE, _cached, _key, _run, _size, _tool, _width
    clip, roi = output == "clip", roi or []
    if clip and (step != 1 or frames > MAX_CLIP_FRAMES):
        raise ToolError(f"A clip shows every frame (step 1), at most {MAX_CLIP_FRAMES}")
    span = (frames - 1) * step + 1   # every frame in between is rendered: the frame counter drives the animation
    facts = _range(cache, home, source, start, span, chain)
    first, fps, shader, rate, video = facts["first"], facts["fps"], facts["shader"], facts["rate"], facts["video"]
    windows = [(entry["effect"], load(entry["effect"], home)["window"], entry.get("anchor_frame", 0)) for entry in chain if entry["effect"] != LUT]
    other = _beside(cache, beside, span, fps) if beside else None
    with_audio = clip and audio and any(stream["type"] == "audio" for stream in facts["meta"]["streams"])
    columns = min(columns, frames)
    rows = math.ceil(frames / columns)
    # The display shape: a source with non-square pixels (160x90 shown 32:9) is not drawn at its stored shape.
    ratio = 1 / Fraction(video["dar"].replace(":", "/")) if video.get("dar") else (video.get("height") or 9) / (video.get("width") or 16)
    clip_width = min(CLIP_WIDTH, video.get("width") or CLIP_WIDTH) // 2 * 2

    def build(base):
        out = base.with_suffix(".mp4" if clip else ".jpg")
        files = {name: base.with_suffix(f".{name}") for name in ("fx.gray", "src.gray", "fxm.gray", "srcm.gray", "psnr.txt")}
        files.update({f"roi{index}.txt": base.with_suffix(f".roi{index}.txt") for index in range(len(roi))})
        # One hook per shader stage and one copy per LUT, named without their folder (FFmpeg runs in the cache).
        support, names = [], []
        for index, (kind, value) in enumerate(facts["stages"]):
            if kind == "shader":
                support.append(base.with_suffix(".hook" if index == 0 else f".{index}.hook"))
                support[-1].write_text(value, "utf-8", newline="\n")
            else:
                support.append(base.with_name(f"{base.name}.lut{index}.cube"))
                support[-1].write_bytes(value["data"])
            names.append(support[-1].name)
        pick = f"select='not(mod(n\\,{step}))'"
        small, measure = f"scale={EXPOSURE_TILE[0]}:{EXPOSURE_TILE[1]},format=gray", f"scale={STATS_SIZE[0]}:{STATS_SIZE[1]},format=gray"
        # By rank at the exact rate, in integer ticks: N*1/(60*TB) truncates on a 1/90000 time base, and hstack then doubled frames.
        stamp = f"settb={rate.denominator}/{rate.numerator},setpts=N"
        fx_out = ["shown", "fx", "fxm", *(f"fxr{index}" for index in range(len(roi)))]
        src_out = ["srcg0", "srcm", *(f"srcr{index}" for index in range(len(roi)))]
        # The shader is named without its folder (FFmpeg runs in the cache): a Windows path would need escaping inside a filter.
        parts = [f"[0:v]trim=end_frame={span},split[raw][plain]",
                 f"[raw]{chain_graph(facts['stages'], names, facts['matrix'], facts['full'], facts['tagged'])},{pick},split={len(fx_out)}" + "".join(f"[{label}]" for label in fx_out),
                 f"[plain]{pick},split={len(src_out)}" + "".join(f"[{label}]" for label in src_out)]
        height = _even((tile_width if not clip else clip_width) * ratio)
        if other:
            parts.append(f"[1:v]settb={other['rate'].denominator}/{other['rate'].numerator},setpts=N,fps={rate.numerator}/{rate.denominator},"
                         f"trim=end_frame={span},{pick},{stamp},format=yuv420p,scale='round({height}*dar/2)*2':{height},setsar=1[right]")
            left = f"[shown]{stamp},scale={tile_width if not clip else clip_width}:{height},setsar=1[left];[left][right]hstack"
        else:
            left = f"[shown]{stamp},scale={clip_width}:-2" if clip else f"[shown]{_width(tile_width)}"
        parts.append(left + ("[view]" if clip else f",tile={columns}x{rows}[view]"))
        # Small grey copies of the same frames with and without the effect: exposure and flicker at 64x36, edges and the frames
        # the effect leaves alone at 320x180, and each region cropped at full size.
        parts += [f"[fx]{small}[fxg]", f"[srcg0]{small}[srcg]", f"[fxm]{measure}[fxm1]", f"[srcm]{measure},split[srcm1][srcm2]",
                  f"[fxm1][srcm1]psnr=stats_file={files['psnr.txt'].name}[fxm2]"]
        for index, region in enumerate(roi):
            crop = (f"crop=iw*{_float(region['width'])}:ih*{_float(region['height'])}:iw*{_float(region['x'])}:ih*{_float(region['y'])},"
                    f"scale={ROI_SIZE[0]}:{ROI_SIZE[1]},format=gray")
            parts += [f"[fxr{index}]{crop}[ra{index}]", f"[srcr{index}]{crop}[rb{index}]",
                      f"[ra{index}][rb{index}]ssim=stats_file={files[f'roi{index}.txt'].name}[ro{index}]"]
        inputs = [*facts["seek"], "-i", str(source), *([*other["seek"], "-i", str(other["path"])] if other else [])]
        # passthrough: one raw picture per frame (the default rate conversion repeated a frame of an 8-frame range: measured).
        measures = [part for label, name in (("fxg", "fx.gray"), ("srcg", "src.gray"), ("fxm2", "fxm.gray"), ("srcm2", "srcm.gray"))
                    for part in ("-map", f"[{label}]", "-fps_mode", "passthrough", "-f", "rawvideo", files[name].name)]
        for index in range(len(roi)):
            measures += ["-map", f"[ro{index}]", "-f", "null", "-"]
        warnings = []
        if clip and audio and not with_audio:
            warnings.append("The source has no audio stream; the clip is silent.")
        clock, used = time.monotonic(), None
        try:
            if clip:
                needed = frames * (2 * (EXPOSURE_TILE[0] * EXPOSURE_TILE[1] + STATS_SIZE[0] * STATS_SIZE[1]) + 2 * clip_width * height)
                free = shutil.disk_usage(cache).free
                if free < 2 * needed:
                    raise ToolError(f"Not enough free space for the preview clip in {cache}: about {2 * needed / 1e6:.0f} MB needed, {free / 1e6:.0f} MB free")
                colour, _ = _probe(source)
                tags = [part for field, value in colour.items() for part in (COLOUR_OPTIONS[field], value)]
                # The sound keeps its place against the picture, a later start included.
                sound = (["-map", "0:a:0", *sound_filter(sound_offset(first, rate, facts["lead"])), "-c:a", "aac", "-b:a", "160k"]
                         if with_audio else ["-an"])
                errors = []
                for encoder, options in CLIP_ENCODERS:
                    try:
                        done = _run([_tool("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error", "-y", *inputs, "-filter_complex", ";".join(parts),
                                     "-map", "[view]", *sound, "-c:v", encoder, *options, "-pix_fmt", "yuv420p", "-fps_mode", "cfr",
                                     "-r", f"{rate.numerator}/{rate.denominator}", "-t", f"{frames / fps:.6f}", *tags, "-movflags", "+faststart",
                                     str(out), *measures], 300, cwd=cache)
                    except ToolError as error:
                        errors.append(f"{encoder}: {error}")
                        out.unlink(missing_ok=True)
                        continue
                    used = encoder
                    break
                if used is None:
                    raise ToolError("No encoder worked: " + " | ".join(errors))
                if used != CLIP_ENCODERS[0][0]:
                    warnings.append(f"Encoded on the processor ({used}): {errors[0][:200]}")
            else:
                done = _run([_tool("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error", "-y", *inputs, "-an",
                             "-filter_complex", ";".join(parts), "-map", "[view]", "-frames:v", "1", "-q:v", "4", str(out), *measures], 300, cwd=cache)
            problem = shader_error(done.stderr.decode("utf-8", "replace"))
            if problem:
                raise ToolError(problem)
            if not out.is_file():
                raise ToolError("No frame was produced in that range")
            if clip and _probe(out, count=True)[1] != frames:
                raise ToolError(f"The preview clip does not hold {frames} frames; the source's timestamps are not regular enough")
            found = {name: path.read_bytes() for name, path in files.items() if name.endswith(".gray") and path.is_file()}
            measured = {}
            small_size, measure_size = EXPOSURE_TILE[0] * EXPOSURE_TILE[1], STATS_SIZE[0] * STATS_SIZE[1]
            if len(found.get("fx.gray", b"")) == len(found.get("src.gray", b"")) == frames * small_size:
                measured.update(_exposure(found["fx.gray"], found["src.gray"], 1, frames, step))   # one frame after another: one column
                lumas = [[sum(data[index * small_size:(index + 1) * small_size]) / small_size for index in range(frames)]
                         for data in (found["fx.gray"], found["src.gray"])]
                reversals, jump = _flicker(lumas[0])
                source_reversals, source_jump = _flicker(lumas[1])
                measured["observations"] = {"flicker": {"reversals": reversals, "largest_change": jump, "source_reversals": source_reversals,
                                                        "source_largest_change": source_jump}}
            checks = {}
            if len(found.get("fxm.gray", b"")) == len(found.get("srcm.gray", b"")) == frames * measure_size:
                checks["edges"] = _edges(found["fxm.gray"], found["srcm.gray"], frames, step)
            scores = _scores(files["psnr.txt"], frames)
            if scores is not None:
                checks["outside_window"] = _outside(scores, windows, step)
            regions = []
            for index, region in enumerate(roi):
                values = _scores(files[f"roi{index}.txt"], frames)
                if values is not None:
                    low = min(range(frames), key=values.__getitem__)
                    regions.append({**region, "ssim_min": round(values[low], 4), "frame": low * step, "ssim_mean": round(sum(values) / frames, 4)})
            if regions:
                measured.setdefault("observations", {})["roi"] = regions
            measured["checks"] = checks
            warnings = measured.pop("warnings", []) + warnings
            edges, outside = checks.get("edges"), checks.get("outside_window")
            if edges and not edges["ok"]:
                first_found = edges["found"][0]
                warnings.append(f"Black enters at the edges on {edges['found_total']} frame side(s), first frame {first_found['frame']} "
                                f"({first_found['side']}, +{first_found['added_black_percent']} points): mirror coordinates outside the picture")
            if outside and not outside["ok"]:
                warnings.append(f"{outside['changed_total']} frame(s) outside the effects' declared windows differ from the source, first frame "
                                f"{outside['changed'][0]['frame']} ({outside['changed'][0]['psnr_db']} dB)")
            if not checks:
                warnings.append("The picture measurements could not be read; checks are missing.")
        finally:
            for path in [*files.values(), *support]:
                path.unlink(missing_ok=True)
        width, height = _size(out)
        result = {"kind": "video" if clip else "image", "path": str(out), "width": width, "height": height, "bytes": out.stat().st_size,
                  "source": str(source), "start": round(first / fps, 6), "start_frame": first, "fps": round(fps, 3), "frames": frames}
        if clip:
            result.update(duration=round(frames / fps, 6), audio=with_audio, encoder=used)
        else:
            result.update(step=step, columns=columns, rows=rows)
        if other:
            result["beside"] = {"path": str(other["path"]), "start": round(other["first"] / float(other["rate"]), 6), "start_frame": other["first"],
                                "fps": round(float(other["rate"]), 3)}
        result.update(seconds=round(time.monotonic() - clock, 2), chain=facts["chain"])
        if not clip:
            result["order"] = "left to right, top to bottom" + ("; in each tile the result, then beside" if other else "")
        return {**result, **measured, "warnings": warnings,
                "notes": "Frames are samples to look at. An effect is accepted by the user, not by this tool."}
    signature = hashlib.sha256(shader.encode("utf-8")).hexdigest()
    return _cached(cache, _key(source, "fx_preview", first=first, frames=frames, step=step, columns=columns, tile_width=tile_width, shader=signature,
                               measures=2, seek=2, output=output, beside=other and other["key"], audio=clip and audio, roi=roi,
                               **({"sync": 2} if with_audio else {})), build)   # sync=2: a later sound keeps its delay


def preview_variants(cache, home, source, start, chain, variants, **options):
    """2 to 4 settings of the chain's last item, one strip row each: every row is a preview of its own (cached, with its checks,
    observations, exposure and warnings), stacked top to bottom with its setting written in the row's corner. A variant's level
    or params replace the last item's (the other keys stay); the rest of the chain is shared context. Strips only."""
    from .media import FONT, _cached, _drawtext, _key, _run, _size, _tool
    if not isinstance(variants, list) or not 2 <= len(variants) <= MAX_VARIANTS:
        raise ToolError(f"variants takes 2 to {MAX_VARIANTS} settings")
    if options.get("output") == "clip":
        raise ToolError("variants is for strips: a clip shows one setting")
    if chain[-1]["effect"] == LUT:
        raise ToolError("variants change the level and params of the last chain item, and that item is lut")
    for index, variant in enumerate(variants):
        if not isinstance(variant, dict) or variant.keys() - VARIANT_KEYS:
            raise ToolError(f"variants[{index}] has unexpected fields: only level and params")
        if not variant:
            raise ToolError(f"variants[{index}] changes nothing: give a level or params")
    rows = [preview(cache, home, source, start, [*chain[:-1], {**chain[-1], **variant}], **options) for variant in variants]
    labels = [f"{index + 1}  {json.dumps(variant, sort_keys=True)}" for index, variant in enumerate(variants)]
    width, height = rows[0]["width"], rows[0]["height"]
    if any((row["width"], row["height"]) != (width, height) for row in rows):
        raise ToolError("variants rows differ in size; use the same options for every row")

    def build(base):
        out = base.with_suffix(".jpg")
        command, support, graph = [_tool("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error", "-y"], [], []
        for index, row in enumerate(rows):
            command += ["-i", row["path"]]
            text = ""
            if FONT.is_file():   # the label is read from a file with expansion off, so no character is interpreted
                label = base.with_name(f"{base.name}.label{index}.txt")
                label.write_text(labels[index], "utf-8")
                support.append(label)
                text = _drawtext(f"textfile='{label.name}':expansion=none")
            graph.append(f"[{index}:v]null{text}[r{index}]")
        graph.append("".join(f"[r{index}]" for index in range(len(rows))) + f"vstack=inputs={len(rows)}[v]")
        try:
            _run([*command, "-filter_complex", ";".join(graph), "-map", "[v]", "-frames:v", "1", "-q:v", "4", str(out)], 300, cwd=cache)
        finally:
            for path in support:
                path.unlink(missing_ok=True)
        stacked_width, stacked_height = _size(out)
        warnings = [f"variant {index + 1}: {warning}" for index, row in enumerate(rows) for warning in row.get("warnings", [])]
        if not FONT.is_file():
            warnings.append("No label font was found: the rows are in the order given.")
        first = rows[0]
        return {"kind": "image", "path": str(out), "width": stacked_width, "height": stacked_height, "bytes": out.stat().st_size,
                "source": str(source), "start": first["start"], "start_frame": first["start_frame"], "fps": first["fps"], "frames": first["frames"],
                "step": first.get("step", 1), "rows": len(rows), "labels_burned": FONT.is_file(), "order": "top to bottom, in the order of variants",
                "variants": [{"setting": variant, **{key: row[key] for key in ("checks", "observations", "exposure", "warnings") if key in row},
                              "chain": row["chain"]} for variant, row in zip(variants, rows)],
                "warnings": warnings,
                "notes": "Frames are samples to look at. An effect is accepted by the user, not by this tool."}
    # Each row's file is named by its own key, which holds its chain and shader: a changed effect or LUT changes the strip.
    key = _key(source, "fx_variants", start_frame=rows[0]["start_frame"], children=[Path(row["path"]).stem for row in rows], labels=labels)
    return _cached(cache, key, build)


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


def _source_warnings(video, colour):
    """What a clip cannot keep from this source: its pixel format, an HDR transfer, an alpha channel."""
    warnings = []
    pix_fmt = video.get("pix_fmt") or ""
    if pix_fmt not in ("yuv420p", "yuvj420p"):   # yuvj420p is yuv420p with the full range, which the tags carry
        warnings.append(f"The source is {pix_fmt or 'of an unknown pixel format'}; the clip is 8-bit 4:2:0 (yuv420p).")
    if colour.get("color_transfer") in ("smpte2084", "arib-std-b67"):   # PQ and HLG
        warnings.append(f"The source's transfer is {colour['color_transfer']} (HDR): the clip carries the same tags, but its pixels went through "
                        "an 8-bit path without tone mapping; check it before use.")
    if pix_fmt.startswith(("yuva", "rgba", "bgra", "argb", "abgr", "gbrap", "ya")):
        warnings.append(f"The source has an alpha channel ({pix_fmt}); the clip has none.")
    return warnings


def plan_bake(cache, home, item, output_dir):
    """Everything about one bake that can be refused before any work, and the name of the clip it writes.

    The name carries a key of the source file (path, size, date), the range, the shader text with its values and the FFmpeg
    version: the same request names the same clip, so a clip that exists is the result and is not rendered again.
    """
    source, frames = Path(item["source"]), item["frames"]
    facts = _range(cache, home, source, item["start"], frames, item["chain"])
    stat, video = source.stat(), facts["video"]
    # "seek=2" only for a file whose start is not 0: its earlier bakes showed later frames; every other bake keeps its name.
    key = hashlib.sha256(json.dumps([ENGINE, str(source), stat.st_size, stat.st_mtime_ns, facts["first"], frames, facts["shader"],
                                     facts["meta"].get("source"), *(["seek=2"] if facts["shifted"] else [])]).encode("utf-8")).hexdigest()
    needed = 2 * frames * (video.get("width") or 1920) * (video.get("height") or 1080)   # twice a generous byte per pixel per frame
    free = shutil.disk_usage(output_dir if output_dir.is_dir() else output_dir.parent).free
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
            # The same pixels: the receipt stays as written, and the reply adds what is known now about the source and was not
            # warned of then (a receipt from before the HDR and alpha warnings). Warnings of that run (the encoder) are kept.
            past = stored.get("warnings") if isinstance(stored.get("warnings"), list) else []
            current = _source_warnings(plan["video"], _probe(source)[0])
            return {**stored, "warnings": past + [warning for warning in current if warning not in past], "cache_hit": True}
        raise ToolError(f"{output} exists without the receipt of this bake; it was not replaced. Move it away or use another output_dir.")
    token = uuid.uuid4().hex
    staged = output.with_name(f".{output.stem}.{token}.cutbridge-fx.mp4")
    colour, _ = _probe(source)
    warnings = _source_warnings(plan["video"], colour)
    support, names = [], []   # the hook of each shader stage and the copy of each LUT, in output_dir, named without their folder
    try:
        for index, (kind, value) in enumerate(plan["stages"]):   # staging names storage.LEFTOVER knows, should a crash leave them
            prefix = f".{index}" if index else ""
            if kind == "shader":
                support.append(output_dir / f"{prefix}.{token}.cutbridge-fx.hook")
                support[-1].write_text(value, "utf-8", newline="\n")
            else:
                support.append(output_dir / f"{prefix}.{token}.cutbridge-fx.cube")
                support[-1].write_bytes(value["data"])
            names.append(support[-1].name)
        # The shader is named without its folder (FFmpeg runs in output_dir), as in preview. Colour tags are the source's own,
        # and none when it has none, so an editor reads the clip exactly as it reads its source. Frames are stamped by their
        # rank at the exact rate: a recording's own timestamps are whole milliseconds (16, 17, 17 ms at 60 fps: measured).
        rate = plan["rate"]
        graph = (f"trim=end_frame={frames},{chain_graph(plan['stages'], names, plan['matrix'], plan['full'], plan['tagged'])},"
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
        for path in support:
            path.unlink(missing_ok=True)
    return {**receipt, "cache_hit": False}


def call(cache, home, arguments):
    if "chain" not in arguments:
        return catalog(home)
    options = {key: arguments[key] for key in ("frames", "step", "columns", "tile_width", "output", "beside", "audio", "roi") if key in arguments}
    if "variants" in arguments:
        return preview_variants(cache, home, Path(arguments["source"]), arguments["start"], arguments["chain"], arguments["variants"], **options)
    return preview(cache, home, Path(arguments["source"]), arguments["start"], arguments["chain"], **options)
