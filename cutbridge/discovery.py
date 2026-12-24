"""Offline catalogue for an agent with a shell: `python -m cutbridge --list-tools [TEXT]` and `--describe TOOL ...`.

Names, descriptions and schemas come from schemas.TOOLS. DETAILS adds what a schema cannot say: units, the rules that
validate_tool enforces beyond the schema, effects, recovery and one example. Tests hold every entry to validate_tool,
so the table cannot drift from the validator. Nothing here starts VEGAS, a server or a mailbox.
"""

import difflib

from .schemas import BATCH_ACTIONS, EDITORIAL, TOOL_MAP, ToolError, full_schema

SESSION_TOOLS = frozenset(("cutbridge_report_session",))
LOCAL_JOBS = frozenset(("cutbridge_download_asset", "cutbridge_interpolate", "cutbridge_fx_bake"))
BACKGROUND_TOOLS = frozenset(("cutbridge_check_render", "cutbridge_profile", "cutbridge_quality_check"))
MAX_REQUEST_BYTES = 262144  # one request file in the mailbox (bridge.MAX_JSON_BYTES)

# Example paths. Tests replace the D:\Media folder with a temporary one and create the inputs they name.
SRC = "D:\\Media\\clip.mp4"
OUT = "D:\\Media\\out.mp4"
FOLDER = "D:\\Media"
PT = "0" * 32
REV = "0" * 16
JOB = "a" * 32
EV = "5"

READ = "Read again when the answer may be stale. A read changes nothing."
EDIT = ("After a failure or timeout, compare revision_before and revision_after, then read vegas_get_project. "
        "Never replay the edit.")
JOB_VEGAS = ("Poll with cutbridge_job_status. A timeout does not cancel the job: poll again, never resubmit it. "
             "A job whose connector stopped is reported interrupted, never replayed.")
JOB_LOCAL = ("Poll with cutbridge_job_status from any process. While this process runs the job, keep it alive. "
             "A job whose owner stopped is reported failed, never replayed.")
MEDIA = "Correct the input and call again. A failed call does not replace an existing file."
DOCS_VEGAS = "docs/agent-usage.md"
DOCS_ART = "docs/art-direction.md"


def entry(units=None, conditions=(), effects="", recovery=READ, example=None, docs=None, batch=None):
    result = {"units": units or {}, "conditions": list(conditions), "effects": effects, "recovery": recovery, "example": example or {}}
    if docs:
        result["docs"] = docs
    if batch:
        result["batch"] = batch
    return result


BATCH = {
    "actions": list(BATCH_ACTIONS),
    "references": "A step names an event made by an earlier step as \"$S.N\": S is the step's index, N the event's position in its reply.",
    "producers": {"add_clips": "per clip the video event, then its audio event (so $0.0 video, $0.1 audio of the first clip)",
                  "split_event": "0 is the right part; the left part keeps the event_id",
                  "add_generated": "its event", "add_subtitles": "one event per cue, in order"},
    "limits": f"1 to 64 steps; a request file holds at most {MAX_REQUEST_BYTES} bytes (256 KiB).",
    "dry_run": ("dry_run true with project_token and expected_revision returns a forecast (verdict ready, partial or blocked) and, "
                "unless it is blocked, a preview_id; nothing changes. Apply: the same steps with project_token, expected_revision and that preview_id. "
                "A changed step, file, project or revision is refused."),
    "rollback": "A failed batch is undone by VEGAS as one step: the reply names failed_step and rollback; compare revision_before and revision_after.",
}

