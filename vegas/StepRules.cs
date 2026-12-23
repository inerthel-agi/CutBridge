using System;
using System.Collections.Generic;

namespace CutBridge.VegasConnector
{
    // The parameters of timeline steps, read and checked without any VEGAS type. Actions applies them and Preview.cs forecasts them,
    // so an edit and its forecast accept and refuse the same things, in the same words.
    internal static class StepRules
    {
        // Timecode.FromSeconds and Timecode.ToMilliseconds / 1000 as ScriptPortal.Vegas 23 build 302 computes them (read from its IL on
        // 2026-12-23): half a tick is rounded up, one tick is 100 ns. A forecast uses the same arithmetic, so its times are exact.
        internal static long Ticks(double seconds) { return (long)(seconds * 10000000.0 + 0.5); }
        internal static double Seconds(long ticks) { return ticks * 0.0001 / 1000.0; }

        private static string N(double value) { return OutputRules.N(value); }

        internal static string SplitProblem(double position, double start, double length)
        {
            double offset = position - start;
            if (offset > 0 && offset < length) return null;
            return "Split position " + N(position) + " s must be strictly inside the selected event (" + N(start) + " to " + N(start + length) + " s).";
        }

        // Why [offset, offset + duration x rate) cannot be read from a stream of `length` seconds, or null.
        internal static string SourceProblem(bool image, bool video, double length, string path, double offset, double duration, double rate)
        {
            // VEGAS stores a still's offset as -1e-7 s; anything under half a millisecond is zero.
            if (image) return Math.Abs(offset) > 0.0005 ? "Still images require source offset zero." : null;
            if (length <= 0) return "Cannot determine source duration: " + path;
            return OutputRules.SourceRangeExceeded(offset, duration, rate, length)
                ? OutputRules.SourceRangeMessage(video ? "video" : "audio", offset, duration, rate, length, path) : null;
        }

        internal static readonly string[] CurveNames = { "linear", "fast", "slow", "smooth", "sharp" };
        internal static readonly string[] InterpolationNames = { "linear", "hold", "slow", "fast", "smooth", "sharp" };
        internal static readonly string[] ResampleNames = { "project", "smart", "force", "disable", "optical_flow" };
        internal static readonly string[] CaptionNames = { "cea608", "windows_media", "text" };

        // An optional field that takes one of names; fallback when absent.
        internal static string Choice(Dictionary<string, object> p, string field, string[] names, string fallback, string refusal)
        {
            if (!p.ContainsKey(field)) return fallback;
            string value = Protocol.String(p, field);
            if (Array.IndexOf(names, value) < 0) throw new ArgumentException(refusal);
            return value;
        }

        internal static int? OptionalIndex(Dictionary<string, object> p, string field)
        {
            return p.ContainsKey(field) ? (int?)Protocol.Integer(p, field, 0, 100000, 0) : null;
        }

        internal static object[] OptionalArray(Dictionary<string, object> p, string field, int max)
        {
            return p.ContainsKey(field) ? Protocol.Array(p, field, max) : new object[0];
        }
    }

    internal class ClipStep
    {
        internal string Path, Name, Alpha;
        internal double Start, Duration, Offset, FadeIn, FadeOut;
        internal int VideoTrack, AudioTrack;
        internal bool IncludeAudio;

        internal void Read(object raw, bool insertsTrack)
        {
            Dictionary<string, object> clip = Protocol.Object(raw, "clip");
            Protocol.Keys(clip, "path", "start", "duration", "offset", "video_track", "audio_track", "include_audio", "name", "fade_in", "fade_out", "alpha");
            if (insertsTrack && clip.ContainsKey("video_track")) throw new ArgumentException("Pass insert_video_track or per-clip video_track, not both.");
            Path = Protocol.String(clip, "path");
            Start = Protocol.Number(clip, "start", 0, 2592000); Duration = Protocol.Number(clip, "duration", 0.000001, 2592000);
            Offset = Protocol.Seconds(clip, "offset", 0); FadeIn = Protocol.Seconds(clip, "fade_in", 0); FadeOut = Protocol.Seconds(clip, "fade_out", 0);
            VideoTrack = Protocol.Integer(clip, "video_track", 0, 31, 0); AudioTrack = Protocol.Integer(clip, "audio_track", 0, 31, 0);
            IncludeAudio = Protocol.Boolean(clip, "include_audio", true); Name = clip.ContainsKey("name") ? Protocol.String(clip, "name") : null;
            Alpha = clip.ContainsKey("alpha") ? Protocol.String(clip, "alpha") : null;
            if (Alpha != null && Alpha != "none" && Alpha != "straight" && Alpha != "premultiplied") throw new ArgumentException("alpha must be none, straight or premultiplied.");
            Protocol.Fades(Duration, FadeIn, FadeOut);
        }
    }

