"""Stress run of the media index (1.5.0, lot M10) on generated media: cold, warm, one changed file, a stopped analysis and its resume.

python -X utf8 scripts/stress-index.py [--sources N] [--seconds S] [--audio-only] [--resume-sources K] [--cancel-seconds C] [--json PATH] [--keep]

Defaults (6 sources of 20 s, picture and sound) finish in about two minutes on a laptop-class machine. Each measured phase runs in a
fresh Python process, so its peak memory is that phase's own. The media is made here with FFmpeg (test pictures and tones, or tones
only with --audio-only, which is how a long file is made cheaply); no personal media is read. Every action this run calls is local:
scan, analyze, sources, status and costs. None sends media to a model, so the bytes transferred to a model are 0 by construction and
printed as such. The reported wall times include the child's Python start-up; work_seconds is the index call alone.

Phases beyond the cold, warm, changed and stopped runs (1.5.0): the resumed analysis runs with two readers asking status and sources
at the same time (their errors and worst latency are reported); the resumed result is compared with a clean run of the same files
(units and observations, by digest); and an analysis of one long picture file is cancelled a second after its decode starts, the
reply being the time from the cancel request to the end of the job. A full disk is not simulated: the index has no size limit to hit.
"""

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")


def make_media(folder, count, seconds, audio_only, offset=0):
    """Files whose bytes differ (a tone of their own, an offset from 300 Hz): identical bytes would be one source."""
    paths = []
    for number in range(offset, offset + count):
        if audio_only:
            name = folder / f"tone_{number:04d}.wav"
            command = [FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", f"sine=frequency={300 + number}:duration={seconds}:sample_rate=8000",
                       "-c:a", "pcm_s16le", str(name)]
        else:
            name = folder / f"take_{number:04d}.mp4"
            command = [FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=size=320x180:rate=25:duration={seconds}",
                       "-f", "lavfi", "-i", f"sine=frequency={300 + number}:duration={seconds}:sample_rate=8000", "-map", "0:v", "-map", "1:a",
                       "-c:v", "mpeg4", "-q:v", "6", "-c:a", "pcm_s16le", "-shortest", str(name)]
        subprocess.run(command, check=True, timeout=1800)
        paths.append(name)
    return paths


def digest_of(index, workspace, bridge):
    """Units and observations of a workspace as counts and one digest: equal digests mean equal measures (ids are content based)."""
    from cutbridge.direction import Workspace
    with index.open_index(Workspace(Path(workspace), bridge.home)) as idx:
        current = {item["id"] for item in idx.sources("current")}
        rows = sorted((o["kind"], o["start"], o["end"], o["stream"], index._json(o["value"]), o["origin"], o["recipe"])
                      for o in idx.observations() if o["source"] in current)
        units = sum(1 for (sid,) in idx.conn.execute("SELECT source_id FROM units") if sid in current)
        stale = idx.conn.execute("SELECT COUNT(*) FROM units").fetchone()[0] - units
    # Units of a changed source stay until purge (they are no longer current): counted apart, not compared.
    return {"units": units, "observations": len(rows), "stale_units": stale, "digest": hashlib.sha256(index._json(rows).encode("utf-8")).hexdigest()}


def read_loop(bridge, spec):
    """Asks status and sources of the workspace until the flag file appears or `seconds` pass. Refusals are counted and named, never hidden."""
    latencies, errors, calls = [], [], 0
    end = time.monotonic() + spec["seconds"]
    while time.monotonic() < end and not Path(spec["until"]).exists():
        started = time.perf_counter()
        try:
            bridge.call("cutbridge_index", {"action": "status", "workspace": spec["workspace"], "request": {}})
            bridge.call("cutbridge_index", {"action": "sources", "workspace": spec["workspace"], "request": {}, "limit": 50})
            calls += 1
        except Exception as error:   # a reader refused by the index (busy, unavailable) is counted with its reason
            errors.append(f"{type(error).__name__}: {str(error)[:120]}")
        latencies.append(time.perf_counter() - started)
        time.sleep(0.1)
    return {"calls": calls, "errors": len(errors), "error_examples": sorted(set(errors))[:3],
            "max_latency_seconds": round(max(latencies), 3) if latencies else None,
            "mean_latency_seconds": round(sum(latencies) / len(latencies), 3) if latencies else None}