DETAILS = {
    "cutbridge_report_session": entry(
        conditions=["Give model or client_label; an empty string clears it."],
        effects="Sets the label the VEGAS window shows for this session. Writes a presence file in the mailbox.",
        recovery="Declare again after each model switch. A declaration is not verification.",
        example={"model": "example-model", "client_label": "example-client"}),
    "cutbridge_status": entry(effects="Reads the connector heartbeat, the mailbox and the media transfer setting. Writes nothing.",
                              recovery="Read again. state disconnected: ask the user to open the CutBridge panel in VEGAS."),
    "cutbridge_job_status": entry(
        units={"wait_seconds": "seconds to wait for a terminal state (0 to 50)"},
        conditions=["job_id is the 32-hex id from a receipt.", "Only this tool takes wait_seconds."],
        effects="Reads the job's reply. Writes only when a request expired unclaimed: then it records that job as failed.",
        recovery="Poll again. Never resubmit a job because a poll timed out.",
        example={"job_id": JOB, "wait_seconds": 20}),
    "cutbridge_list_media": entry(
        conditions=["directory must be an existing absolute folder; symbolic links are not followed."],
        effects="Reads names only.", example={"directory": FOLDER, "match": "clip"}),
    "cutbridge_download_asset": entry(
        units={"max_bytes": "bytes (at most 536870912)"},
        conditions=["url: public HTTPS on the standard port, no credentials (checked when the download starts).",
                    "destination needs an extension: media, .srt, .vtt, .ttf, .otf or .cube; no ':' and no reserved device name.",
                    "destination's folder must exist; neither destination nor its .cutbridge.json record may exist.",
                    "source, author, license and credits are required; they are recorded, not verified."],
        effects="Local job: writes the file and its rights record. Two downloads at most at once. Nothing is replaced.",
        recovery=JOB_LOCAL + " Inspect the destination before starting a download again.",
        example={"url": "https://example.com/clip.mp4", "destination": "D:\\Media\\asset.mp4", "source": "example source",
                 "author": "example author", "license": "CC-BY-4.0", "credits": "example credits"}),
    "cutbridge_media_info": entry(conditions=["path must be an existing media file."],
                                  effects="Runs ffprobe; the result is cached in the media cache. Changes no media.",
                                  example={"path": SRC}),
    "cutbridge_extract_frame": entry(
        units={"time": "seconds in the file", "width": "pixels of the still"},
        conditions=["path must be an existing media file.", "format jpg or png."],
        effects="Writes one still into the media cache. The source is not changed.", recovery=MEDIA,
        example={"path": SRC, "time": 1.5, "width": 960, "format": "jpg"}),
    "cutbridge_contact_sheet": entry(
        units={"start": "seconds in the file", "end": "seconds in the file", "fps": "frames per second of the file", "tile_width": "pixels"},
        conditions=["fps and count cannot both be given.", "end must be greater than start.",
                    "output, if given, must be .jpg or .jpeg and not inside the CutBridge folder."],
        effects="Writes a sheet into the media cache, or to output. The source is not changed.", recovery=MEDIA,
        example={"path": SRC, "start": 0, "end": 10, "count": 16}),
    "cutbridge_check_render": entry(
        units={"duration": "seconds of the render", "width": "pixels", "height": "pixels", "fps": "frames per second",
               "max_black_seconds": "seconds", "allowed_black": "seconds in the render", "black_min_duration": "seconds",
               "lufs_min": "LUFS", "lufs_max": "LUFS", "max_av_end_delta_seconds": "seconds", "true_peak_max": "dBFS",
               "cuts": "seconds in the render", "min_luma": "luma 0 to 255", "max_white_percent": "percent of pixels"},
        conditions=["path must be an existing render.", "allowed_black spans need end greater than start.",
                    "background true makes it a local job."],
        effects="Reads the render; measurements go to the media cache. Changes nothing else.",
        recovery="Clean only when ok is true and no black interval lies outside expect.allowed_black. Background: " + JOB_LOCAL,
        example={"path": SRC, "expect": {"duration": 6, "width": 1080, "height": 1920, "fps": 30}}),
    "cutbridge_quality_check": entry(
        units={"duration": "seconds of the render", "fps": "frames per second", "width": "pixels", "height": "pixels",
               "max_black_seconds": "seconds", "allowed_black": "seconds in the render", "silence": "seconds in the render",
               "still": "seconds in the render", "dark": "seconds in the render", "bright": "seconds in the render",
               "flashes": "seconds in the render", "lufs_min": "LUFS", "lufs_max": "LUFS", "true_peak_max": "dBFS",
               "max_av_end_delta_seconds": "seconds", "offset": "findings to skip"},
        conditions=["Give path to audit a render, or workspace and audit to read a stored audit.",
                    "preflight_job_id needs render_job_id.", "spans need end greater than start.",
                    "workspace must be an existing folder; music and stems must be existing files."],
        effects="Reads the render and its receipts; works with VEGAS closed. With workspace, writes an audit document.",
        recovery="A pass is technical, not an approval. Page a stored audit with offset; do not rerun the check to page it. Background: " + JOB_LOCAL,
        docs="docs/quality-check.md", example={"path": SRC, "workspace": FOLDER, "expect": {"duration": 6, "width": 1080, "height": 1920},
                                              "intent": {"silence": [{"start": 1, "end": 2}]}}),
    "cutbridge_audio_levels": entry(
        units={"start": "seconds in the file", "end": "seconds in the file", "window": "seconds", "audio_stream": "audio stream rank (0 is the first)"},
        conditions=["path must be an existing media file.", "end must be greater than start."],
        effects="Reads audio. Writes nothing.", example={"path": SRC, "start": 0, "end": 10, "window": 0.5}),
    "cutbridge_frame_stats": entry(
        units={"times": "seconds in the file", "crop": "fraction of the frame (x, y, width, height)", "grid": "cells (columns, rows)"},
        conditions=["Up to 64 times.", "crop must stay inside the frame."],
        effects="Reads frames. Writes measurements to the media cache.", example={"path": SRC, "times": [1.0, 2.0]}),
    "cutbridge_loudness": entry(
        units={"start": "seconds in the file", "end": "seconds in the file"},
        conditions=["ranges: 1 to 50 items, each end greater than start."],
        effects="Reads audio. Writes nothing.", example={"path": SRC, "ranges": [{"start": 0, "end": 10}]}),
    "cutbridge_master_audio": entry(
        units={"target_lufs": "LUFS (-30 to -5)", "true_peak_max": "dBFS (-6 to 0)"},
        conditions=["output must be .mp4, .m4v, .mov, .mkv or .m4a, and not exist unless overwrite is true.",
                    "output must differ from path: the source is never written.", "output must not be inside the CutBridge folder."],
        effects="Writes a new file: video copied, audio re-encoded to AAC, measured after encoding. The source is unchanged.",
        recovery="Check ok and problems. " + MEDIA, example={"path": SRC, "output": OUT, "target_lufs": -14, "true_peak_max": -1}),
    "cutbridge_frame_sheet": entry(
        units={"time": "seconds in the file", "tile_width": "pixels", "guides": "fraction of the frame reserved on each side"},
        conditions=["1 to 36 items, each path an existing media file.", "crop must stay inside the frame.",
                    "output, if given, must be .jpg or .jpeg."],
        effects="Writes a sheet into the media cache, or to output outside it.", recovery=MEDIA,
        example={"items": [{"path": SRC, "time": 1.0}, {"path": SRC, "time": 2.0}], "columns": 2}),
    "cutbridge_interpolate": entry(
        units={"factor": "multiplier of the frame rate (2, 3, 4 or 6)"},
        conditions=["path must be an existing video; output must differ from it and be .mp4, .m4v, .mov or .mkv.",
                    "Without factor, the frame-rate choice in the CutBridge panel applies; Off refuses.",
                    "RIFE must be installed by the user."],
        effects="Local job: writes a new file with the audio copied. The source is never written.",
        recovery=JOB_LOCAL + " Minutes, not seconds: poll slowly. The output appears only when complete.",
        example={"path": SRC, "output": OUT, "factor": 2}),
    "cutbridge_fx_preview": entry(
        units={"start": "seconds in the source", "frames": "frames (strip at most 36, clip 600)", "step": "frames between strip tiles",
               "tile_width": "pixels", "roi": "fraction of the frame", "audio": "clip output only"},
        conditions=["No argument lists the effects; with arguments source, start and chain are required.",
                    "variants: 2 to 4 items, not with output clip.", "columns, tile_width and step apply to a strip only.",
                    "audio needs output clip."],
        effects="Renders into the media cache. The source is read-only.", recovery=MEDIA,
        example={"source": SRC, "start": 1.0, "chain": [{"effect": "sharpen"}]}),
    "cutbridge_fx_bake": entry(
        units={"start": "seconds in the source", "frames": "frames", "anchor_frame": "frames from the start of the range"},
        conditions=["output_dir must be an existing folder, not inside the media cache or the CutBridge folder.",
                    "1 to 32 bakes; each source an existing file; each chain 1 to 8 items."],
        effects="Local job: writes one video-only clip per range and its receipt into output_dir. Sources are read-only; matching clips are reused.",
        recovery=JOB_LOCAL + " Clips written before a failure are kept, each with its receipt; nothing is retried.",
        example={"output_dir": FOLDER, "bakes": [{"source": SRC, "start": 1.0, "frames": 30, "chain": [{"effect": "sharpen"}]}]}),
    "cutbridge_direction": entry(
        units={"rate": "frames per second as numerator/denominator", "length": "frames"},
        conditions=["action selects what else applies; the direction module checks it when called, not validate_tool.",
                    "workspace is required."],
        effects="Reads or writes documents in the workspace. No VEGAS job.", recovery="Read again. Documents are immutable: a change supersedes.",
        docs=DOCS_ART, example={"action": "init", "workspace": FOLDER}),
    "cutbridge_profile": entry(
        units={"region_start": "seconds on the timeline", "start": "file seconds at which the music's zero is placed"},
        conditions=["path and music must be existing media files.", "intention needs workspace.", "region_start needs intention."],
        effects="Reads the file; measurements go to the media cache. With workspace, writes a profile document. No VEGAS job.",
        recovery="Background: " + JOB_LOCAL + " A lost profile is not replayed; run it again if still wanted.",
        docs=DOCS_ART, example={"path": SRC, "workspace": FOLDER, "threshold": 30}),
    "cutbridge_evidence": entry(
        units={"at": "source frames from 0", "start_frame": "source frame", "frames": "output frames (up to 600)", "fps": "frames per second",
               "width": "pixels", "speed": "rate (0.25, 0.5 or 1)", "cuts": "source frames", "around": "frames on each side of a cut"},
        conditions=["kind decides the fields: clip needs start_frame and frames; cuts needs cuts; scopes needs at; diff needs at and beside.",
                    "diff takes one frame in at.", "speed below 1 excludes fps and audio."],
        effects="Writes cached files labelled by source frame. The source is read.", recovery=READ, docs=DOCS_ART,
        example={"kind": "cuts", "path": SRC, "cuts": [120, 240]}),
    "cutbridge_memory": entry(
        conditions=["action: add, list, get, narrow, delete, export, resolve, outcome, disable, enable, patterns or library; the memory module checks the case when called."],
        effects="Writes or reads the user's own feedback cases. Never inferred: patterns are candidates, not stored.",
        recovery="delete removes one of the user's cases: ask first. disable is reversible with enable.", docs=DOCS_ART, example={"action": "list", "applies_to": "this_video"}),
    "cutbridge_detect": entry(
        units={"start": "seconds in the file", "end": "seconds in the file", "threshold": "dBFS for silence (below 0); percent of the strongest hit for transients; score for scenes",
               "min_duration": "seconds"},
        conditions=["kind silence: threshold below 0 (default -50).", "kind scenes or transients: threshold 0 to 100 and no min_duration.",
                    "end must be greater than start."],
        effects="Reads the file. Measurements go to the media cache.", example={"path": SRC, "kind": "silence", "threshold": -50, "min_duration": 0.5}),
    "cutbridge_transcribe": entry(
        units={"start": "seconds in the file", "end": "seconds in the file", "max_len": "characters per cue (0 for whole segments)"},
        conditions=["path and model must be existing files.", "language: auto or a 2 or 3 letter code."],
        effects="Reads the media. Writes nothing into the project.", recovery="Proofread the cues before burning them in.",
        example={"path": SRC, "model": "D:\\Media\\ggml-base.bin", "language": "en"}),
    "cutbridge_beat_grid": entry(
        units={"start": "seconds in the file", "end": "seconds in the file", "bpm_min": "beats per minute", "bpm_max": "beats per minute",
               "snap": "seconds in the file"},
        conditions=["bpm_max must be greater than bpm_min.", "end must be greater than start."],
        effects="Reads audio. Writes nothing.", example={"path": "D:\\Media\\music.wav", "start": 0, "end": 30, "bpm_min": 90, "bpm_max": 150}),
    "cutbridge_compare": entry(
        units={"time": "seconds in path", "reference_time": "seconds in reference", "search": "seconds on each side of time"},
        conditions=["path and reference must be existing media files."], effects="Reads frames. Writes nothing.",
        example={"path": SRC, "time": 1.0, "reference": "D:\\Media\\reference.mp4", "reference_time": 2.0}),
    "vegas_get_project": entry(
        units={"start": "seconds on the timeline", "end": "seconds on the timeline", "offset": "events", "limit": "events per page (at most 500)"},
        conditions=["summary lists tracks only: a set detail, event_ids, offset or limit is refused (false, empty and 0 count as unset).",
                    "end must be greater than start.",
                    "event_ids are at most 2^63-1; a connector older than 1.4.0 refuses event_ids and answers summary in full."],
        effects="Reads the project. Changes nothing; occupies the job slot briefly.",
        recovery="Read again after every edit. Follow next_offset until it is null.", docs=DOCS_VEGAS,
        example={"offset": 0, "limit": 100}),
    "vegas_list_renderers": entry(effects="Reads the installed renderers. Changes nothing.", recovery=READ, docs=DOCS_VEGAS),
    "vegas_probe_media": entry(
        conditions=["1 to 100 paths, each an existing media file."],
        effects="VEGAS may add the files to its media pool.", recovery="Read the pool again; a file that moved keeps its old reference.",
        example={"paths": [SRC]}),
    "vegas_set_project": entry(
        units={"width": "project pixels", "height": "project pixels", "fps": "frames per second"},
        conditions=["Give at least one of width, height, fps and render_quality."],
        effects="Changes the project's video properties.", recovery=EDIT, docs=DOCS_VEGAS,
        example={"width": 1080, "height": 1920, "fps": 30}),
    "vegas_add_clips": entry(
        units={"start": "seconds on the timeline", "duration": "seconds", "offset": "seconds in the source file", "fade_in": "seconds",
               "fade_out": "seconds", "video_track": "position among video tracks (0 first)", "audio_track": "position among audio tracks",
               "insert_video_track": "absolute track index"},
        conditions=["Each clip path must be an existing media file and not in the media cache.",
                    "fade_in and fade_out must not exceed duration.", "insert_video_track needs expected_revision and no per-clip video_track.",
                    "1 to 256 clips."],
        effects="Adds events, and their grouped audio, in one undo entry. The media pool gains the files.", recovery=EDIT, docs=DOCS_VEGAS,
        example={"clips": [{"path": SRC, "start": 0, "duration": 5}]}),
    "vegas_edit_event": entry(
        units={"start": "seconds on the timeline", "offset": "seconds in the source", "duration": "seconds", "gain_db": "dB (0 or below)",
               "fade_in": "seconds", "fade_out": "seconds"},
        conditions=["Target by event_id, or by track_index with event_index.", "Give at least one property to change.",
                    "fade_in and fade_out must not exceed duration."],
        effects="Changes one event in one undo entry.", recovery=EDIT, docs=DOCS_VEGAS,
        example={"event_id": EV, "duration": 3.0, "fade_in": 0.5}),
    "vegas_batch": entry(
        conditions=["steps: 1 to 64; each step is an edit tool's name without vegas_ and its arguments, without guards and without event_index.",
                    "$S.N refers to an earlier step S that makes events.", "dry_run needs project_token and expected_revision.",
                    "preview_id needs project_token and belongs to the apply call, never to a dry run.",
                    "When a step fails, VEGAS undoes every step."],
        effects="Applies all steps as ONE undo entry in one job. A dry run changes nothing and makes no approval.",
        recovery="A failed batch: read failed_step and rollback, then vegas_get_project. Never replay it. A ready forecast is not an approval.",
        docs=DOCS_VEGAS, batch=BATCH,
        example={"steps": [{"action": "split_event", "event_id": EV, "position": 2.0}, {"action": "delete_event", "event_id": "$0.0"}],
                 "dry_run": True, "project_token": PT, "expected_revision": REV}),
    "vegas_ripple": entry(
        units={"start": "seconds on the timeline", "delta": "seconds, signed (positive moves later)"},
        conditions=["Give delta (not 0) or close_gap true, not both.", "expected_revision is required."],
        effects="Moves every event starting at or after start, or closes the empty gap; markers, regions and envelopes move too.",
        recovery=EDIT, docs=DOCS_VEGAS, example={"start": 5.0, "delta": -2.0, "expected_revision": REV}),
    "vegas_split_event": entry(
        units={"position": "seconds on the timeline, strictly inside the event"},
        conditions=["Target by event_id, or by track_index and event_index (then expected_revision)."],
        effects="Splits one event in two in one undo entry. In a batch, the right part is $S.0.",
        recovery=EDIT, docs=DOCS_VEGAS, example={"event_id": EV, "position": 2.5}),
    "vegas_delete_event": entry(
        conditions=["Target by event_id, or by track_index and event_index (then expected_revision)."],
        effects="Deletes only the selected event, with VEGAS undo.", recovery=EDIT, docs=DOCS_VEGAS, example={"event_id": EV}),
    "vegas_set_audio": entry(
        units={"volume_db": "dB (-60 to +12)", "time": "seconds on the timeline (envelope)", "shift": "seconds added to file time",
               "start": "seconds in the file (speech)", "end": "seconds in the file (speech)", "depth_db": "dB",
               "attack": "seconds", "hold": "seconds", "release": "seconds"},
        conditions=["Give volume_db, envelope or duck.", "envelope and duck are not both given; envelope times strictly increase.",
                    "track_index is an absolute audio track index; expected_revision is required (no event_id).",
                    "Replacing an existing envelope needs replace_envelope true."],
        effects="Sets one audio track's gain or its volume envelope. duck writes an envelope from speech spans.",
        recovery=EDIT, docs=DOCS_VEGAS, example={"track_index": 1, "volume_db": -6, "expected_revision": REV}),
    "vegas_set_event_speed": entry(
        units={"rate": "multiplier (1 normal, 0.5 half speed)"},
        conditions=["Target by event_id, or by track_index and event_index (then expected_revision)."],
        effects="Changes the playback rate. The event keeps its start and duration; include_group also sets grouped events.",
        recovery=EDIT, docs=DOCS_VEGAS, example={"event_id": EV, "rate": 0.5}),
    "vegas_set_event_motion": entry(
        units={"time": "seconds from the event start (first at 0)", "x": "source pixels, origin top-left", "y": "source pixels, origin top-left",
               "width": "source pixels", "height": "source pixels"},
        conditions=["keyframe times start at 0 and strictly increase; at most 16.", "replace true is needed if motion is already set."],
        effects="Sets the pan and crop of one video event.", recovery=EDIT, docs=DOCS_VEGAS,
        example={"event_id": EV, "keyframes": [{"time": 0, "x": 0, "y": 0, "width": 1920, "height": 1080}]}),
    "vegas_list_effects": entry(
        conditions=["kind or name list installed plug-ins; with event_id or track_index, leave them out.", "event_id and track_index are not both given."],
        effects="Reads only.", docs=DOCS_VEGAS, example={"kind": "video"}),
    "vegas_add_effect": entry(
        units={"track_index": "absolute track index"},
        conditions=["Target an event (event_id, or track_index with event_index) or a track (track_index alone).", "plugin is required.",
                    "Parameter keyframe times strictly increase.", "Heavy effects above 1080p need allow_heavy true."],
        effects="Adds one effect in one undo entry. A failed add is removed again.", recovery=EDIT, docs=DOCS_VEGAS,
        example={"event_id": EV, "plugin": "Brightness and Contrast", "parameters": [{"name": "Brightness", "number": 0.1}]}),
    "vegas_set_effect": entry(
        conditions=["Give index (a position in the chain) or generator true, not both.", "generator true targets an event, not a track.",
                    "text, font and size apply only with generator true; font and size need text.",
                    "Give preset and/or parameters (or text, for a generator)."],
        effects="Changes one effect in a chain, or an event's title or solid colour.", recovery=EDIT, docs=DOCS_VEGAS,
        example={"event_id": EV, "index": 0, "plugin": "Brightness and Contrast", "preset": "Default"}),
    "vegas_remove_effect": entry(
        units={"index": "position in the chain (0 first)"},
        conditions=["plugin must name the effect at index, so a changed chain is refused."],
        effects="Removes one effect.", recovery=EDIT, docs=DOCS_VEGAS,
        example={"event_id": EV, "index": 0, "plugin": "Brightness and Contrast"}),
    "vegas_set_transition": entry(
        units={"duration": "seconds (0.001 to 3600)"},
        conditions=["side is in or out; plugin is required.", "Between two events the transition needs them to overlap by duration."],
        effects="Puts a transition on one fade of a video event.", recovery=EDIT, docs=DOCS_VEGAS,
        example={"event_id": EV, "side": "in", "plugin": "Cross Fade", "duration": 0.5}),
    "vegas_set_markers": entry(
        units={"time": "seconds on the timeline", "start": "seconds on the timeline", "duration": "seconds", "bpm": "beats per minute",
               "beats_per_measure": "beats"},
        conditions=["Give markers, regions, bpm or beats_per_measure, or replace true.", "Up to 500 markers and 500 regions."],
        effects="Adds markers and regions; replace clears the existing ones first.", recovery=EDIT, docs=DOCS_VEGAS,
        example={"markers": [{"time": 0, "label": "start"}], "replace": True}),
    "vegas_add_generated": entry(
        units={"start": "seconds on the timeline", "duration": "seconds", "size": "VEGAS font size (24 is about 9% of the frame height)",
               "video_track": "position among video tracks", "insert_at": "absolute track index"},
        conditions=["kind text needs text; kind solid takes no text, font or size.", "video_track and insert_at are not both given.",
                    "insert_at needs expected_revision."],
        effects="Adds a generated title or solid colour in one undo entry.", recovery=EDIT, docs=DOCS_VEGAS,
        example={"kind": "text", "start": 0, "duration": 3, "text": "Hello"}),
    "vegas_add_subtitles": entry(
        units={"start": "seconds in the cue source, before shift", "end": "seconds in the cue source, before shift",
               "shift": "seconds added to each cue time (cue time + shift = timeline time)",
               "within": "timeline seconds: cues are cut to this span, the rest dropped",
               "max_line_chars": "characters per line (0 turns wrapping off)"},
        conditions=["Give cues or srt_path, not both.", "video_track and insert_at are not both given; insert_at needs expected_revision.",
                    "within end must be greater than within start.", "Up to 2000 cues."],
        effects="Burns one Titles & Text event per cue in one job and one undo entry.", recovery=EDIT, docs=DOCS_VEGAS,
        example={"cues": [{"start": 0, "end": 2, "text": "Hello"}], "style": "clean"}),
    "vegas_snapshot": entry(
        units={"times": "seconds on the timeline"}, conditions=["Up to 16 times."],
        effects="Writes PNG files into the media cache. The project is unchanged.", recovery=READ, docs=DOCS_VEGAS,
        example={"times": [1.0, 2.0]}),
    "vegas_preflight": entry(
        conditions=["Give renderer and template together, or neither."],
        effects="Reads the project. Changes nothing.", recovery="ok false means a problem: fix it, then run preflight again.",
        docs=DOCS_VEGAS, example={"renderer": "NVENC", "template": "HD 1080p"}),
    "vegas_preview_effect": entry(
        units={"times": "seconds on the timeline, inside the event (at most 3)"},
        conditions=["plugin is required; presets at most 6; times 1 to 3.", "Parameter keyframe times strictly increase."],
        effects="Applies the effect briefly, takes preview PNGs, removes the effect. No undo entry.", recovery=READ, docs=DOCS_VEGAS,
        example={"event_id": EV, "plugin": "Brightness and Contrast", "times": [1.0]}),
    "vegas_new_project": entry(
        conditions=["Refused with unsaved changes unless discard_changes is true (only when the user asked)."],
        effects="Replaces the open project with an empty one. CutBridge does not save the previous project first.",
        recovery="Then set the project properties with vegas_set_project.", docs=DOCS_VEGAS, example={"discard_changes": False}),
    "vegas_undo_last": entry(
        conditions=["job_id of a completed CutBridge timeline edit, and the timeline unchanged since then."],
        effects="Runs VEGAS undo for that job.", recovery=EDIT, docs=DOCS_VEGAS, example={"job_id": JOB}),
    "vegas_open_project": entry(
        conditions=["path is an existing .veg file; its media is checked first.",
                    "Refused with unsaved changes unless discard_changes is true (only when the user asked)."],
        effects="Opens the project in place of the open one.", recovery=EDIT, docs=DOCS_VEGAS,
        example={"path": "D:\\Media\\show.veg"}),
    "vegas_replace_media": entry(
        units={"offset": "seconds in the new source"},
        conditions=["1 to 256 items; each path an existing media file; each event at most once."],
        effects="Adds a new take to each event; VEGAS rescales pan and crop.", recovery=EDIT, docs=DOCS_VEGAS,
        example={"items": [{"event_id": EV, "path": SRC}]}),
    "vegas_set_event_velocity": entry(
        units={"time": "seconds from the event start (first at 0)", "speed": "multiplier (1 normal, 0.25 slow, -1 reverse)"},
        conditions=["times start at 0 and strictly increase; at most 64 points.", "Picture only."],
        effects="Sets a speed ramp on one video event.", recovery=EDIT, docs=DOCS_VEGAS,
        example={"event_id": EV, "points": [{"time": 0, "speed": 1}, {"time": 1, "speed": 0.5}]}),
    "vegas_set_track_motion": entry(
        units={"time": "seconds on the timeline (first at 0)", "x": "project pixels from the centre, y up", "y": "project pixels from the centre, y up",
               "width": "project pixels", "height": "project pixels", "track_index": "absolute track index"},
        conditions=["expected_revision is required (the target is a track).", "Give keyframes, composite_mode or composite_level.",
                    "keyframe times start at 0 and strictly increase."],
        effects="Sets picture in picture and blending of one video track.", recovery=EDIT, docs=DOCS_VEGAS,
        example={"track_index": 0, "composite_mode": "normal", "composite_level": 1, "expected_revision": REV}),
    "vegas_add_adjustment_track": entry(
        units={"index": "absolute track index"}, conditions=["index needs expected_revision."],
        effects="Adds a video adjustment track; the indices of later tracks shift.", recovery=EDIT, docs=DOCS_VEGAS,
        example={"name": "Grade", "index": 0, "expected_revision": REV}),
    "vegas_set_captions": entry(
        units={"time": "seconds on the timeline"}, conditions=["Give captions, or replace true to clear them.", "Up to 2000 captions."],
        effects="Writes caption command markers. They are not drawn in the picture.", recovery=EDIT, docs=DOCS_VEGAS,
        example={"captions": [{"time": 1.0, "text": "Hello"}], "replace": True}),
    "vegas_generate_proxies": entry(
        conditions=["1 to 64 paths, each outside the CutBridge folder."],
        effects="VEGAS builds proxy files beside each source, in the background.", recovery=READ, docs=DOCS_VEGAS,
        example={"paths": [SRC]}),
    "vegas_merge_project": entry(
        conditions=["path is an existing .veg file; it is only read."],
        effects="Adds the events of that project after the end of the open project, on matching tracks.", recovery=EDIT, docs=DOCS_VEGAS,
        example={"path": "D:\\Media\\old.veg"}),
    "vegas_save_project": entry(
        conditions=["path is an absolute .veg path whose folder exists and is not in the CutBridge folder.",
                    "An existing file needs overwrite true."],
        effects="Saves the open project to path.", recovery=MEDIA, docs=DOCS_VEGAS,
        example={"path": "D:\\Media\\saved.veg"}),
    "vegas_render": entry(
        units={"start": "seconds on the timeline", "duration": "seconds"},
        conditions=["renderer and template are exact installed names (vegas_list_renderers).",
                    "path's folder must exist, outside the CutBridge folder; an existing file needs overwrite true."],
        effects="Renders as a VEGAS job. With export approval, the job waits for the user (awaiting_approval).",
        recovery="Poll slowly. awaiting_approval: tell the user to press Export in the CutBridge panel; never resubmit a refused render unchanged. "
                 "Then run cutbridge_check_render on the file. " + JOB_VEGAS,
        docs=DOCS_VEGAS, example={"path": OUT, "renderer": "NVENC", "template": "HD 1080p", "start": 0, "duration": 6}),
    "vegas_cancel_render": entry(
        conditions=["job_id of a running render job."],
        effects="Asks VEGAS to stop the render. It is not a queued job.", recovery="Poll the render job: it ends failed, as cancelled.",
        docs=DOCS_VEGAS, example={"job_id": JOB}),
}