    // edit_event: the values the event would have, and which of them the call gives.
    internal sealed class EditStep
    {
        internal double Start, Duration, Offset, FadeIn, FadeOut, GainDb;
        internal bool Mute, Normalize;
        internal string CurveIn, CurveOut, Resample;
        private Dictionary<string, object> given;
        internal bool Has(string field) { return given.ContainsKey(field); }

        // offset is in source seconds, as everywhere in the protocol.
        internal static EditStep Parse(Dictionary<string, object> p, bool video, bool audio, double start, double duration, double offset,
            double fadeIn, double fadeOut, bool mute, bool normalize)
        {
            Protocol.Keys(p, "event_id", "track_index", "event_index", "start", "duration", "offset", "mute", "fade_in", "fade_out",
                "fade_in_curve", "fade_out_curve", "resample_mode", "gain_db", "normalize");
            EditStep step = new EditStep { given = p };
            step.CurveIn = StepRules.Choice(p, "fade_in_curve", StepRules.CurveNames, null, "fade_in_curve must be linear, fast, slow, smooth or sharp.");
            step.CurveOut = StepRules.Choice(p, "fade_out_curve", StepRules.CurveNames, null, "fade_out_curve must be linear, fast, slow, smooth or sharp.");
            if (p.ContainsKey("resample_mode") && !video) throw new ArgumentException("resample_mode applies to video events only.");
            step.Resample = StepRules.Choice(p, "resample_mode", StepRules.ResampleNames, null, "resample_mode must be project, smart, force, disable or optical_flow.");
            if ((p.ContainsKey("gain_db") || p.ContainsKey("normalize")) && !audio) throw new ArgumentException("gain_db and normalize apply to audio events only.");
            // VEGAS refuses a positive event gain (measured 2026-10-22: +12 dB failed): the event gain only attenuates.
            // Raise a quiet clip with normalize, then attenuate.
            step.GainDb = p.ContainsKey("gain_db") ? Protocol.Number(p, "gain_db", -60, 0) : 0;
            step.Normalize = Protocol.Boolean(p, "normalize", normalize);
            step.Start = Protocol.Seconds(p, "start", start);
            step.Duration = Protocol.Seconds(p, "duration", duration);
            step.Offset = Protocol.Seconds(p, "offset", offset);
            step.FadeIn = Protocol.Seconds(p, "fade_in", fadeIn);
            step.FadeOut = Protocol.Seconds(p, "fade_out", fadeOut);
            step.Mute = Protocol.Boolean(p, "mute", mute);
            Protocol.Fades(step.Duration, step.FadeIn, step.FadeOut);
            return step;
        }
    }

    // set_audio: gain and envelope points {seconds, dB}, cut at the project's end when a ducking release may pass it.
    internal sealed class AudioStep
    {
        internal bool HasGain, Replace;
        internal double GainDb;
        internal int DuckIntervals;
        internal List<double[]> Points;

        internal static AudioStep Parse(Dictionary<string, object> p, double projectLength)
        {
            if (!p.ContainsKey("volume_db") && !p.ContainsKey("envelope")) throw new ArgumentException("Supply volume_db and/or envelope.");
            AudioStep step = new AudioStep { HasGain = p.ContainsKey("volume_db") };
            if (step.HasGain) step.GainDb = Protocol.Number(p, "volume_db", -60, 12);
            if (!p.ContainsKey("envelope")) return step;
            step.Replace = Protocol.Boolean(p, "replace_envelope", false);
            step.Points = new List<double[]>(); double previous = -1;
            bool trim = Protocol.Boolean(p, "trim_to_project", false);   // a ducking release may pass the end of the project
            foreach (object raw in Protocol.Array(p, "envelope", 500))
            {
                Dictionary<string, object> point = Protocol.Object(raw, "envelope point");
                Protocol.Keys(point, "time", "volume_db");
                double time = Protocol.Number(point, "time", 0, 2592000);
                string problem = OutputRules.EnvelopeTimeProblem(time, previous, trim ? double.MaxValue : projectLength);
                if (problem != null) throw new ArgumentException(problem);
                step.Points.Add(new double[] { time, Protocol.Number(point, "volume_db", -60, 12) }); previous = time;
            }
            if (trim) step.Points = OutputRules.TrimDuck(step.Points, projectLength, out step.DuckIntervals);
            return step;
        }

