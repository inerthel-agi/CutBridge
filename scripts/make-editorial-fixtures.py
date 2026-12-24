"""Synthetic footage with known events for the four editorial scenarios (gaming, trailer, vertical, vlog).

    python scripts/make-editorial-fixtures.py FOLDER [--hours 3]

Everything is generated: no download, no personal media. FOLDER/labels.json holds the ground truth (event times, phrases, tempo,
regions) that verify-editorial.py scores against. The picture is a stand-in: moving shapes, a fake HUD, flashes with noise bursts.
It tests timing, selection and framing mechanics, never taste.
"""

import argparse
import concurrent.futures
import json
import math
from pathlib import Path
import random
import struct
import subprocess
import sys
import wave

RATE = 48000
X264 = ("-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-g", "60")
AAC = ("-c:a", "aac", "-b:a", "128k")


def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *map(str, args)], check=True)


def picture(target, source, seconds, boxes=(), filters="", audio=None, crf=24):
    """Encode `source` (a lavfi graph) with moving boxes over it. boxes: (colour, width, height, x, y), x and y expressions of t in
    seconds: overlay knows the time, drawbox does not (its t is a thickness)."""
    rate = source.partition(":r=")[2].partition(":")[0]
    inputs, graph, last = ["-f", "lavfi", "-i", source], [], "0:v"
    for number, (colour, width, height, x, y) in enumerate(boxes, 1):
        inputs += ["-f", "lavfi", "-i", f"color={colour}:s={width}x{height}:r={rate}:d={seconds}"]
        graph.append(f"[{last}][{number}:v]overlay=x='{x}':y='{y}'[m{number}]")
        last = f"m{number}"
    if audio is not None:
        inputs += audio
    graph.append(f"[{last}]{filters or 'null'}[out]")
    ffmpeg(*inputs, "-filter_complex", ";".join(graph), "-map", "[out]", *(("-map", f"{len(boxes) + 1}:a", *AAC, "-shortest") if audio is not None else ()),
           "-t", seconds, *X264, "-crf", crf, target)


def write_wav(path, samples, rate=RATE):
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(b"".join(struct.pack("<h", int(max(-1, min(1, value)) * 32000)) for value in samples))


def noise_hit(samples, at, seconds, gain, rng, rate=RATE):
    start = int(at * rate)
    for index in range(int(seconds * rate)):
        if start + index < len(samples):
            samples[start + index] += gain * rng.uniform(-1, 1) * math.exp(-6 * index / (seconds * rate))


# ---- Gaming: a fake HUD over a moving scene, with impacts, a calm reveal, a menu and a camera shake -------------------------------

HUD = ("drawbox=x=iw/2-14:y=ih/2-1:w=28:h=2:color=lime:t=fill,drawbox=x=iw/2-1:y=ih/2-14:w=2:h=28:color=lime:t=fill,"
       "drawbox=x=20:y=ih-130:w=180:h=110:color=0x203040:t=fill,drawbox=x=20:y=ih-130:w=180:h=110:color=white:t=2,"
       "drawbox=x=iw-280:y=ih-50:w=260:h=26:color=0x802020:t=fill,drawbox=x=iw-280:y=ih-50:w=190:h=26:color=0x30c040:t=fill,"
       "drawbox=x=iw-250:y=20:w=230:h=130:color=0x907050:t=fill,drawbox=x=iw-160:y=50:w=50:h=60:color=0xe0b090:t=fill")
REGIONS = {"crosshair": [0.485, 0.47, 0.03, 0.06], "minimap": [0.0156, 0.819, 0.1406, 0.1528], "health": [0.781, 0.93, 0.203, 0.036],
           "webcam": [0.8047, 0.0278, 0.1797, 0.1805]}   # fractions of the frame (x, y, width, height), for sessions whose hud_fixed is true