DOCS_EDITORIAL = "docs/editorial-tools.md"
for _name, (_module, _description, _actions) in EDITORIAL.items():
    DETAILS[_name] = entry(
        conditions=["request holds the action's fields; they are checked in full before anything runs.",
                    "workspace is a direction workspace (cutbridge_direction init).", "cursor comes from the previous page of the same query."],
        effects="Per action, under actions: access says what it touches.",
        recovery="A stale cursor, document or revision is refused: read again. " + JOB_LOCAL, docs=DOCS_EDITORIAL, example={"action": "help"})


def runs(name):
    """Where the tool's work happens: vegas_job (queued to VEGAS, pollable from any process), local (answers in the call),
    local_job (a thread of this process, ends with it), session (MCP only)."""
    if name in SESSION_TOOLS:
        return "session"
    if name.startswith("vegas_") and name != "vegas_cancel_render":
        return "vegas_job"
    if name in LOCAL_JOBS:
        return "local_job"
    return "local"


def list_tools(text=None):
    """Names of the tools, filtered by text found in the name or the description (case-insensitive)."""
    needle = text.casefold() if text else None
    names = [tool["name"] for tool in TOOL_MAP.values()
             if needle is None or needle in tool["name"].casefold() or needle in tool["description"].casefold()]
    return {"tools": names, "count": len(names)}


