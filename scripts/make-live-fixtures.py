"""Create the small media files used by the live VEGAS checks (docs/verification.md).

    python scripts/make-live-fixtures.py [--out FOLDER] [--long-seconds N]

Needs FFmpeg and FFprobe on PATH. Writes only under the output folder
(default work/live-fixtures, which git ignores). Never touches VEGAS. Files:

  clip_a.mp4, clip_b.mp4      5 s, 1280x720, 30 fps, H.264 + AAC (tone)
  clip_1080p60.mp4            10 s, 1920x1080, 59.94 fps
  dual_audio.mp4              two audio streams: silent first, loud second
  vfr.mp4                     variable frame rate (a gap in the timestamps)
  long_clip.mp4               a long, light file (default 600 s, 640x360)
  black_flash.mp4             60 fps, one fully black frame at 2 s
  truncated.mp4               a render cut off at 40 % of its bytes (index kept at the front, so it still opens)
  png_in_mov.mov              PNG in MOV with alpha: a format that must be refused before import
  still.png                   a 1920x1080 still
  existing_render.mp4         a file to overwrite in the render-cancel checks
  readonly_render.mp4         read-only copy for the "render onto a read-only file" check
  probe100/clip_000..099.mp4  100 tiny files for the probe_media check
  fixtures.json               sizes and SHA-256 of every file
"""
import argparse
import hashlib
import json
import pathlib
import shutil
import stat
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent


def run(*args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True)


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", default=str(ROOT / "work" / "live-fixtures"))
    parser.add_argument("--long-seconds", type=int, default=600)
    options = parser.parse_args()
    for tool in ("ffmpeg", "ffprobe"):
        if shutil.which(tool) is None:
            sys.exit(f"{tool} was not found on PATH. Install FFmpeg first (nothing is installed by this script).")
    out = pathlib.Path(options.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    video = ["-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p"]
    audio = ["-c:a", "aac", "-b:a", "128k"]

    for name, freq in (("clip_a.mp4", 440), ("clip_b.mp4", 660)):
        run("-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30", "-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate=48000",
            "-t", "5", *video, *audio, "-shortest", str(out / name))
    run("-f", "lavfi", "-i", "testsrc2=size=1920x1080:rate=60000/1001", "-f", "lavfi", "-i", "sine=frequency=330:sample_rate=48000",
        "-t", "10", *video, *audio, "-shortest", "-movflags", "+faststart", str(out / "clip_1080p60.mp4"))
    run("-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
        "-f", "lavfi", "-i", "sine=frequency=880:sample_rate=48000", "-t", "6", "-map", "0:v", "-map", "1:a", "-map", "2:a",
        *video, *audio, str(out / "dual_audio.mp4"))
    # Variable frame rate: 3 s at 30 fps, then 3 s keeping one frame in three (timestamps are kept, so there are gaps).
    run("-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30", "-t", "6", "-vf", "select='lt(t,3)+not(mod(n,3))'",
        *video, "-fps_mode", "vfr", "-an", str(out / "vfr.mp4"))
    run("-f", "lavfi", "-i", "testsrc2=size=640x360:rate=10", "-f", "lavfi", "-i", "sine=frequency=220:sample_rate=32000",
        "-t", str(options.long_seconds), "-c:v", "libx264", "-preset", "ultrafast", "-crf", "35", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "48k", "-shortest", str(out / "long_clip.mp4"))
    run("-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=60", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000", "-t", "4",
        "-vf", "drawbox=x=0:y=0:w=iw:h=ih:color=black:t=fill:enable='between(n,120,120)'", *video, *audio, "-shortest",
        str(out / "black_flash.mp4"))
    whole = out / "clip_1080p60.mp4"
    data = whole.read_bytes()
    (out / "truncated.mp4").write_bytes(data[: int(len(data) * 0.4)])
    run("-f", "lavfi", "-i", "color=c=red@0.6:s=640x360:r=30,format=rgba", "-t", "2", "-c:v", "png", str(out / "png_in_mov.mov"))
    run("-f", "lavfi", "-i", "testsrc2=size=1920x1080:rate=1", "-frames:v", "1", str(out / "still.png"))
    shutil.copyfile(out / "clip_a.mp4", out / "existing_render.mp4")
    readonly = out / "readonly_render.mp4"
    if readonly.exists():
        readonly.chmod(stat.S_IWRITE | stat.S_IREAD)
    shutil.copyfile(out / "clip_b.mp4", readonly)
    readonly.chmod(stat.S_IREAD)
    probe = out / "probe100"
    probe.mkdir(exist_ok=True)
    run("-f", "lavfi", "-i", "testsrc2=size=160x90:rate=10", "-f", "lavfi", "-i", "sine=frequency=500:sample_rate=16000", "-t", "1",
        *video, "-c:a", "aac", "-b:a", "24k", "-shortest", str(probe / "clip_000.mp4"))
    for index in range(1, 100):
        shutil.copyfile(probe / "clip_000.mp4", probe / f"clip_{index:03d}.mp4")

    manifest = {}
    for path in sorted(out.rglob("*")):
        if path.is_file() and path.name != "fixtures.json":
            manifest[path.relative_to(out).as_posix()] = {"bytes": path.stat().st_size, "sha256": sha256(path)}
    (out / "fixtures.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    total = sum(item["bytes"] for item in manifest.values())
    print(f"{len(manifest)} files, {total / 1048576:.1f} MiB in {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