        internal const string NeedsReplace = "The track already has volume automation; pass replace_envelope=true to replace it.";
    }

    internal sealed class MarkerStep
    {
        internal bool Replace;
        internal List<KeyValuePair<double, string>> Markers = new List<KeyValuePair<double, string>>();
        internal List<double[]> Regions = new List<double[]>();      // {start, duration}
        internal List<string> RegionLabels = new List<string>();
        internal double? Bpm;
        internal int? BeatsPerMeasure;

        internal static MarkerStep Parse(Dictionary<string, object> p)
        {
            Protocol.Keys(p, "markers", "regions", "replace", "bpm", "beats_per_measure");
            object[] markers = StepRules.OptionalArray(p, "markers", 500), regions = StepRules.OptionalArray(p, "regions", 500);
            MarkerStep step = new MarkerStep { Replace = Protocol.Boolean(p, "replace", false) };
            if (markers.Length == 0 && regions.Length == 0 && !step.Replace && !p.ContainsKey("bpm") && !p.ContainsKey("beats_per_measure"))
                throw new ArgumentException("Supply markers, regions, bpm or beats_per_measure, or replace=true to clear them.");
            foreach (object raw in markers)
            {
                Dictionary<string, object> m = Protocol.Object(raw, "marker"); Protocol.Keys(m, "time", "label");
                step.Markers.Add(new KeyValuePair<double, string>(Protocol.Number(m, "time", 0, 2592000), m.ContainsKey("label") ? Protocol.String(m, "label") : ""));
            }
            foreach (object raw in regions)
            {
                Dictionary<string, object> r = Protocol.Object(raw, "region"); Protocol.Keys(r, "start", "duration", "label");
                step.Regions.Add(new double[] { Protocol.Number(r, "start", 0, 2592000), Protocol.Number(r, "duration", 0.001, 2592000) });
                step.RegionLabels.Add(r.ContainsKey("label") ? Protocol.String(r, "label") : "");
            }
            if (p.ContainsKey("bpm")) step.Bpm = Protocol.Number(p, "bpm", 20, 400);
            if (p.ContainsKey("beats_per_measure")) step.BeatsPerMeasure = Protocol.Integer(p, "beats_per_measure", 1, 32, 4);
            return step;
        }
    }

    internal sealed class CaptionStep
    {
        internal bool Replace;
        internal List<double> Times = new List<double>();
        internal List<string> Kinds = new List<string>(), Texts = new List<string>();

        internal static CaptionStep Parse(Dictionary<string, object> p)
        {
            Protocol.Keys(p, "captions", "replace");
            CaptionStep step = new CaptionStep { Replace = Protocol.Boolean(p, "replace", false) };
            foreach (object raw in StepRules.OptionalArray(p, "captions", 2000))
            {
                Dictionary<string, object> caption = Protocol.Object(raw, "caption"); Protocol.Keys(caption, "time", "text", "kind");
                step.Kinds.Add(StepRules.Choice(caption, "kind", StepRules.CaptionNames, "cea608", "kind must be cea608, windows_media or text."));
                step.Times.Add(Protocol.Number(caption, "time", 0, 2592000)); step.Texts.Add(Protocol.String(caption, "text"));
            }
            if (step.Times.Count == 0 && !step.Replace) throw new ArgumentException("Supply captions, or replace=true to clear them.");
            return step;
        }
    }

    // Keyframes of pan/crop ({time, x, y, width, height}, from the event start) or of track motion (timeline seconds).
    internal sealed class BoxStep
    {
        internal bool Replace;
        internal List<double[]> Keys = new List<double[]>();
        internal List<string> Interpolations = new List<string>();