def gaming_session(folder, name, seconds, events, seed, size=(1280, 720)):
    """events: {kind: impact|reveal|menu|shake, at, end?}. An impact is a flash of 3 frames with a noise burst, 0.8 s of build-up (the
    target grows) before and a 1.2 s reaction (the webcam box jumps) after."""
    width, height = size
    rng = random.Random(seed)
    sound = [0.02 * math.sin(2 * math.pi * 90 * n / RATE) + 0.004 * rng.uniform(-1, 1) for n in range(int(seconds * RATE))]
    movers = [("0xc06020", 90, 90, f"mod(t*{60 + seed * 7},{width})", f"{height // 2}-60+80*sin(t/3)"), ("0x4060a0", 60, 140, f"{width}-mod(t*45,{width})", "180")]
    filters = []
    for event in events:
        at, kind = event["at"], event["kind"]
        if kind == "impact":
            noise_hit(sound, at, 0.5, 0.9, rng)
            filters.append(f"drawbox=x={width // 2 - 90}:y={height // 2 - 90}:w=180:h=180:color=0xd03020:t=fill:enable='between(t,{at - 0.8},{at})'")
            filters.append(f"drawbox=x=0:y=0:w=iw:h=ih:color=white:t=fill:enable='between(t,{at},{at + 0.1})'")
            filters.append(f"drawbox=x={width // 2 - 160}:y={height // 2 - 60}:w=320:h=120:color=0xf0c020:t=fill:enable='between(t,{at + 0.1},{at + 1.2})'")
        elif kind == "reveal":
            filters.append(f"drawbox=x=0:y=0:w=iw:h=ih:color=0x101828:t=fill:enable='between(t,{at - 2},{at})'")
            filters.append(f"drawbox=x={width // 3}:y=120:w={width // 3}:h=420:color=0x70a0d0:t=fill:enable='between(t,{at},{at + 4})'")
        elif kind == "menu":
            filters.append(f"drawbox=x=0:y=0:w=iw:h=ih:color=0x181818:t=fill:enable='between(t,{at},{event['end']})'")
            for row in range(6):
                filters.append(f"drawbox=x=200:y={120 + row * 80}:w=500:h=44:color=0x505060:t=fill:enable='between(t,{at},{event['end']})'")
    filters.append(HUD)
    shake = [event for event in events if event["kind"] == "shake"]
    if shake:
        inside = "+".join(f"between(t,{event['at']},{event['end']})" for event in shake)
        filters.append(f"scale={width + 80}:{height + 60},crop={width}:{height}:x='40+40*sin(t*47)*({inside})':y='30+30*cos(t*61)*({inside})'")
    track = folder / f"{name}.wav"
    write_wav(track, sound)
    picture(folder / f"{name}.mp4", f"gradients=s={width}x{height}:r=30:d={seconds}:speed=0.02:c0=0x203018:c1=0x304828:c2=0x182838:n=3:seed={seed}", seconds,
            movers, ",".join(filters), ["-i", track], 26)
    track.unlink()
    return {"file": f"{name}.mp4", "seconds": seconds, "hud_fixed": not shake, "events": [{"kind": event["kind"], "at": event["at"], **({"end": event["end"]} if "end" in event else {}),
            **({"setup": event["at"] - 0.8, "payoff": event["at"] + 1.2} if event["kind"] == "impact" else {}),
            "mandatory": bool(event.get("mandatory"))} for event in events]}


def long_session(folder, hours):
    """Hours of footage from the sessions, joined without encoding: long to index, cheap to make."""
    target = folder / f"long_{hours}h.mp4"
    parts = [folder / f"session_{letter}.mp4" for letter in "abc"]
    order = [parts[index % 3] for index in range(int(hours * 3600 / 120))]
    listing = folder / "long.txt"
    listing.write_text("".join(f"file '{part.name}'\n" for part in order), "utf-8")
    ffmpeg("-f", "concat", "-safe", 0, "-i", listing, "-c", "copy", target)
    listing.unlink()
    return {"file": target.name, "parts": [part.name for part in order], "part_seconds": 120}


# ---- Music: known beats, a tempo change, a quiet section and a loud one --------------------------------------------------------------

def music(folder, name, sections):
    """sections: {label, bpm, bars, level}. A kick on every beat, a louder one with a low tone on the first of four, hats on the halves."""
    samples, beats, bars, spans, at = [], [], [], [], 0.0
    rng = random.Random(4)
    total = sum(section["bars"] * 4 * 60 / section["bpm"] for section in sections)
    samples = [0.0] * int((total + 1) * RATE)
    for section in sections:
        step, start = 60 / section["bpm"], at
        for beat in range(section["bars"] * 4):
            when = start + beat * step
            beats.append(round(when, 6))
            first = beat % 4 == 0
            if first:
                bars.append(round(when, 6))
            begin = int(when * RATE)
            for n in range(int(0.16 * RATE)):
                fade = math.exp(-22 * n / RATE)
                samples[begin + n] += section["level"] * (0.75 if first else 0.45) * math.sin(2 * math.pi * (55 + 70 * fade) * n / RATE) * fade
            noise_hit(samples, when + step / 2, 0.03, 0.12 * section["level"], rng)
        length = section["bars"] * 4 * step
        for n in range(int(start * RATE), int((start + length) * RATE)):
            samples[n] += 0.10 * section["level"] * math.sin(2 * math.pi * section.get("tone", 220) * n / RATE)
        spans.append({"label": section["label"], "start": round(start, 6), "end": round(start + length, 6), "bpm": section["bpm"]})
        at += length
    write_wav(folder / name, samples)
    return {"file": name, "beats": beats, "bars": bars, "sections": spans}


