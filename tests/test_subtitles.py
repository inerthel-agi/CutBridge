"""Simulated tests for subtitles (no VEGAS, no whisper model): SRT parsing, word groups, styles, the connector request
and the transcription command."""

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cutbridge import media
from cutbridge.schemas import ToolError, validate_tool
from cutbridge.subtitles import connector_params, group_words, parse_srt, wrap

SRT = ("\ufeff1\r\n00:00:01,000 --> 00:00:02,500\r\n<i>Salut</i> tout le monde\r\n\r\n"
       "2\r\n00:00:02.400 --> 00:00:04,000\r\n{\\an8}On part\r\nen vlog\r\n\r\n3\r\n00:00:05,000 --> 00:00:06,000\r\n   \r\n")


class SubtitleTests(unittest.TestCase):
    def test_srt_parsing_strips_tags_and_skips_empty_blocks(self):
        self.assertEqual(parse_srt(SRT), [{"start": 1.0, "end": 2.5, "text": "Salut tout le monde"},
                                          {"start": 2.4, "end": 4.0, "text": "On part\nen vlog"}])
        with self.assertRaisesRegex(ToolError, "timing"):
            parse_srt("1\n00:01 --> 00:02\nx\n")

    def test_word_groups_cover_the_cue_in_order(self):
        parts = group_words({"start": 10.0, "end": 12.0, "text": "un deux trois quatre cinq"}, 2)
        self.assertEqual([part["text"] for part in parts], ["un deux", "trois quatre", "cinq"])
        self.assertEqual((parts[0]["start"], parts[-1]["end"]), (10.0, 12.0))
        self.assertTrue(all(a["end"] == b["start"] for a, b in zip(parts, parts[1:])))

    def test_wrap_keeps_long_words_whole(self):
        self.assertEqual(wrap("on va tester les sous titres", 12), "on va tester\nles sous\ntitres")
        self.assertEqual(wrap("anticonstitutionnellement", 5), "anticonstitutionnellement")

    def test_connector_request_shifts_trims_and_styles(self):
        with tempfile.TemporaryDirectory() as folder:
            srt = Path(folder) / "talk.srt"
            srt.write_bytes(SRT.encode("utf-8"))
            arguments = validate_tool("vegas_add_subtitles", {"srt_path": str(srt), "shift": 10, "style": "bold", "position": "top",
                                                              "max_line_chars": 0, "expected_revision": "0123456789abcdef"})
            params, warnings = connector_params(arguments)
        self.assertEqual([(cue["start"], cue["duration"]) for cue in params["cues"]], [(11.0, 1.4), (12.4, 1.6)])
        self.assertIn("shortened", warnings[0])
        self.assertEqual((params["font"], params["size"]), ("Arial Black", 24))
        self.assertEqual(params["parameters"][1], {"name": "Location", "point": [0.5, 0.85]})
        self.assertEqual(params["parameters"][2:], [{"name": "OutlineWidth", "number": 8}, {"name": "OutlineColor", "color": [0, 0, 0, 1]}])
        self.assertEqual(params["expected_revision"], "0123456789abcdef")
        self.assertNotIn("video_track", params)

    def test_every_style_has_a_black_outline_the_caller_can_override(self):
        cue = [{"start": 0, "end": 1, "text": "hello"}]
        for style in ("clean", "bold", "minimal"):
            with self.subTest(style=style):
                params, _ = connector_params(validate_tool("vegas_add_subtitles", {"cues": cue, "style": style}))
                self.assertIn({"name": "OutlineWidth", "number": 8}, params["parameters"])
                self.assertIn({"name": "OutlineColor", "color": [0, 0, 0, 1]}, params["parameters"])
        # The connector sets parameters in order, so the caller's own outline, given last, is the one drawn.
        params, _ = connector_params(validate_tool("vegas_add_subtitles", {"cues": cue, "parameters": [{"name": "OutlineWidth", "number": 0}]}))
        self.assertEqual(params["parameters"][-1], {"name": "OutlineWidth", "number": 0})

    def test_within_cuts_cues_to_the_event(self):
        cues = [{"start": 0, "end": 2, "text": "avant"}, {"start": 3, "end": 6, "text": "pendant"}, {"start": 9, "end": 12, "text": "après"}]
        params, _ = connector_params(validate_tool("vegas_add_subtitles", {"cues": cues, "shift": -2, "within": {"start": 2, "end": 8}}))
        self.assertEqual([(cue["start"], cue["duration"], cue["text"]) for cue in params["cues"]], [(2, 2, "pendant"), (7, 1, "après")])
        with self.assertRaisesRegex(ToolError, "No cue"):
            connector_params(validate_tool("vegas_add_subtitles", {"cues": cues, "within": {"start": 20, "end": 30}}))

    def test_schema_refusals(self):
        cue = [{"start": 0, "end": 1, "text": "x"}]
        with self.assertRaisesRegex(ToolError, "not both"):
            validate_tool("vegas_add_subtitles", {"cues": cue, "srt_path": "C:\\none.srt"})
        with self.assertRaisesRegex(ToolError, "not both"):
            validate_tool("vegas_add_subtitles", {})
        with self.assertRaises(ToolError):
            validate_tool("vegas_add_subtitles", {"cues": cue, "style": "neon"})
        with self.assertRaises(ToolError):
            validate_tool("vegas_add_subtitles", {"cues": cue, "parameters": [{"name": "TextColor"}]})
        with self.assertRaisesRegex(ToolError, "500"):
            connector_params(validate_tool("vegas_add_subtitles", {"cues": [{"start": k, "end": k + 1, "text": "x"} for k in range(501)]}))
        params, _ = connector_params(validate_tool("vegas_add_subtitles", {"cues": cue, "insert_at": 1, "expected_revision": "0123456789abcdef"}))
        self.assertEqual(params["insert_at"], 1)

    def test_transcribe_runs_the_whisper_filter_and_adds_the_start_back(self):
        with tempfile.TemporaryDirectory() as folder:
            source, model = Path(folder) / "vlog.mp4", Path(folder) / "ggml-base.bin"
            source.write_bytes(b"x")
            model.write_bytes(b"model")
            commands = []

            def fake_run(command, timeout, cwd=None):
                commands.append(command)
                chain = command[command.index("-af") + 1]
                out = chain.split("destination='")[1].split("'")[0].replace("\\:", ":")
                Path(cwd, out).write_text("1\n00:00:00,500 --> 00:00:01,250\nBonjour\n", "utf-8")
                return subprocess.CompletedProcess(command, 0, b"", b"")

            meta = {"duration": 30.0, "streams": [{"type": "audio"}]}
            arguments = validate_tool("cutbridge_transcribe", {"path": str(source), "model": str(model), "language": "fr", "start": 4})
            with patch.object(media, "info", return_value=meta), patch.object(media, "_run", side_effect=fake_run), \
                    patch.object(media, "_tool", return_value="ffmpeg"):
                result = media.call(Path(folder) / "cache", "cutbridge_transcribe", arguments)
            with self.assertRaisesRegex(ToolError, "model"):
                validate_tool("cutbridge_transcribe", {"path": str(source), "model": str(Path(folder) / "missing.bin")})
        chain = commands[0][commands[0].index("-af") + 1]
        self.assertIn("whisper=model='", chain)
        self.assertIn("language=fr", chain)
        self.assertIn("format=srt", chain)
        self.assertEqual(result["cues"], [{"start": 4.5, "end": 5.25, "text": "Bonjour"}])


if __name__ == "__main__":
    unittest.main()