        internal static BoxStep Parse(Dictionary<string, object> p, int max, double duration)
        {
            BoxStep step = new BoxStep { Replace = Protocol.Boolean(p, "replace", false) };
            double previous = -1;
            foreach (object raw in StepRules.OptionalArray(p, "keyframes", max))
            {
                Dictionary<string, object> key = Protocol.Object(raw, "keyframe");
                Protocol.Keys(key, "time", "x", "y", "width", "height", "interpolation");
                double time = Protocol.Number(key, "time", 0, 2592000);
                string problem = OutputRules.KeyframeTimeProblem(step.Keys.Count, time, previous, duration);
                if (problem != null) throw new ArgumentException(problem);
                step.Interpolations.Add(StepRules.Choice(key, "interpolation", StepRules.InterpolationNames, "linear",
                    "interpolation must be linear, hold, slow, fast, smooth or sharp."));
                step.Keys.Add(new double[] { time, Protocol.Number(key, "x", -100000, 100000), Protocol.Number(key, "y", -100000, 100000),
                    Protocol.Number(key, "width", 1, 100000), Protocol.Number(key, "height", 1, 100000) });
                previous = time;
            }
            return step;
        }
    }

    internal sealed class VelocityStep
    {
        internal bool Replace;
        internal List<double[]> Points = new List<double[]>();     // {seconds from the event start, speed}
        internal List<string> Curves = new List<string>();

        internal static VelocityStep Parse(Dictionary<string, object> p, double duration)
        {
            VelocityStep step = new VelocityStep { Replace = Protocol.Boolean(p, "replace", false) };
            double previous = -1;
            foreach (object raw in Protocol.Array(p, "points", 64))
            {
                Dictionary<string, object> point = Protocol.Object(raw, "point"); Protocol.Keys(point, "time", "speed", "curve");
                double time = Protocol.Number(point, "time", 0, 2592000);
                string problem = OutputRules.KeyframeTimeProblem(step.Points.Count, time, previous, duration);
                if (problem != null) throw new ArgumentException(problem.Replace("keyframe", "point").Replace("Keyframe", "Point"));
                step.Curves.Add(StepRules.Choice(point, "curve", StepRules.CurveNames, "linear", "curve must be linear, fast, slow, smooth or sharp."));
                step.Points.Add(new double[] { time, Protocol.Number(point, "speed", -1, 10) }); previous = time;
            }
            return step;
        }

        internal static string RateProblem(double rate)
        {
            return Math.Abs(rate - 1) > 1e-9 ? "The event plays at " + OutputRules.N(rate) + "x: set its speed to 1 with set_event_speed before adding a ramp." : null;
        }

        internal const string NeedsVideoFile = "A speed ramp needs a video file under the event.", NeedsReplace = "The event already has a speed ramp; pass replace=true to replace it.";

        // The speed at a time, as {lowest, highest} possible: exact on a linear stretch and after the last point; between two points of
        // another curve only VEGAS knows the shape, which stays between them.
        private double[] Speeds(double time)
        {
            int at = 0;
            while (at + 1 < Points.Count && Points[at + 1][0] <= time) at++;
            if (at + 1 >= Points.Count) return new double[] { Points[at][1], Points[at][1] };
            double from = Points[at][1], to = Points[at + 1][1];
            if (Curves[at] != "linear") return new double[] { Math.Min(from, to), Math.Max(from, to) };
            double value = from + (to - from) * (time - Points[at][0]) / (Points[at + 1][0] - Points[at][0]);
            return new double[] { value, value };
        }

        // Whether the ramp stays in its source, by the connector's own sampling (OutputRules.VelocityReach): null when it does whatever
        // VEGAS's curves are, a refusal when it cannot; uncertain when it depends on the shape of a curve.
        internal string SourceProblem(double offset, double duration, double sourceLength, double frame, out bool uncertain)
        {
            int count = (int)Math.Min(20000, Math.Ceiling(duration * 120));
            double step = duration / count;
            List<double> low = new List<double>(), high = new List<double>();
            for (int i = 0; i <= count; i++) { double[] speeds = Speeds(i * step); low.Add(speeds[0]); high.Add(speeds[1]); }
            double[] slow = OutputRules.VelocityReach(low, step), fast = OutputRules.VelocityReach(high, step);
            string surely = OutputRules.VelocityProblem(offset, fast[0], slow[1], sourceLength, frame);
            uncertain = surely == null && OutputRules.VelocityProblem(offset, slow[0], fast[1], sourceLength, frame) != null;
            return surely;
        }
    }

    internal sealed class GeneratedStep
    {
        internal string Kind, Name, Preset, Rtf;
        internal double Start, Duration;
        internal int Track;
        internal int? InsertAt;
        internal object[] Parameters;