# ---- Trailer, vertical and vlog material ---------------------------------------------------------------------------------------------

def trailer_shots(folder):
    looks = {"opening": ("0x0a1020", "0x203050", 14), "face": ("0x302018", "0x604030", 8), "city": ("0x101418", "0x405060", 10),
             "chase": ("0x201010", "0x803020", 8), "storm": ("0x080c14", "0x20304a", 8), "hit": ("0x201808", "0xc08020", 8), "calm": ("0x101c18", "0x406050", 10)}

    def one(item):
        name, (dark, light, seconds) = item
        speed = {"chase": 0.4, "storm": 0.15, "hit": 0.2}.get(name, 0.02)
        mover = ("0xe06040", 260, 200, "mod(t*700,1920)", "420") if name == "chase" else ("0x8090a0", 420, 460, "600+40*sin(t/2)", "300")
        picture(folder / f"shot_{name}.mp4", f"gradients=s=1920x1080:r=24000/1001:d={seconds}:speed={speed}:c0={dark}:c1={light}:n=2:seed=3", seconds, [mover],
                "drawbox=x=0:y=0:w=iw:h=ih:color=white:t=fill:enable='between(t,3.2,3.3)'" if name == "hit" else "",
                ["-f", "lavfi", "-i", f"sine=f=110:r=48000:d={seconds},volume=-30dB"], 22)
        return {"name": name, "file": f"shot_{name}.mp4", "seconds": seconds, **({"impact": 3.2} if name == "hit" else {})}
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        return list(pool.map(one, looks.items()))


def crossing(folder):
    """Two subjects crossing a wide frame, a static scoreboard, a cut at 8 s to two subjects at opposite edges (no portrait fits both)."""
    path = [[("0xe06030", 160, 320, "100+110*t", "420"), ("0x3080e0", 160, 360, "1660-110*t", "380")],
            [("0xe06030", 180, 340, "60", "400"), ("0x3080e0", 180, 340, "1680", "400")]]
    for number, subjects in enumerate(path):
        seconds = 8 if number == 0 else 6
        picture(folder / f"wide_{number}.mp4", f"color=0x{'283848' if number == 0 else '483828'}:s=1920x1080:r=30:d={seconds}", seconds, subjects,
                "drawbox=x=760:y=30:w=400:h=90:color=white:t=fill,drawbox=x=780:y=50:w=360:h=50:color=black:t=fill")
    (folder / "wide.txt").write_text("file 'wide_0.mp4'\nfile 'wide_1.mp4'\n", "utf-8")
    ffmpeg("-f", "concat", "-safe", 0, "-i", folder / "wide.txt", "-f", "lavfi", "-i", "sine=f=200:r=48000:d=14", "-c:v", "copy", *AAC, "-shortest", folder / "wide.mp4")
    for name in ("wide.txt", "wide_0.mp4", "wide_1.mp4"):
        (folder / name).unlink()
    return {"file": "wide.mp4", "cut": 8.0, "subjects": [{"name": "orange", "span": [0, 8], "x0": 100, "speed": 110, "y": 420, "width": 160, "height": 320},
                                                          {"name": "blue", "span": [0, 8], "x0": 1660, "speed": -110, "y": 380, "width": 160, "height": 360},
                                                          {"name": "orange", "span": [8, 14], "x0": 60, "speed": 0, "y": 400, "width": 180, "height": 340},
                                                          {"name": "blue", "span": [8, 14], "x0": 1680, "speed": 0, "y": 400, "width": 180, "height": 340}],
            "scoreboard": [760, 30, 400, 90]}


PHRASES = ("Welcome back to the channel.", "Today we rebuild the old bridge.", "The first plank broke in my hands.", "So we started again, slowly.",
           "And that is when it finally held.", "Thank you for watching.")