def cancel_in_decode(index, bridge, spec):
    """Starts a background analysis, asks for a cancel `after` seconds into its first decode, and times the end of the job."""
    from cutbridge.schemas import ToolError
    job =bridge.call("cutbridge_index", {"action": "analyze", "workspace": spec["workspace"], "request": {**spec["request"], "background": True}})["job_id"]
    deadline = time.monotonic() + 1800
    while (bridge.job_status(job).get("progress") or {}).get("stage") != "decode":
        if time.monotonic() > deadline:
            raise SystemExit("the decode never started")
        time.sleep(0.05)
    time.sleep(spec["after"])
    asked = time.perf_counter()
    try:
        bridge.cancel_analysis(job)
    except ToolError as error:   # the decode ended before the cancel: named in the report, not a failure of the run
        refused = str(error)
    else:
        refused = None
    final = bridge.wait(job, 1800, 0.05)
    latency = time.perf_counter() - asked
    result = bridge.job_status(job).get("result") or {}
    return {"latency_seconds": round(latency, 3), "state": final.get("state"), "cancelled": final.get("cancelled"), "refused": refused,
            "units_completed": result.get("units_completed"), "stopped": result.get("stopped")}


def child(spec):
    """One measured step in this fresh process: prints one JSON line with its work time, this process's peak memory and its reply."""
    sys.path.insert(0, str(ROOT))
    from cutbridge import index
    from cutbridge.bridge import Bridge
    bridge = Bridge(Path(spec["home"]))
    started = time.perf_counter()
    mode = spec.get("mode", "action")
    if mode == "digest":
        payload = digest_of(index, spec["workspace"], bridge)
    elif mode == "reader":
        payload = read_loop(bridge, spec)
    elif mode == "cancel":
        payload = cancel_in_decode(index, bridge, spec)
    else:
        reply = bridge.call("cutbridge_index", {"action": spec["action"], "workspace": spec["workspace"], "request": spec["request"]})
        keep = ("complete", "listed", "new", "aliases", "changed", "cache_hits", "hashed", "missing", "sources", "units_completed", "units_reused",
                "stopped", "failed", "refused", "not_analysed", "generation", "bytes", "observations", "units_removed", "observations_removed")
        payload = {key: reply[key] for key in keep if key in reply}
    work = time.perf_counter() - started
    print(json.dumps({"work_seconds": round(work, 3), "peak_rss_bytes": index._peak_rss(), "reply": payload}))