        internal static GeneratedStep Parse(Dictionary<string, object> p)
        {
            Protocol.Keys(p, "kind", "start", "duration", "video_track", "insert_at", "name", "text", "font", "size", "preset", "parameters");
            GeneratedStep step = new GeneratedStep { Kind = Protocol.String(p, "kind") };
            if (step.Kind != "text" && step.Kind != "solid") throw new ArgumentException("kind must be text or solid.");
            if (p.ContainsKey("video_track") && p.ContainsKey("insert_at")) throw new ArgumentException("Pass video_track or insert_at, not both.");
            step.Start = Protocol.Number(p, "start", 0, 2592000); step.Duration = Protocol.Number(p, "duration", 0.001, 86400);
            step.Track = Protocol.Integer(p, "video_track", 0, 31, 0); step.InsertAt = StepRules.OptionalIndex(p, "insert_at");
            step.Preset = p.ContainsKey("preset") ? Protocol.String(p, "preset") : null;
            if (step.Kind == "text")
                step.Rtf = OutputRules.TitleRtf(Protocol.String(p, "text"), p.ContainsKey("font") ? Protocol.String(p, "font") : null, p.ContainsKey("size") ? Protocol.Number(p, "size", 4, 500) : 48);
            else if (p.ContainsKey("text") || p.ContainsKey("font") || p.ContainsKey("size")) throw new ArgumentException("text, font and size apply to kind text only.");
            step.Parameters = StepRules.OptionalArray(p, "parameters", 32);
            step.Name = p.ContainsKey("name") ? Protocol.String(p, "name") : (step.Kind == "text" ? "Title" : "Solid");
            return step;
        }

        internal string Generator { get { return Kind == "text" ? "Titles & Text" : "Solid Color"; } }
    }

    internal sealed class SubtitleStep
    {
        internal string Font, Name;
        internal double Size;
        internal int? Track, InsertAt;
        internal object[] Parameters;
        internal List<double[]> Spans = new List<double[]>();      // {start, end}
        internal List<string> Texts = new List<string>();

        internal static SubtitleStep Parse(Dictionary<string, object> p)
        {
            Protocol.Keys(p, "cues", "video_track", "insert_at", "font", "size", "parameters", "name");
            if (p.ContainsKey("video_track") && p.ContainsKey("insert_at")) throw new ArgumentException("Pass video_track (existing) or insert_at (new track position), not both.");
            SubtitleStep step = new SubtitleStep { InsertAt = StepRules.OptionalIndex(p, "insert_at") };
            if (p.ContainsKey("video_track")) step.Track = Protocol.Integer(p, "video_track", 0, 31, 0);
            step.Font = p.ContainsKey("font") ? Protocol.String(p, "font") : null;
            step.Size = p.ContainsKey("size") ? Protocol.Number(p, "size", 4, 500) : 48;
            step.Parameters = StepRules.OptionalArray(p, "parameters", 32);
            step.Name = p.ContainsKey("name") ? Protocol.String(p, "name") : "Subtitle";
            foreach (object item in Protocol.Array(p, "cues", 500))
            {
                Dictionary<string, object> cue = Protocol.Object(item, "cue"); Protocol.Keys(cue, "start", "duration", "text");
                double start = Protocol.Number(cue, "start", 0, 2592000);
                step.Spans.Add(new double[] { start, start + Protocol.Number(cue, "duration", 0.001, 86400) });
                step.Texts.Add(Protocol.String(cue, "text"));
            }
            return step;
        }
    }

    // ripple: the request in ticks; the plan itself is RipplePlanner's.
    internal sealed class RippleStep
    {
        internal long Start, Delta;
        internal bool CloseGap;
        internal HashSet<int> Tracks;      // null: every track, with markers, regions and captions

        internal static RippleStep Parse(Dictionary<string, object> p)
        {
            Protocol.Keys(p, "start", "delta", "close_gap", "track_indices");
            RippleStep step = new RippleStep { CloseGap = Protocol.Boolean(p, "close_gap", false) };
            if (step.CloseGap && p.ContainsKey("delta")) throw new ArgumentException("Pass delta or close_gap, not both.");
            step.Start = (long)Math.Round(Protocol.Number(p, "start", 0, 2592000) * RipplePlanner.PerSecond);
            step.Delta = step.CloseGap ? 0 : (long)Math.Round(Protocol.Number(p, "delta", -2592000, 2592000) * RipplePlanner.PerSecond);
            if (!step.CloseGap && step.Delta == 0) throw new ArgumentException("delta must not be zero; or pass close_gap: true.");
            step.Tracks = p.ContainsKey("track_indices") ? Protocol.Indices(p, "track_indices", 256) : null;
            return step;
        }
    }
}