def vlog(folder):
    """Spoken phrases by the voice Windows already has (System.Speech, offline), with known pauses; a tone stand-in where there is none."""
    clips, cues, at, samples = [], [], 1.0, []
    for number, text in enumerate(PHRASES):
        target = folder / f"phrase_{number}.wav"
        script = ("Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                  f"$s.SetOutputToWaveFile('{target}', (New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(48000, 'Sixteen', 'Mono'))); $s.Speak('{text}'); $s.Dispose()")
        spoken = subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True).returncode == 0 and target.exists()
        if not spoken:
            ffmpeg("-f", "lavfi", "-i", f"sine=f=180:r=48000:d={0.4 * len(text.split())}", target)
        with wave.open(str(target)) as handle:
            data = struct.unpack(f"<{handle.getnframes()}h", handle.readframes(handle.getnframes()))
        loud = [index for index, value in enumerate(data) if abs(value) > 400]
        data = data[max(0, loud[0] - 480):loud[-1] + 480] if loud else data
        clips.append(data)
        pause = 2.5 if number == 3 else 0.6   # the long pause before the punchline is meant
        samples += [0.0] * (int(at * RATE) - len(samples)) + [value / 32768 for value in data]
        cues.append({"start": round(at, 3), "end": round(at + len(data) / RATE, 3), "text": text})
        at += len(data) / RATE + pause
        target.unlink()
    total = math.ceil(at + 1)
    samples += [0.0] * (total * RATE - len(samples))
    write_wav(folder / "voice.wav", samples)
    picture(folder / "vlog.mp4", f"gradients=s=1920x1080:r=30:d={total}:speed=0.01:c0=0x504030:c1=0x806850:n=2:seed=9", total,
            [("0xe0b090", 280, 420, "820+20*sin(t)", "260")], audio=["-i", folder / "voice.wav"])
    srt = []
    clock = lambda value: f"{int(value // 3600):02d}:{int(value // 60 % 60):02d}:{int(value % 60):02d},{round(value % 1 * 1000) % 1000:03d}"
    for number, cue in enumerate(cues, 1):
        srt.append(f"{number}\n{clock(cue['start'])} --> {clock(cue['end'])}\n{cue['text']}\n")
    (folder / "vlog.srt").write_text("\n".join(srt), "utf-8")
    return {"file": "vlog.mp4", "voice": "voice.wav", "srt": "vlog.srt", "cues": cues, "seconds": total, "meant_pause": [cues[3]["end"], cues[4]["start"]], "spoken": spoken}


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("folder", type=Path)
    parser.add_argument("--hours", type=float, default=0, help="also join a source of this many hours (stream copy)")
    options = parser.parse_args()
    folder = options.folder
    folder.mkdir(parents=True, exist_ok=True)
    plans = {"session_a": (120, [{"kind": "impact", "at": 12.0, "mandatory": True}, {"kind": "impact", "at": 47.5}, {"kind": "reveal", "at": 80.0}, {"kind": "menu", "at": 100.0, "end": 112.0}], 1),
             "session_b": (120, [{"kind": "impact", "at": 20.0}, {"kind": "impact", "at": 24.0}, {"kind": "shake", "at": 60.0, "end": 66.0}, {"kind": "reveal", "at": 95.0, "mandatory": True}], 2),
             "session_c": (120, [{"kind": "menu", "at": 5.0, "end": 25.0}, {"kind": "impact", "at": 55.0}, {"kind": "impact", "at": 90.0}], 3)}
    with concurrent.futures.ThreadPoolExecutor(6) as pool:
        sessions = [pool.submit(gaming_session, folder, name, *plan) for name, plan in plans.items()]
        others = {"wide": pool.submit(crossing, folder), "vlog": pool.submit(vlog, folder), "trailer": pool.submit(trailer_shots, folder),
                  "music": pool.submit(music, folder, "music.wav", [
                      {"label": "intro", "bpm": 90, "bars": 4, "level": 0.35}, {"label": "verse", "bpm": 90, "bars": 8, "level": 0.6, "tone": 196},
                      {"label": "break", "bpm": 90, "bars": 2, "level": 0.12}, {"label": "chorus", "bpm": 120, "bars": 16, "level": 1.0, "tone": 262},
                      {"label": "outro", "bpm": 120, "bars": 4, "level": 0.3}])}
        labels = {"sessions": [item.result() for item in sessions], "regions": REGIONS, **{name: item.result() for name, item in others.items()}}
    if options.hours:
        labels["long"] = long_session(folder, options.hours)
    (folder / "labels.json").write_text(json.dumps(labels, indent=1), "utf-8")
    print(json.dumps({"folder": str(folder), "files": sorted(path.name for path in folder.iterdir())}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