def spawn(spec, cache):
    env = {**os.environ, "CUTBRIDGE_MEDIA_TRANSFER": "none", "CUTBRIDGE_CACHE_DIR": str(cache), "PYTHONUTF8": "1"}
    return subprocess.Popen([sys.executable, "-X", "utf8", str(Path(__file__).resolve()), "--child", json.dumps(spec)],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", env=env)


def collect(proc, name):
    out, err = proc.communicate(timeout=7200)
    if proc.returncode:
        raise SystemExit(f"phase {name} failed:\n{err[-4000:]}")
    return json.loads(out.strip().splitlines()[-1])


def run_phase(results, name, home, workspace, cache, action, request, mode="action", **extra):
    spec = {"home": str(home), "workspace": str(workspace), "action": action, "request": request, "mode": mode, **extra}
    started = time.perf_counter()
    data = collect(spawn(spec, cache), name)
    wall = time.perf_counter() - started
    results.append({"phase": name, "action": action, "mode": mode, "wall_seconds": round(wall, 2), "work_seconds": data["work_seconds"],
                    "peak_rss_mb": round(data["peak_rss_bytes"] / 2**20, 1), "reply": data["reply"]})
    return data["reply"]


def run_with_readers(results, name, home, workspace, cache, action, request, readers):
    """The work phase in one process while `readers` processes ask the same index for status and sources until it ends."""
    flag = workspace.parent / f"{name}.done"
    started = time.perf_counter()
    work = spawn({"home": str(home), "workspace": str(workspace), "action": action, "request": request, "mode": "action"}, cache)
    watchers = [spawn({"home": str(home), "workspace": str(workspace), "mode": "reader", "seconds": 1800, "until": str(flag)}, cache)
                for _ in range(readers)]
    try:
        data = collect(work, name)
    finally:
        flag.touch()
    reader_data = [collect(watcher, f"{name} reader") for watcher in watchers]
    wall = time.perf_counter() - started
    results.append({"phase": name, "action": action, "mode": "action with readers", "wall_seconds": round(wall, 2),
                    "work_seconds": data["work_seconds"], "peak_rss_mb": round(data["peak_rss_bytes"] / 2**20, 1), "reply": data["reply"],
                    "readers": [item["reply"] for item in reader_data]})
    return data["reply"]


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--child", help=argparse.SUPPRESS)
    parser.add_argument("--sources", type=int, default=6, help="files in the cold run (default 6)")
    parser.add_argument("--seconds", type=float, default=20.0, help="length of each file in seconds (default 20)")
    parser.add_argument("--audio-only", action="store_true", help="tone files without pictures: cheap long or many files")
    parser.add_argument("--resume-sources", type=int, default=3, help="new files added for the stop and resume phases (default 3)")
    parser.add_argument("--cancel-seconds", type=float, default=120.0, help="length of the long picture file for the cancel phase (default 120)")
    parser.add_argument("--json", help="also write the result to this file")
    parser.add_argument("--keep", action="store_true", help="keep the generated folder (printed) instead of deleting it")
    args = parser.parse_args()
    if args.child:
        child(json.loads(args.child))
        return
    if not (FFMPEG and FFPROBE):
        raise SystemExit("FFmpeg and ffprobe are needed on the PATH")
    workdir = Path(tempfile.mkdtemp(prefix="cb-stress-"))
    media, home, cache = workdir / "media", workdir / "bridge", workdir / "cache"
    media.mkdir()
    workspace = workdir / "edit" / "direction"
    workspace.mkdir(parents=True)
    sys.path.insert(0, str(ROOT))
    from cutbridge.bridge import Bridge
    Bridge(home).call("cutbridge_direction", {"action": "init", "workspace": str(workspace)})
    generated = time.perf_counter()
    files = make_media(media, args.sources, args.seconds, args.audio_only)
    make_seconds = round(time.perf_counter() - generated, 2)
    levels = {"levels": ["signal"], "kinds": ["picture", "sound"]}
    results = []
    scan = {"roots": [str(media)]}
    run_phase(results, "scan_cold", home, workspace, cache, "scan", scan)
    cold = run_phase(results, "analyze_cold", home, workspace, cache, "analyze", levels)
    run_phase(results, "scan_warm", home, workspace, cache, "scan", scan)
    warm = run_phase(results, "analyze_warm", home, workspace, cache, "analyze", levels)
    # One changed file: the same length, new bytes, a new modification time.
    replacement = make_media(workdir, 1, args.seconds, args.audio_only, offset=args.sources + 1000)[0]
    os.replace(replacement, files[0])
    run_phase(results, "scan_changed", home, workspace, cache, "scan", scan)
    changed = run_phase(results, "analyze_changed", home, workspace, cache, "analyze", levels)
    # Superseded units stay until purge (by design): the stale count shows them, purge removes them, and none is left.
    stale_before = run_phase(results, "digest_before_purge", home, workspace, cache, "digest", {}, mode="digest")
    purged = run_phase(results, "purge_changed", home, workspace, cache, "purge", {"confirm": True})
    stale_after = run_phase(results, "digest_after_purge", home, workspace, cache, "digest", {}, mode="digest")
    # A stopped analysis: the deadline ends the run between units; the resume reads the completed units and measures the rest.
    extra = make_media(media, args.resume_sources, args.seconds, args.audio_only, offset=args.sources)
    run_phase(results, "scan_resume", home, workspace, cache, "scan", scan)
    stopped = run_phase(results, "analyze_stopped", home, workspace, cache, "analyze", {**levels, "max_seconds": 1})
    resumed = run_with_readers(results, "analyze_resume", home, workspace, cache, "analyze", levels, readers=2)
    status = run_phase(results, "status", home, workspace, cache, "status", {})
    resumed_digest = run_phase(results, "digest_resumed", home, workspace, cache, "digest", {}, mode="digest")
    # A clean run of the same files in its own folder: the resumed measures must equal it, observation for observation.
    clean = workdir / "edit-clean" / "direction"
    clean.mkdir(parents=True)
    Bridge(home).call("cutbridge_direction", {"action": "init", "workspace": str(clean)})
    run_phase(results, "scan_clean", home, clean, cache, "scan", scan)
    run_phase(results, "analyze_clean", home, clean, cache, "analyze", levels)
    clean_digest = run_phase(results, "digest_clean", home, clean, cache, "digest", {}, mode="digest")
    # A cancel inside one long picture decode: its own folder and one long file (picture decodes are the interruptible kind).
    long_media, long_ws = workdir / "long-media", workdir / "edit-cancel" / "direction"
    long_media.mkdir()
    long_ws.mkdir(parents=True)
    make_media(long_media, 1, args.cancel_seconds, False)
    Bridge(home).call("cutbridge_direction", {"action": "init", "workspace": str(long_ws)})
    run_phase(results, "scan_long", home, long_ws, cache, "scan", {"roots": [str(long_media)]})
    cancelled = run_phase(results, "cancel_in_decode", home, long_ws, cache, "analyze", {"levels": ["signal"], "kinds": ["picture"]},
                          mode="cancel", after=1.0)
    report = {"machine": {"platform": platform.platform(), "cpus": os.cpu_count()}, "media": {"files": len(files) + len(extra),
              "seconds_each": args.seconds, "audio_only": args.audio_only, "generated_seconds": make_seconds},
              "model_bytes": 0, "model_bytes_note": "no action of this run sends media to a model (scan, analyze, sources, status only)",
              "cold": {"units_completed": cold.get("units_completed"), "complete": cold.get("complete")},
              "warm": {"units_completed": warm.get("units_completed"), "units_reused": warm.get("units_reused"), "complete": warm.get("complete")},
              "changed": {"units_completed": changed.get("units_completed"), "units_reused": changed.get("units_reused"),
                          "complete": changed.get("complete")},
              "purge": {"sources": purged.get("sources"), "units_removed": purged.get("units_removed"), "stale_before": stale_before["stale_units"],
                        "stale_after": stale_after["stale_units"]},
              "stopped": {"stopped": stopped.get("stopped"), "units_completed": stopped.get("units_completed"),
                          "units_reused": stopped.get("units_reused")},
              "resumed": {"units_completed": resumed.get("units_completed"), "units_reused": resumed.get("units_reused"),
                          "complete": resumed.get("complete")},
              "resume_equals_clean": {"equal": resumed_digest["digest"] == clean_digest["digest"] and resumed_digest["units"] == clean_digest["units"],
                                      "resumed": {key: resumed_digest[key] for key in ("units", "observations")},
                                      "clean": {key: clean_digest[key] for key in ("units", "observations")}},
              "cancel_in_decode": cancelled, "readers": [row["readers"] for row in results if "readers" in row],
              "full_disk": "not simulated: the index has no size limit or quota to reach", "phases": results}
    report["index_bytes"] = status.get("bytes")
    width = max(len(row["phase"]) for row in results)
    for row in results:   # the table goes to stderr; stdout carries the one JSON report
        print(f"{row['phase']:<{width}}  wall {row['wall_seconds']:8.2f} s  work {row['work_seconds']:8.2f} s  "
              f"peak {row['peak_rss_mb']:7.1f} MB  {json.dumps(row['reply'], sort_keys=True)}", file=sys.stderr)
    print(json.dumps(report, ensure_ascii=False))
    if args.json:
        Path(args.json).write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    if args.keep:
        print(f"kept: {workdir}", file=sys.stderr)
    else:
        shutil.rmtree(workdir, ignore_errors=True)


if __name__ == "__main__":
    main()