def describe_one(name):
    tool = TOOL_MAP[name]
    detail = DETAILS[name]
    annotations = tool["annotations"]
    result = {"name": name, "description": tool["description"], "runs": runs(name),
              "read_only": annotations.get("readOnlyHint", False), "destructive": annotations.get("destructiveHint", False),
              "input_schema": full_schema(name)}
    if name in BACKGROUND_TOOLS:
        result["runs_when_background"] = "local_job"
    if name in EDITORIAL:
        from .editorial import helped   # loads the tool's module
        told = helped(name)
        result["actions"], result["access"] = told["actions"], told["access"]
    for key in ("units", "conditions", "effects", "recovery", "docs", "batch"):
        if detail.get(key):
            result[key] = detail[key]
    result["example"] = detail["example"]  # {} for a tool without arguments: the call is the name alone
    if name.startswith("vegas_") and name[len("vegas_"):] in BATCH_ACTIONS:
        result["batch_step"] = {"action": name[len("vegas_"):], **{key: value for key, value in detail["example"].items()
                                                                     if key not in ("project_token", "expected_revision", "event_index")}}
    return result


def describe(names):
    """Entries for the named tools; TOOL.action gives one action of an editorial tool in full. An unknown name is refused with the
    closest names, and nothing is returned."""
    unknown = [name for name in names if name not in TOOL_MAP and name.partition(".")[0] not in EDITORIAL]
    if unknown:
        hints = []
        for name in unknown:
            close = difflib.get_close_matches(name, list(TOOL_MAP), n=3, cutoff=0.5)
            hints.append(f"{name!r}: " + (", ".join(close) if close else "no similar name"))
        raise ToolError("Unknown tool. Closest names: " + "; ".join(hints) + ". Run --list-tools to see all names.")
    from .editorial import helped
    return {"tools": [helped(*name.split(".", 1)) if "." in name else describe_one(name) for name in names]}
