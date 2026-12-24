using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;

namespace CutBridge.VegasConnector
{
    // Sequence protection, connector side (docs/safety-model.md). No VEGAS type appears here. A protected range is described as text, axis by
    // axis (ProtectedView): from the forecast's copy of the timeline before and after each step, so that a write is refused before it
    // changes anything, and from VEGAS itself before and after the edit, so that what the forecast does not model is caught as well.
    // One comparison (Compare) serves both. An influence that nobody can describe counts as touching.

    internal static class ProtectionAxis
    {
        internal const string Timing = "timing", Content = "content", Audio = "audio", Visual = "visual", Unknown = "unknown";
    }

    // A protected range: half-open ticks, optional track indices and event IDs (null: every one).
    internal sealed class ProtectionRule
    {
        internal const int MaxRules = 32;
        internal static readonly string[] Modes = { "locked", "timing_locked", "visual_locked", "audio_locked", "content_locked", "review_required" };
        private static readonly Regex IdText = new Regex("^[A-Za-z0-9_.-]{1,64}$", RegexOptions.CultureInvariant);
        private static readonly Regex EventIdText = new Regex("^[0-9]{1,19}$", RegexOptions.CultureInvariant);

        internal string Id, Mode, Label;
        internal long Start, End;
        internal HashSet<int> Tracks;
        internal HashSet<string> EventIds;

        internal HashSet<string> Axes { get { return axes ?? (axes = AxesOf(Mode)); } }
        private HashSet<string> axes;

        // The same rule bound again. Content that may move has no fixed place; track indices and event IDs change when a project is opened again.
        internal bool Same(ProtectionRule other) { return Id == other.Id && Mode == other.Mode && (Mode == "content_locked" || Start == other.Start && End == other.End); }

        internal static HashSet<string> AxesOf(string mode)
        {
            switch (mode)
            {
                case "locked": return new HashSet<string> { ProtectionAxis.Timing, ProtectionAxis.Content, ProtectionAxis.Audio, ProtectionAxis.Visual };
                case "timing_locked": return new HashSet<string> { ProtectionAxis.Timing };
                case "visual_locked": return new HashSet<string> { ProtectionAxis.Visual };
                case "audio_locked": return new HashSet<string> { ProtectionAxis.Audio };
                case "content_locked": return new HashSet<string> { ProtectionAxis.Content };
                case "review_required": return new HashSet<string> { ProtectionAxis.Timing, ProtectionAxis.Content, ProtectionAxis.Audio, ProtectionAxis.Visual };
                default: throw new ArgumentException("Unknown protection mode " + mode + ". This connector knows: " + String.Join(", ", Modes) + ".");
            }
        }

        // One rule of a bind_protection request. Unknown keys and modes are refused, never ignored.
        internal static ProtectionRule Parse(Dictionary<string, object> p)
        {
            Protocol.Keys(p, "id", "mode", "start", "end", "track_indices", "event_ids", "label");
            ProtectionRule rule = new ProtectionRule();
            rule.Id = Protocol.String(p, "id");
            if (!IdText.IsMatch(rule.Id)) throw new ArgumentException("Rule id must be 1 to 64 letters, digits, '_', '.' or '-'.");
            rule.Mode = Protocol.String(p, "mode");
            AxesOf(rule.Mode);
            double start = Protocol.Number(p, "start", 0, 2592000), end = Protocol.Number(p, "end", 0, 2592000);
            if (end <= start) throw new ArgumentException("Rule " + rule.Id + ": end must be later than start.");
            rule.Start = StepRules.Ticks(start); rule.End = StepRules.Ticks(end);
            if (p.ContainsKey("track_indices")) rule.Tracks = Protocol.Indices(p, "track_indices", 256);
            if (p.ContainsKey("event_ids"))
            {
                rule.EventIds = new HashSet<string>();
                foreach (object raw in Protocol.Array(p, "event_ids", 256))
                {
                    string text = raw as string;
                    if (text == null || !EventIdText.IsMatch(text)) throw new ArgumentException("Rule " + rule.Id + ": event_ids must be decimal event IDs.");
                    rule.EventIds.Add(text);
                }
            }
            if (p.ContainsKey("label"))
            {
                rule.Label = Protocol.String(p, "label");
                if (rule.Label.Length > 120) throw new ArgumentException("Rule label is longer than 120 characters.");
            }
            return rule;
        }

        // The rules of one request: at most MaxRules, distinct IDs.
        internal static List<ProtectionRule> ParseAll(object[] raw)
        {
            if (raw.Length > MaxRules) throw new ArgumentException("At most " + MaxRules + " protection rules.");
            List<ProtectionRule> rules = new List<ProtectionRule>();
            HashSet<string> ids = new HashSet<string>();
            foreach (object item in raw)
            {
                ProtectionRule rule = Parse(Protocol.Object(item, "rule"));
                if (!ids.Add(rule.Id)) throw new ArgumentException("Protection rule " + rule.Id + " is listed twice.");
                rules.Add(rule);
            }
            return rules;
        }

        internal bool Overlaps(long start, long end) { return start < End && end > Start; }
    }

    // Every action the connector accepts, and how protection treats it. ProtectionTests fails for an action without an entry.
    internal static class ProtectionActions
    {
        internal const string Enforce = "enforce", Recovery = "recovery", Refuse = "refuse", Read = "read";
        private static readonly Dictionary<string, string> classes = Build();

        private static Dictionary<string, string> Build()
        {
            Dictionary<string, string> map = new Dictionary<string, string>();
            foreach (string action in new[] { "get_project", "list_renderers", "list_effects", "probe_media", "preflight", "preview_batch", "snapshot", "render", "generate_proxies",
                "bind_protection", "protection_status" })
                map[action] = Read;
            foreach (string action in new[] { "split_event", "delete_event", "edit_event", "ripple", "set_audio", "add_clips", "replace_media", "set_markers",
                "set_captions", "add_subtitles", "set_event_speed", "set_event_motion", "set_event_velocity", "set_track_motion", "add_effect", "set_effect",
                "remove_effect", "set_transition", "add_generated", "add_adjustment_track", "preview_effect", "batch" })
                map[action] = Enforce;
            foreach (string action in new[] { "undo_last", "new_project", "open_project", "save_project" }) map[action] = Recovery;
            foreach (string action in new[] { "set_project", "merge_project" }) map[action] = Refuse;
            return map;
        }

        internal static string Class(string action)
        {
            string value;
            return action != null && classes.TryGetValue(action, out value) ? value : null;
        }

        internal static IEnumerable<string> Classified { get { return classes.Keys; } }

    }

    // Numbers and strings written as Python writes them, so that a Python caller reproduces every digest below.
    internal static class ProtectionDigest
    {
        // json.dumps(steps, sort_keys=True, separators=(",", ":"), ensure_ascii=True) of [{"action", "params"}] for the request's steps,
        // hashed as UTF-8: the lowercase hex SHA-256. Integers as decimal; other numbers as Python's float repr.
        internal static string Steps(IList<Dictionary<string, object>> steps)
        {
            List<object> pairs = new List<object>();
            foreach (Dictionary<string, object> step in steps)
            {
                object p;
                Dictionary<string, object> pair = new Dictionary<string, object> { { "action", step["action"] } };
                pair["params"] = step.TryGetValue("params", out p) ? p : new Dictionary<string, object>();
                pairs.Add(pair);
            }
            return Sha256(Canonical(pairs.ToArray()));
        }

        internal static string Canonical(object value)
        {
            StringBuilder text = new StringBuilder();
            Write(text, value);
            return text.ToString();
        }

        internal static string Sha256(string text)
        {
            using (SHA256 sha = SHA256.Create())
            {
                byte[] hash = sha.ComputeHash(new UTF8Encoding(false).GetBytes(text));
                StringBuilder hex = new StringBuilder(64);
                foreach (byte b in hash) hex.Append(b.ToString("x2", CultureInfo.InvariantCulture));
                return hex.ToString();
            }
        }

        private static void Write(StringBuilder text, object value)
        {
            if (value == null) text.Append("null");
            else if (value is bool) text.Append((bool)value ? "true" : "false");
            else if (value is string) Quote(text, (string)value);
            else if (value is int || value is long) text.Append(Convert.ToInt64(value, CultureInfo.InvariantCulture).ToString(CultureInfo.InvariantCulture));
            else if (value is decimal) text.Append(Float(Double.Parse(((decimal)value).ToString(CultureInfo.InvariantCulture), CultureInfo.InvariantCulture)));   // Convert.ToDouble rounds a 17-digit decimal twice
            else if (value is double || value is float) text.Append(Float(Convert.ToDouble(value, CultureInfo.InvariantCulture)));
            else if (value is Dictionary<string, object>)
            {
                Dictionary<string, object> map = (Dictionary<string, object>)value;
                List<string> keys = new List<string>(map.Keys);
                keys.Sort(StringComparer.Ordinal);
                text.Append('{');
                for (int i = 0; i < keys.Count; i++)
                {
                    if (i > 0) text.Append(',');
                    Quote(text, keys[i]); text.Append(':'); Write(text, map[keys[i]]);
                }
                text.Append('}');
            }
            else if (value is object[])
            {
                object[] items = (object[])value;
                text.Append('[');
                for (int i = 0; i < items.Length; i++) { if (i > 0) text.Append(','); Write(text, items[i]); }
                text.Append(']');
            }
            else throw new ArgumentException("A protected step holds a value that cannot be compared.");
        }

        // As Python's json with ensure_ascii: every character outside space to ~ is \uXXXX in lowercase hex.
        private static void Quote(StringBuilder text, string value)
        {
            text.Append('"');
            foreach (char c in value)
            {
                switch (c)
                {
                    case '"': text.Append("\\\""); break;
                    case '\\': text.Append("\\\\"); break;
                    case '\n': text.Append("\\n"); break;
                    case '\r': text.Append("\\r"); break;
                    case '\t': text.Append("\\t"); break;
                    case '\b': text.Append("\\b"); break;
                    case '\f': text.Append("\\f"); break;
                    default:
                        if (c < 0x20 || c > 0x7e) text.Append("\\u").Append(((int)c).ToString("x4", CultureInfo.InvariantCulture));
                        else text.Append(c);
                        break;
                }
            }
            text.Append('"');
        }

        // Python's repr of a finite float: the shortest digits that read back exactly; fixed notation for exponents -4 to 15, else scientific.
        internal static string Float(double value)
        {
            if (Double.IsNaN(value) || Double.IsInfinity(value)) throw new ArgumentException("A protected step holds a number that is not finite.");
            if (value == 0) return 1 / value < 0 ? "-0.0" : "0.0";
            string sign = value < 0 ? "-" : "";
            double magnitude = Math.Abs(value);
            string shortest = null;
            for (int digits = 1; digits <= 17 && shortest == null; digits++)
            {
                string text = magnitude.ToString("E" + (digits - 1), CultureInfo.InvariantCulture);
                if (Double.Parse(text, NumberStyles.Float, CultureInfo.InvariantCulture) == magnitude) shortest = text;
            }
            int at = shortest.IndexOf('E');
            string mantissa = shortest.Substring(0, at).Replace(".", "").TrimEnd('0');
            if (mantissa.Length == 0) mantissa = "0";
            int exponent = Int32.Parse(shortest.Substring(at + 1), NumberStyles.AllowLeadingSign, CultureInfo.InvariantCulture);
            if (exponent >= -4 && exponent < 16)
            {
                string body;
                if (exponent < 0) body = "0." + new string('0', -exponent - 1) + mantissa;
                else if (mantissa.Length <= exponent + 1) body = mantissa + new string('0', exponent + 1 - mantissa.Length) + ".0";
                else body = mantissa.Substring(0, exponent + 1) + "." + mantissa.Substring(exponent + 1);
                return sign + body;
            }
            string scientific = mantissa.Substring(0, 1) + (mantissa.Length > 1 ? "." + mantissa.Substring(1) : "");
            return sign + scientific + "e" + (exponent < 0 ? "-" : "+") + Math.Abs(exponent).ToString("00", CultureInfo.InvariantCulture);
        }
    }

    // ---- The timeline as protection compares it ------------------------------------------------------------------------------------

    // What only VEGAS can tell about an event: parameters, keyframes, curves. The forecast leaves it empty.
    internal sealed class SceneMore
    {
        internal string Content = "", Look = "", FadeIn = "", FadeOut = "";
        internal bool Anchored;                  // keyframes or effects whose times count from the event's start
    }

    internal sealed class SceneEvent
    {
        internal string Key;                     // its VEGAS ID, or "$step.n" for one a step would make
        internal bool Video, Mute, AnchorKnown = true, FadeInKnown = true, TransitionIn, TransitionOut;
        internal long Start, End, Anchor, Group, FadeIn, FadeOut;      // ticks; Anchor: where the source's zero falls on the timeline (in event time)
        internal double Rate = 1;
        internal Func<SceneMore> Read;
        private SceneMore more;
        internal SceneMore More { get { return more ?? (more = Read == null ? new SceneMore() : Read()); } }
    }

    // A point of an envelope, or a key of a track's motion (Value: everything the key sets).
    internal sealed class SceneKey
    {
        internal long X; internal string Value, Curve = "";
    }

    internal sealed class SceneCurve
    {
        internal string Name = "", Neutral;      // Neutral: the value that is the same as having no curve; null when there is none
        internal List<SceneKey> Keys = new List<SceneKey>();
    }

    internal sealed class SceneTrack
    {
        internal string Key, Name;
        internal bool Video, Adjustment;
        internal bool Acts;                      // an adjustment track with an effect changes every picture below it
        internal string Look = "";               // settings of the whole track
        internal Func<string> Read;              // the settings only VEGAS can tell (effects, composite mode); null in a forecast
        internal List<SceneCurve> Curves = new List<SceneCurve>();
        internal List<SceneEvent> Events = new List<SceneEvent>();
    }

    // Tracks have no identity of their own in VEGAS: one is recognised by the events it holds, then by its type, name and place.
    internal sealed class TrackKeys
    {
        private sealed class Known { internal string Key, Name; internal bool Video; internal int Index; internal HashSet<string> Events; }
        private List<Known> known = new List<Known>();
        private int next;

        internal void Assign(List<SceneTrack> tracks)
        {
            List<Known> now = new List<Known>(), left = new List<Known>(known);
            Known[] chosen = new Known[tracks.Count];
            for (int pass = 0; pass < 3; pass++)
                for (int i = 0; i < tracks.Count; i++)
                {
                    if (chosen[i] != null) continue;
                    SceneTrack track = tracks[i]; Known best = null; int shared = 0;
                    foreach (Known item in left)
                    {
                        if (item.Video != track.Video) continue;
                        if (pass == 0)
                        {
                            int count = 0;
                            foreach (SceneEvent ev in track.Events) if (item.Events.Contains(ev.Key)) count++;
                            if (count > shared) { shared = count; best = item; }
                        }
                        // An empty side only: a track full of other events is another track, whatever its name.
                        else if ((item.Events.Count == 0 || track.Events.Count == 0) && item.Name == track.Name && (pass == 2 || item.Index == i)) { best = item; break; }
                    }
                    if (best != null) { chosen[i] = best; left.Remove(best); }
                }
            for (int i = 0; i < tracks.Count; i++)
            {
                SceneTrack track = tracks[i];
                Known item = new Known { Key = chosen[i] != null ? chosen[i].Key : "T" + next++, Name = track.Name, Video = track.Video, Index = i, Events = new HashSet<string>() };
                foreach (SceneEvent ev in track.Events) item.Events.Add(ev.Key);
                track.Key = item.Key; now.Add(item);
            }
            known = now;
        }
    }

    // What one rule covers now: its tracks by key, its events by ID, and, for content that may move, the events it was bound to.
    internal sealed class ProtectedScope
    {
        internal ProtectionRule Rule;
        internal HashSet<string> Tracks;         // null: every track
        internal HashSet<string> Bound;          // content_locked: the events it follows wherever they go
        internal bool Picture;                   // the rule protects a picture, so every layer in its range counts
        internal Dictionary<string, long[]> Spans = new Dictionary<string, long[]>();      // Bound only: from its first to its last event, per track

        internal static ProtectedScope Of(ProtectionRule rule, List<SceneTrack> tracks)
        {
            ProtectedScope scope = new ProtectedScope { Rule = rule };
            if (rule.Tracks != null)
            {
                scope.Tracks = new HashSet<string>();
                foreach (int index in rule.Tracks)
                {
                    if (index >= tracks.Count) throw new ArgumentException("Rule " + rule.Id + ": track " + index + " does not exist. Nothing was bound.");
                    scope.Tracks.Add(tracks[index].Key);
                }
            }
            if (rule.EventIds != null)
                foreach (string id in rule.EventIds)
                    if (!tracks.Exists(delegate (SceneTrack track) { return track.Events.Exists(delegate (SceneEvent ev) { return ev.Key == id; }); }))
                        throw new ArgumentException("Rule " + rule.Id + ": event " + id + " is not on the timeline. Nothing was bound.");
            bool movable = rule.Mode == "content_locked";
            if (movable) scope.Bound = new HashSet<string>();
            foreach (SceneTrack track in tracks)
            {
                if (!scope.On(track)) continue;
                if (track.Video && rule.EventIds == null) scope.Picture = true;
                foreach (SceneEvent ev in track.Events)
                {
                    if (rule.EventIds != null && !rule.EventIds.Contains(ev.Key)) continue;
                    if (rule.EventIds != null && track.Video) scope.Picture = true;
                    if (movable && (rule.EventIds != null || rule.Overlaps(ev.Start, ev.End))) scope.Bound.Add(ev.Key);
                }
            }
            scope.Picture &= rule.Axes.Contains(ProtectionAxis.Visual);
            return scope;
        }

        internal bool On(SceneTrack track) { return Tracks == null || Tracks.Contains(track.Key); }

        // Follows the bound events to where they are now; the rule's range is told from there.
        internal void Follow(List<SceneTrack> tracks)
        {
            Spans.Clear();
            long first = Int64.MaxValue, last = Int64.MinValue;
            foreach (SceneTrack track in tracks)
                foreach (SceneEvent ev in track.Events)
                {
                    if (!Bound.Contains(ev.Key)) continue;
                    long[] span;
                    if (!Spans.TryGetValue(track.Key, out span)) Spans[track.Key] = span = new long[] { ev.Start, ev.End };
                    span[0] = Math.Min(span[0], ev.Start); span[1] = Math.Max(span[1], ev.End);
                    first = Math.Min(first, ev.Start); last = Math.Max(last, ev.End);
                }
            if (last > first) { Rule.Start = first; Rule.End = last; }
        }
    }

    // One event or one track as a protected range shows it. Equal texts: the same thing to who watches or listens to the range.
    internal sealed class ViewItem
    {
        internal string Key, Track;
        internal bool Video, Own, Layer;         // Own: inside the rule's tracks and events. Otherwise it only takes part in the picture. Layer: a track's settings
        internal string Timing = "", Content = "", Look = "";
        internal string Ties = "", Marks = "";   // Ties: content told by event IDs, valid in this session only. Marks: the same without IDs, for the digest
        internal Dictionary<string, string> Sync;    // a sound's offset from each picture it is grouped with
        internal long FadeInEnd, FadeOutStart;   // for a step that names a fade the model does not hold
    }

    internal static class ProtectedView
    {
        internal static string T(long ticks) { return ticks.ToString(CultureInfo.InvariantCulture); }
        internal static string R(double value) { return value.ToString("R", CultureInfo.InvariantCulture); }

        // The forecast's copy as a scene. What it does not model (gain, curves, parameters) is judged from the step itself: ProtectionPolicy.Named.
        internal static List<SceneTrack> Scene(PreviewProject project, Dictionary<PreviewTrack, string> keys)
        {
            List<SceneTrack> tracks = new List<SceneTrack>();
            foreach (PreviewTrack track in project.Tracks)
            {
                string key;
                if (!keys.TryGetValue(track, out key)) keys[track] = key = "T" + keys.Count;
                SceneTrack item = new SceneTrack
                {
                    Key = key, Name = track.Name, Video = track.Video, Adjustment = track.Adjustment,
                    Acts = track.Adjustment && (track.Chain != null ? track.Chain.Count > 0 : track.Live >= 0),
                    Look = (track.Mute ? "1" : "0") + (track.Blends ? "1" : "0") + (track.HasMotion ? "1" : "0") + "|" + R(track.Level) + "|" + R(track.Volume)
                };
                foreach (PreviewEnvelope envelope in track.Envelopes)
                    item.Curves.Add(new SceneCurve { Name = envelope.Volume ? "volume" : "other", Neutral = envelope.Volume ? R(envelope.Neutral) : null,
                        Keys = envelope.Points.ConvertAll(delegate (PreviewPoint point) { return new SceneKey { X = point.X, Value = R(point.Y), Curve = T(point.Curve) }; }) });
                SceneCurve motion = new SceneCurve { Name = "motion" };
                foreach (long time in track.MotionKeys) motion.Keys.Add(new SceneKey { X = time, Value = T(motion.Keys.Count) });
                item.Curves.Add(motion);
                foreach (PreviewEvent ev in track.Events)
                    item.Events.Add(new SceneEvent
                    {
                        Key = ev.Label ?? T(ev.Id), Video = ev.Video, Mute = ev.Mute, Start = ev.Start, End = ev.End, Anchor = ev.Anchor, AnchorKnown = ev.OffsetKnown, Rate = ev.Rate,
                        Group = ev.Group, FadeIn = ev.Shown, FadeInKnown = ev.ShownKnown, FadeOut = ev.FadeOut, TransitionIn = ev.TransitionIn, TransitionOut = ev.TransitionOut
                    });
                tracks.Add(item);
            }
            return tracks;
        }

        // The part of a curve that decides its values inside [start, end): the points inside and the nearest one on each side. A level that
        // does not change there is one value, so that points written outside a steady stretch do not count as touching it.
        internal static string Inside(List<SceneKey> keys, long start, long end)
        {
            if (keys.Count == 0) return "-";
            List<SceneKey> sorted = new List<SceneKey>(keys), part = new List<SceneKey>();
            sorted.Sort(delegate (SceneKey a, SceneKey b) { return a.X.CompareTo(b.X); });
            SceneKey before = null, after = null;
            foreach (SceneKey key in sorted)
            {
                if (key.X <= start) before = key;
                else if (key.X < end) part.Add(key);
                else { after = key; break; }
            }
            if (before != null) part.Insert(0, before);
            if (after != null) part.Add(after);
            if (part.TrueForAll(delegate (SceneKey key) { return key.Value == part[0].Value; })) return "=" + part[0].Value;
            StringBuilder text = new StringBuilder();
            foreach (SceneKey key in part) text.Append(key.X).Append(':').Append(key.Value).Append(key == after ? "" : key.Curve).Append(';');
            return text.ToString();
        }

        internal static List<ViewItem> Of(List<SceneTrack> scene, ProtectedScope scope)
        {
            return scope.Bound != null ? Movable(scene, scope) : Fixed(scene, scope);
        }

        private static List<ViewItem> Fixed(List<SceneTrack> scene, ProtectedScope scope)
        {
            ProtectionRule rule = scope.Rule;
            List<ViewItem> items = new List<ViewItem>();
            bool sound = rule.Axes.Contains(ProtectionAxis.Audio);
            foreach (SceneTrack track in scene)
            {
                bool on = scope.On(track), any = false;
                foreach (SceneEvent ev in track.Events)
                {
                    if (!rule.Overlaps(ev.Start, ev.End)) continue;
                    bool own = on && (rule.EventIds == null || rule.EventIds.Contains(ev.Key));
                    if (!own && !(track.Video && scope.Picture)) continue;
                    any = true;
                    SceneMore more = ev.More;
                    string start = more.Anchored ? "@" + T(ev.Start) : "";
                    ViewItem item = new ViewItem
                    {
                        Key = ev.Key, Track = track.Key, Video = track.Video, Own = own, Timing = T(Math.Max(ev.Start, rule.Start)) + "-" + T(Math.Min(ev.End, rule.End)),
                        Content = (ev.AnchorKnown ? T(ev.Anchor) : "?") + "|" + R(ev.Rate) + "|" + more.Content + start,
                        FadeInEnd = ev.Start + ev.FadeIn, FadeOutStart = ev.End - ev.FadeOut
                    };
                    StringBuilder look = new StringBuilder(ev.Mute ? "1|" : "0|").Append(more.Look).Append(start);
                    if (!ev.FadeInKnown) look.Append("|in?");
                    else if (ev.FadeIn > 0 && rule.Overlaps(ev.Start, item.FadeInEnd)) look.Append("|in").Append(ev.Start).Append('+').Append(ev.FadeIn).Append(ev.TransitionIn ? "t" : "").Append(more.FadeIn);
                    if (ev.FadeOut > 0 && rule.Overlaps(item.FadeOutStart, ev.End)) look.Append("|out").Append(ev.End).Append('-').Append(ev.FadeOut).Append(ev.TransitionOut ? "t" : "").Append(more.FadeOut);
                    item.Look = look.ToString();
                    if (sound && own && !track.Video && ev.Group != 0) item.Sync = SyncOf(scene, ev);
                    items.Add(item);
                }
                if (!(track.Video ? scope.Picture && (any || track.Acts) : sound && any)) continue;
                StringBuilder settings = new StringBuilder(track.Look).Append(track.Read == null ? "" : track.Read());
                foreach (SceneCurve curve in track.Curves)
                {
                    string inside = Inside(curve.Keys, rule.Start, rule.End);
                    if (inside != "-" && inside != "=" + curve.Neutral) settings.Append('|').Append(curve.Name).Append(inside);
                }
                items.Add(new ViewItem { Key = "track " + track.Key, Track = track.Key, Video = track.Video, Layer = true, Own = on && any, Look = settings.ToString(), Marks = track.Acts ? "a" : "" });
            }
            return items;
        }

        private static Dictionary<string, string> SyncOf(List<SceneTrack> scene, SceneEvent sound)
        {
            Dictionary<string, string> sync = new Dictionary<string, string>();
            foreach (SceneTrack track in scene)
                if (track.Video)
                    foreach (SceneEvent ev in track.Events)
                        if (ev.Group == sound.Group)
                            sync[ev.Key] = ev.AnchorKnown && sound.AnchorKnown ? T(ev.Anchor - sound.Anchor) + "/" + R(ev.Rate) : "?";
            return sync;
        }

        // Content that may move as it is: each bound event's source range and speed, the order on its track and what is grouped with what.
        private static List<ViewItem> Movable(List<SceneTrack> scene, ProtectedScope scope)
        {
            List<ViewItem> items = new List<ViewItem>();
            Dictionary<long, List<string>> groups = new Dictionary<long, List<string>>();
            foreach (SceneTrack track in scene)
                foreach (SceneEvent ev in track.Events)
                    if (ev.Group != 0 && scope.Bound.Contains(ev.Key))
                    {
                        List<string> members;
                        if (!groups.TryGetValue(ev.Group, out members)) groups[ev.Group] = members = new List<string>();
                        members.Add(ev.Key);
                    }
            List<long> numbered = new List<long>();
            foreach (SceneTrack track in scene)
            {
                long first = Int64.MaxValue, last = Int64.MinValue;
                foreach (SceneEvent ev in track.Events)
                    if (scope.Bound.Contains(ev.Key)) { first = Math.Min(first, ev.Start); last = Math.Max(last, ev.End); }
                if (first == Int64.MaxValue) continue;
                List<SceneEvent> along = track.Events.FindAll(delegate (SceneEvent ev) { return ev.Start < last && ev.End > first; });
                along.Sort(delegate (SceneEvent a, SceneEvent b) { return a.Start != b.Start ? a.Start.CompareTo(b.Start) : a.End.CompareTo(b.End); });
                StringBuilder order = new StringBuilder(), marks = new StringBuilder();
                foreach (SceneEvent ev in along)
                {
                    order.Append(ev.Key).Append(',');
                    if (!scope.Bound.Contains(ev.Key)) { marks.Append('x'); continue; }
                    marks.Append('b');
                    ViewItem item = new ViewItem { Key = ev.Key, Track = track.Key, Video = track.Video, Own = true };
                    item.Content = (ev.AnchorKnown ? T(ev.Start - ev.Anchor) : "?") + "|" + T(ev.End - ev.Start) + "|" + R(ev.Rate) + "|" + ev.More.Content;
                    List<string> members;
                    if (ev.Group != 0 && groups.TryGetValue(ev.Group, out members) && members.Count > 1)
                    {
                        if (!numbered.Contains(ev.Group)) numbered.Add(ev.Group);
                        item.Ties = String.Join(",", members.ToArray()); item.Marks = "g" + numbered.IndexOf(ev.Group);
                    }
                    items.Add(item);
                }
                items.Add(new ViewItem { Key = "order " + track.Key, Track = track.Key, Video = track.Video, Own = true, Ties = order.ToString(), Marks = marks.ToString() });
            }
            return items;
        }

        // 16 hex digits over what the rule's axes protect, without any VEGAS ID: the same after the project is closed and opened again.
        internal static string Digest(ProtectionRule rule, List<ViewItem> view)
        {
            HashSet<string> axes = rule.Axes;
            StringBuilder text = new StringBuilder(rule.Mode);
            foreach (ViewItem item in view)
            {
                bool shown = axes.Contains(item.Video ? ProtectionAxis.Visual : ProtectionAxis.Audio);
                bool timing = shown || item.Own && axes.Contains(ProtectionAxis.Timing), content = shown || item.Own && axes.Contains(ProtectionAxis.Content);
                if (item.Layer && !shown) continue;
                text.Append('\n').Append(item.Video ? 'v' : 'a').Append(item.Layer ? 'l' : 'e');
                if (timing) text.Append("|t").Append(item.Timing);
                if (content) text.Append("|c").Append(item.Content).Append(item.Marks);
                if (shown) text.Append("|s").Append(item.Look);
            }
            return Protocol.Fingerprint(text.ToString());
        }

        // Every difference between two views of one rule, as (axis, item): only the axes the rule protects.
        internal static void Compare(ProtectionRule rule, List<ViewItem> before, List<ViewItem> after, Action<string, ViewItem> found)
        {
            Dictionary<string, ViewItem> old = new Dictionary<string, ViewItem>(), now = new Dictionary<string, ViewItem>();
            HashSet<string> tracks = new HashSet<string>(), axes = rule.Axes;
            foreach (ViewItem item in before) { old[item.Key] = item; if (item.Own && !item.Layer) tracks.Add(item.Track); }
            foreach (ViewItem item in after) now[item.Key] = item;
            Action<string, ViewItem> tell = delegate (string axis, ViewItem item) { if (axes.Contains(axis)) found(axis, item); };
            foreach (ViewItem item in after)
            {
                ViewItem was; string shown = item.Video ? ProtectionAxis.Visual : ProtectionAxis.Audio;
                if (!old.TryGetValue(item.Key, out was))
                {
                    if (item.Layer && item.Marks.Length == 0) continue;            // its first event is told by itself
                    // A new layer beside the protected events changes what is seen or heard; on their own track it changes their timing and order too.
                    if (item.Own && tracks.Contains(item.Track)) { tell(ProtectionAxis.Timing, item); tell(ProtectionAxis.Content, item); }
                    tell(shown, item);
                    continue;
                }
                bool timing = item.Timing != was.Timing, content = item.Content != was.Content || item.Ties != was.Ties, look = item.Look != was.Look;
                if (!timing && !content && !look && !Drifted(was, item)) continue;
                if (content && item.Content.StartsWith("?", StringComparison.Ordinal) || look && item.Look.IndexOf("|in?", StringComparison.Ordinal) >= 0)
                {
                    if (item.Own || axes.Contains(shown)) found(ProtectionAxis.Unknown, item);
                    continue;
                }
                if (item.Own && timing) tell(ProtectionAxis.Timing, item);
                if (item.Own && content) tell(ProtectionAxis.Content, item);
                tell(shown, item);
            }
            foreach (ViewItem item in before)
            {
                if (now.ContainsKey(item.Key) || item.Layer && item.Marks.Length == 0) continue;
                if (item.Own) { tell(ProtectionAxis.Timing, item); tell(ProtectionAxis.Content, item); }
                tell(item.Video ? ProtectionAxis.Visual : ProtectionAxis.Audio, item);
            }
        }

        private static bool Drifted(ViewItem was, ViewItem now)
        {
            if (was.Sync == null || now.Sync == null) return false;
            foreach (KeyValuePair<string, string> pair in was.Sync)
            {
                string value;
                if (now.Sync.TryGetValue(pair.Key, out value) && value != pair.Value) return true;
            }
            return false;
        }
    }

    // ---- The forecast's verdict on a batch -------------------------------------------------------------------------------------------

    internal sealed class ProtectionViolation
    {
        internal const int Listed = 100;
        internal string Rule, Mode, Axis, EventId, Message;
        internal int Step = -1, Track = -1;

        internal Dictionary<string, object> ToDictionary()
        {
            Dictionary<string, object> item = new Dictionary<string, object> { { "rule", Rule }, { "mode", Mode }, { "axis", Axis }, { "message", Message } };
            if (Step >= 0) item["step"] = Step;
            if (EventId != null) item["event_id"] = EventId;
            if (Track >= 0) item["track_index"] = Track;
            return item;
        }
    }

    // One batch checked against the rules: its forecast, the violations (the first Listed, the Count of all) and every rule it touches.
    internal sealed class ProtectionReport
    {
        internal Dictionary<string, object> Forecast;
        internal readonly List<ProtectionViolation> Violations = new List<ProtectionViolation>();
        internal readonly HashSet<string> Rules = new HashSet<string>();
        internal readonly HashSet<string> Foreseen = new HashSet<string>();      // every rule, axis and event the forecast touches: Violations is a short list
        internal int Count; internal bool Unknown;
        internal bool Blocked { get { return Forecast != null && (string)Forecast["verdict"] == "blocked"; } }
        internal bool Eligible { get { return Count == 0 && !Blocked; } }

        internal void Add(ProtectionRule rule, int step, string action, string axis, string key, int track, string message)
        {
            Count++; Rules.Add(rule.Id); Unknown |= axis == ProtectionAxis.Unknown;
            Foreseen.Add(rule.Id + "|" + axis + "|" + (key == null ? "" : key.StartsWith("$", StringComparison.Ordinal) ? "$" : key));
            if (Violations.Count < ProtectionViolation.Listed) Violations.Add(new ProtectionViolation { Rule = rule.Id, Mode = rule.Mode, Axis = axis, Step = step, EventId = key, Track = track, Message = message });
        }

        internal Dictionary<string, object> ToDictionary(string state)
        {
            return new Dictionary<string, object>
            {
                { "state", state }, { "eligible", Eligible }, { "count", Count }, { "rules", Rules.OrderBy(delegate (string id) { return id; }, StringComparer.Ordinal).ToArray() },
                { "violations", Violations.ConvertAll(delegate (ProtectionViolation item) { return (object)item.ToDictionary(); }) }
            };
        }
    }

    // The batch runs once on a copy of the timeline. After each step every rule's view is compared with the one before it.
    internal sealed class ProtectionPolicy
    {
        private readonly PreviewProject project;
        private readonly PreviewFacts facts;
        private readonly IList<string> actions;
        private readonly IList<Dictionary<string, object>> parameters;
        private readonly ProtectionReport report = new ProtectionReport();
        private readonly HashSet<string> seen = new HashSet<string>();
        private readonly Dictionary<PreviewTrack, string> keys = new Dictionary<PreviewTrack, string>();
        private readonly List<ProtectedScope> scopes = new List<ProtectedScope>();
        private readonly List<List<ViewItem>> views = new List<List<ViewItem>>();
        private Projection projection;

        private ProtectionPolicy(PreviewProject project, PreviewFacts facts, IList<string> actions, IList<Dictionary<string, object>> parameters)
        {
            this.project = project; this.facts = facts; this.actions = actions; this.parameters = parameters;
        }

        // Runs the batch on `copy` (the caller discards it). `rules` hold track indices and event IDs as they are now.
        internal static ProtectionReport Evaluate(PreviewProject copy, PreviewFacts facts, IList<string> actions, IList<Dictionary<string, object>> parameters, IList<ProtectionRule> rules,
            IDictionary<string, HashSet<string>> bound = null)
        {
            ProtectionPolicy policy = new ProtectionPolicy(copy, facts, actions, parameters);
            policy.projection = new Projection(copy, facts);           // first: it labels the events
            List<SceneTrack> scene = ProtectedView.Scene(copy, policy.keys);
            foreach (ProtectionRule rule in rules)
            {
                ProtectedScope scope = ProtectedScope.Of(rule, scene); HashSet<string> events;
                if (bound != null && scope.Bound != null && bound.TryGetValue(rule.Id, out events)) scope.Bound = events;
                policy.scopes.Add(scope); policy.views.Add(ProtectedView.Of(scene, scope));
            }
            policy.projection.StepDone = policy.OnStep;
            policy.report.Forecast = policy.projection.Run(new List<string>(actions), new List<Dictionary<string, object>>(parameters));
            return policy.report;
        }

        private void OnStep(int step, PreviewOutcome outcome)
        {
            string action = actions[step];
            if (!projection.TimelineKnown)
            {
                foreach (ProtectedScope scope in scopes)
                    report.Add(scope.Rule, step, action, ProtectionAxis.Unknown, null, -1, "Step " + step + " (" + action + ") cannot be described, so it may reach protected range " + scope.Rule.Id + ".");
                return;
            }
            List<SceneTrack> scene = ProtectedView.Scene(project, keys);
            List<Touch> named = Named(action, parameters[step], step);
            for (int i = 0; i < scopes.Count; i++)
            {
                ProtectedScope scope = scopes[i]; List<ViewItem> before = views[i], now = ProtectedView.Of(scene, scope);
                ProtectedView.Compare(scope.Rule, before, now, delegate (string axis, ViewItem item) { Tell(scope.Rule, step, action, axis, item, scene); });
                foreach (Touch touch in named)
                {
                    ViewItem item = now.Find(touch.Is) ?? before.Find(touch.Is);
                    if (item == null || !touch.Reaches(item, scope.Rule)) continue;
                    HashSet<string> axes = scope.Rule.Axes;
                    if (touch.Content && item.Own && axes.Contains(ProtectionAxis.Content)) Tell(scope.Rule, step, action, ProtectionAxis.Content, item, scene);
                    string shown = item.Video ? ProtectionAxis.Visual : ProtectionAxis.Audio;
                    if (touch.Look && axes.Contains(shown)) Tell(scope.Rule, step, action, shown, item, scene);
                }
                // An effect on an adjustment track that had none: it was in no view, and now changes every picture below.
                if (scope.Picture && named.Exists(delegate (Touch touch) { return touch.Adjusts; }))
                    Tell(scope.Rule, step, action, ProtectionAxis.Visual, new ViewItem { Layer = true, Video = true, Track = named[0].Key.Substring(6) }, scene);
                views[i] = now;
            }
        }

        private void Tell(ProtectionRule rule, int step, string action, string axis, ViewItem item, List<SceneTrack> scene)
        {
            int track = scene.FindIndex(delegate (SceneTrack candidate) { return candidate.Key == item.Track; });
            bool whole = item.Layer || item.Key.StartsWith("order ", StringComparison.Ordinal);
            string where = whole ? "track " + track : "event " + item.Key;
            if (!seen.Add(rule.Id + "|" + step + "|" + axis + "|" + where)) return;
            report.Add(rule, step, action, axis, whole ? null : item.Key, track, axis == ProtectionAxis.Unknown
                ? "Step " + step + " (" + action + ") may change " + where + " inside protected range " + rule.Id + " in a way that cannot be described."
                : "Step " + step + " (" + action + ") changes the " + (axis == ProtectionAxis.Visual ? "picture" : axis == ProtectionAxis.Audio ? "sound" : axis) + " of " + where + " inside protected range " + rule.Id + " (" + rule.Mode + ").");
        }

        // What a step says it changes and the model does not hold: gain, curves, keyframes, effects, another file.
        private sealed class Touch
        {
            internal string Key; internal bool Content, Look, FadeIn, FadeOut, Adjusts;
            internal bool Is(ViewItem item) { return item.Key == Key; }
            internal bool Reaches(ViewItem item, ProtectionRule rule)
            {
                if (FadeIn) return item.FadeInEnd > rule.Start && item.Timing.Length > 0;
                if (FadeOut) return item.FadeOutStart < rule.End && item.Timing.Length > 0;
                return true;
            }
        }

        private List<Touch> Named(string action, Dictionary<string, object> p, int step)
        {
            List<Touch> named = new List<Touch>();
            string target = p.ContainsKey("event_id") ? p["event_id"] as string : null;
            switch (action)
            {
                case "edit_event":
                    if (p.ContainsKey("gain_db") || p.ContainsKey("normalize") || p.ContainsKey("resample_mode")) named.Add(new Touch { Key = target, Look = true });
                    if (p.ContainsKey("fade_in_curve")) named.Add(new Touch { Key = target, Look = true, FadeIn = true });
                    if (p.ContainsKey("fade_out_curve")) named.Add(new Touch { Key = target, Look = true, FadeOut = true });
                    break;
                case "set_event_motion": named.Add(new Touch { Key = target, Look = true }); break;
                case "set_event_velocity": named.Add(new Touch { Key = target, Look = true, Content = true }); break;
                case "set_transition":
                    bool side = p.ContainsKey("side") && (p["side"] as string) == "in";
                    named.Add(new Touch { Key = target, Look = true, FadeIn = side, FadeOut = !side }); break;
                case "add_effect": case "set_effect": case "remove_effect":
                    if (target != null) named.Add(new Touch { Key = target, Look = true, Content = p.ContainsKey("generator") });
                    else TrackTouch(p, named);
                    break;
                case "set_track_motion": TrackTouch(p, named); break;
                case "replace_media":
                    foreach (Dictionary<string, object> item in Items(p, "items"))
                        named.Add(new Touch { Key = item.ContainsKey("event_id") ? item["event_id"] as string : null, Look = true, Content = true });
                    break;
                case "add_clips":
                    // alpha is a setting of the file: every event that uses it changes.
                    foreach (Dictionary<string, object> clip in Items(p, "clips"))
                        if (clip.ContainsKey("alpha") && clip.ContainsKey("path"))
                            foreach (string key in Sharing(clip["path"] as string)) named.Add(new Touch { Key = key, Look = true });
                    break;
            }
            return named;
        }

        private void TrackTouch(Dictionary<string, object> p, List<Touch> named)
        {
            int index = Protocol.Integer(p, "track_index", 0, 100000, -1);
            if (index < 0 || index >= project.Tracks.Count) return;
            PreviewTrack track = project.Tracks[index];
            named.Add(new Touch { Key = "track " + keys[track], Look = true, Adjusts = track.Adjustment });
        }

        private static IEnumerable<Dictionary<string, object>> Items(Dictionary<string, object> p, string name)
        {
            object[] items = p.ContainsKey(name) ? p[name] as object[] : null;
            foreach (object raw in items ?? new object[0]) { Dictionary<string, object> item = raw as Dictionary<string, object>; if (item != null) yield return item; }
        }

        private IEnumerable<string> Sharing(string path)
        {
            HashSet<string> shown = new HashSet<string>();
            foreach (List<ViewItem> view in views) foreach (ViewItem item in view) if (item.Video && !item.Layer) shown.Add(item.Key);
            foreach (PreviewTrack track in project.Tracks)
                foreach (PreviewEvent ev in track.Events)
                {
                    if (!ev.Video || ev.MadeBy >= 0 || !shown.Contains(ev.Label)) continue;
                    PreviewSource source = ev.SourceRead ? ev.Source : facts.Source(ev.Origin);
                    if (source != null && source.Path != null && String.Equals(source.Path, path, StringComparison.OrdinalIgnoreCase)) yield return ev.Label;
                }
        }
    }

    // ---- Exceptions and the binding ---------------------------------------------------------------------------------------------------

    // An exception for one batch: it covers the violations of the rules it names, for exactly the steps whose canonical hash it gives. Used once.
    internal sealed class ProtectionException
    {
        internal const int Max = 64;
        private static readonly Regex HashText = new Regex("^[0-9a-f]{64}$", RegexOptions.CultureInvariant), IdText = new Regex("^[A-Za-z0-9_.-]{1,64}$", RegexOptions.CultureInvariant);
        internal string Id, StepsSha256;
        internal List<string> Rules = new List<string>();
        internal bool Used;

        internal static ProtectionException Parse(Dictionary<string, object> p)
        {
            Protocol.Keys(p, "id", "rules", "steps_sha256");
            ProtectionException item = new ProtectionException { Id = Protocol.String(p, "id"), StepsSha256 = Protocol.String(p, "steps_sha256") };
            if (!IdText.IsMatch(item.Id)) throw new ArgumentException("Exception id must be 1 to 64 letters, digits, '_', '.' or '-'.");
            if (!HashText.IsMatch(item.StepsSha256)) throw new ArgumentException("steps_sha256 must be 64 lowercase hex digits.");
            foreach (object raw in Protocol.Array(p, "rules", ProtectionRule.MaxRules))
            {
                string rule = raw as string;
                if (rule == null) throw new ArgumentException("Exception rules must be rule IDs.");
                item.Rules.Add(rule);
            }
            return item;
        }

        // Why it does not allow this batch, or null. An influence nobody can describe is never covered.
        internal string Refusal(ProtectionReport report, string stepsSha256)
        {
            if (Used) return "exception " + Id + " was already used";
            if (StepsSha256 != stepsSha256) return "exception " + Id + " was given for other steps";
            if (report.Unknown) return "a step has an influence that cannot be described, which no exception covers";
            foreach (string rule in report.Rules) if (!Rules.Contains(rule)) return "exception " + Id + " does not cover rule " + rule;
            return null;
        }
    }

    // The protection of one open project: none, enforced, unverified (saved by an earlier session, not checked in this one) or violated
    // (a protected range is no longer what was bound). Actions reads the timeline; this holds the decisions.
    internal sealed class ProtectionBinding
    {
        internal const string None = "none", Enforced = "enforced", Unverified = "unverified", Violated = "violated";
        internal const int DigestsKept = 8;
        private static readonly Regex GenerationText = new Regex("^[0-9a-f]{16}$", RegexOptions.CultureInvariant);

        internal string State = None, Generation, Workspace, ProjectPath, Detail = "";
        internal List<ProtectionRule> Rules = new List<ProtectionRule>();
        internal List<ProtectionException> Exceptions = new List<ProtectionException>();
        // The digests each rule was accepted with, newest last. Several, because the project may be closed without saving the last edits.
        internal Dictionary<string, List<string>> Accepted = new Dictionary<string, List<string>>();
        // This session only.
        internal readonly TrackKeys Keys = new TrackKeys();
        internal List<ProtectedScope> Scopes = new List<ProtectedScope>();
        internal Dictionary<string, List<ViewItem>> Views = new Dictionary<string, List<ViewItem>>();
        private Dictionary<string, List<ViewItem>> replaced;       // what an exception's batch changed, for undo_last
        internal List<string> Changed = new List<string>();

        internal string DigestOf(string rule) { List<string> held; return Accepted.TryGetValue(rule, out held) && held.Count > 0 ? held[held.Count - 1] : null; }

        // The reason a request is refused in this state, or null. Reading, undoing, opening and starting a project always stay possible.
        // named: the request carries project_token and expected_revision. An edit that does not name the state it was made for is refused here,
        // whichever client sends it: the check below would then speak of a timeline its author has not seen.
        internal string Refusal(string action, Dictionary<string, object> p, bool saveAsNew, bool named)
        {
            if (State == None) return null;
            string kind = ProtectionActions.Class(action);
            if (kind == null || kind == ProtectionActions.Read || action == "undo_last" || action == "new_project" || action == "open_project") return null;
            if (State != Enforced)
            {
                if (action == "save_project" && saveAsNew) return null;
                return "This project has protected ranges and its protection is " + State + " (" + Detail + "). Read protection_status, then send bind_protection"
                    + (action == "save_project" ? ", or save under a new name" : "") + ". Nothing was changed.";
            }
            if (!named && (kind == ProtectionActions.Enforce || kind == ProtectionActions.Refuse))
                return "This project has protected ranges: an edit must name the state it was made for. Send project_token and expected_revision from your latest get_project. Nothing was changed.";
            if (kind != ProtectionActions.Refuse) return null;
            bool quality = action == "set_project" && p.Count == 1 && p.ContainsKey("render_quality") && !Rules.Exists(delegate (ProtectionRule rule) { return rule.Axes.Contains(ProtectionAxis.Visual); });
            return quality ? null : action + " changes the whole project and is refused while ranges are protected. Release the protection first, with the user's agreement. Nothing was changed.";
        }

        internal ProtectionException Find(string id) { return Exceptions.Find(delegate (ProtectionException item) { return item.Id == id; }); }

        internal Dictionary<string, HashSet<string>> Bound()
        {
            Dictionary<string, HashSet<string>> bound = new Dictionary<string, HashSet<string>>();
            foreach (ProtectedScope scope in Scopes) if (scope.Bound != null) bound[scope.Rule.Id] = scope.Bound;
            return bound;
        }

        internal Dictionary<string, List<ViewItem>> See(List<SceneTrack> scene)
        {
            Keys.Assign(scene);
            Dictionary<string, List<ViewItem>> views = new Dictionary<string, List<ViewItem>>();
            foreach (ProtectedScope scope in Scopes)
            {
                // The rule keeps the indices its tracks have now, for the forecast and for the saved record.
                if (scope.Tracks != null)
                {
                    scope.Rule.Tracks = new HashSet<int>();
                    for (int i = 0; i < scene.Count; i++) if (scope.Tracks.Contains(scene[i].Key)) scope.Rule.Tracks.Add(i);
                }
                if (scope.Bound != null) scope.Follow(scene);
                views[scope.Rule.Id] = ProtectedView.Of(scene, scope);
            }
            return views;
        }

        // The first change of a rule that an exception allowed, when the forecast the person answered had not shown it. An event that was not
        // there before has no foreseen id: it is expected when the forecast makes one on the same axis.
        internal static ProtectionViolation Beyond(ProtectionRule rule, List<ViewItem> before, List<ViewItem> after, HashSet<string> foreseen)
        {
            foreach (ProtectionViolation found in Differences(rule, before, after))
            {
                string at = rule.Id + "|" + found.Axis + "|";
                bool made = found.EventId != null && !before.Exists(delegate (ViewItem item) { return item.Key == found.EventId; });
                if (!foreseen.Contains(at + (made ? "$" : found.EventId ?? ""))) return found;
            }
            return null;
        }

        internal static List<ProtectionViolation> Differences(ProtectionRule rule, List<ViewItem> before, List<ViewItem> after)
        {
            List<ProtectionViolation> found = new List<ProtectionViolation>();
            ProtectedView.Compare(rule, before, after, delegate (string axis, ViewItem item)
            {
                bool whole = item.Layer || item.Key.StartsWith("order ", StringComparison.Ordinal);
                found.Add(new ProtectionViolation
                {
                    Rule = rule.Id, Mode = rule.Mode, Axis = axis, EventId = whole ? null : item.Key,
                    Message = "The " + (axis == ProtectionAxis.Visual ? "picture" : axis == ProtectionAxis.Audio ? "sound" : axis) + " of " + (whole ? "a track" : "event " + item.Key) + " inside protected range " + rule.Id + " (" + rule.Mode + ") changed."
                });
            });
            return found;
        }

        // Compares what VEGAS holds with what was accepted last. A change the rules do not protect against is taken over as it is.
        internal void Check(Dictionary<string, List<ViewItem>> live)
        {
            Changed = Compare(Views, live);
            if (Changed.Count > 0 && replaced != null && Compare(replaced, live).Count == 0) Changed = new List<string>();       // the exception's batch was undone
            if (Changed.Count == 0) { Accept(live, false); State = Enforced; Detail = Rules.Count + " protected range(s) intact"; }
            else { State = Violated; Detail = "changed outside CutBridge since it was bound: " + String.Join(", ", Changed.ToArray()); }
        }

        private List<string> Compare(Dictionary<string, List<ViewItem>> held, Dictionary<string, List<ViewItem>> live)
        {
            List<string> changed = new List<string>();
            foreach (ProtectionRule rule in Rules) if (Differences(rule, held[rule.Id], live[rule.Id]).Count > 0) changed.Add(rule.Id);
            return changed;
        }

        // Takes the live state as the accepted one. byException: the user allowed this change, and undo_last may bring the previous state back.
        internal bool Accept(Dictionary<string, List<ViewItem>> live, bool byException)
        {
            if (byException) replaced = Views;
            Views = live;
            bool news = false;
            foreach (ProtectionRule rule in Rules)
            {
                string digest = ProtectedView.Digest(rule, live[rule.Id]); List<string> held;
                if (!Accepted.TryGetValue(rule.Id, out held)) Accepted[rule.Id] = held = new List<string>();
                if (held.Count > 0 && held[held.Count - 1] == digest) continue;
                held.Remove(digest); held.Add(digest); news = true;
                if (held.Count > DigestsKept) held.RemoveAt(0);
            }
            return news;
        }

        // Content the user let a batch change stays protected: what now lies where it was, on its tracks, is bound. Called with the timeline
        // after the batch, before See (which moves the spans). Restore brings the previous events back when the batch is undone.
        internal void Rebind(List<SceneTrack> scene, ICollection<string> rules)
        {
            Keys.Assign(scene);
            foreach (ProtectedScope scope in Scopes)
            {
                if (scope.Bound == null || !rules.Contains(scope.Rule.Id)) continue;
                HashSet<string> bound = new HashSet<string>();
                foreach (SceneTrack track in scene)
                {
                    long[] span; scope.Spans.TryGetValue(track.Key, out span);
                    foreach (SceneEvent ev in track.Events) if (scope.Bound.Contains(ev.Key) || span != null && ev.Start < span[1] && ev.End > span[0]) bound.Add(ev.Key);
                }
                scope.Bound = bound;
            }
        }

        internal void Restore(Dictionary<string, HashSet<string>> bound)
        {
            foreach (ProtectedScope scope in Scopes) if (scope.Bound != null) scope.Bound = bound[scope.Rule.Id];
        }

        // Accepts the rules of bind_protection against the live scene. A rule that was bound before must be intact, or its live digest must be
        // given in `expected`: that is how a caller says that the change is accepted. Nothing changes here when it throws.
        internal void Bind(string generation, string workspace, string projectPath, List<ProtectionRule> rules, List<ProtectionException> exceptions,
            Dictionary<string, string> expected, List<SceneTrack> scene)
        {
            if (!GenerationText.IsMatch(generation)) throw new ArgumentException("generation must be 16 lowercase hex digits.");
            if (exceptions.Count > ProtectionException.Max) throw new ArgumentException("At most " + ProtectionException.Max + " exceptions.");
            bool verified = State == Enforced || State == Violated;
            if (verified) Check(See(scene)); else Keys.Assign(scene);
            List<ProtectedScope> scopes = rules.ConvertAll(delegate (ProtectionRule rule) { return ProtectedScope.Of(rule, scene); });
            Dictionary<string, List<ViewItem>> views = new Dictionary<string, List<ViewItem>>(); Dictionary<string, List<string>> accepted = new Dictionary<string, List<string>>();
            foreach (ProtectedScope scope in scopes)
            {
                if (scope.Bound != null) scope.Follow(scene);
                ProtectionRule rule = scope.Rule; List<ViewItem> view = ProtectedView.Of(scene, scope); string digest = ProtectedView.Digest(rule, view), told = null; List<string> held;
                bool acknowledged = expected != null && expected.TryGetValue(rule.Id, out told);
                if (acknowledged && told != digest)
                    throw new ArgumentException("Protected range " + rule.Id + " is not what was expected (digest " + digest + ", expected " + told + "). Nothing was bound; read protection_status again.");
                bool known = Accepted.TryGetValue(rule.Id, out held) && Rules.Exists(delegate (ProtectionRule old) { return old.Same(rule); });
                if (!acknowledged && known && (verified ? Changed.Contains(rule.Id) : !held.Contains(digest)))
                    throw new ArgumentException("Protected range " + rule.Id + " changed since it was bound. Nothing was bound. Show the change to the user; to accept it, send its digest " + digest + " in digests.");
                views[rule.Id] = view; accepted[rule.Id] = known && !acknowledged ? held : new List<string>();
            }
            foreach (ProtectionException item in exceptions)
            {
                ProtectionException old = Find(item.Id);
                if (old != null) item.Used |= old.Used;
            }
            Generation = generation; Workspace = workspace; ProjectPath = projectPath; Rules = rules; Scopes = scopes; Exceptions = exceptions; Accepted = accepted; replaced = null;
            Changed = new List<string>(); Views = views;
            Accept(views, false);
            State = rules.Count == 0 ? None : Enforced; Detail = rules.Count == 0 ? "released" : rules.Count + " protected range(s) bound";
        }

        // More exceptions, or fewer rules; what stays bound is not read again. Releasing needs no intact range: it is the user's decision.
        internal void Amend(string generation, List<ProtectionException> exceptions, List<string> released)
        {
            if (!GenerationText.IsMatch(generation)) throw new ArgumentException("generation must be 16 lowercase hex digits.");
            if (Rules.Count == 0) throw new ArgumentException("This project has no protected range. Send rules to bind some. Nothing was changed.");
            if (exceptions.Count == 0 && released.Count == 0) throw new ArgumentException("Send rules, exceptions or release. Nothing was changed.");
            if (exceptions.Count > 0 && State != Enforced) throw new ArgumentException("The protection is " + State + " (" + Detail + "): bind the rules again before adding an exception. Nothing was changed.");
            if (Exceptions.Count + exceptions.Count > ProtectionException.Max) throw new ArgumentException("At most " + ProtectionException.Max + " exceptions; bind the rules again to drop the used ones. Nothing was changed.");
            foreach (string id in released) if (!Rules.Exists(delegate (ProtectionRule rule) { return rule.Id == id; })) throw new ArgumentException("Rule " + id + " is not bound. Nothing was changed.");
            foreach (ProtectionException item in exceptions)
            {
                if (Find(item.Id) != null) throw new ArgumentException("Exception " + item.Id + " is already recorded. Nothing was changed.");
                foreach (string id in item.Rules) if (!Rules.Exists(delegate (ProtectionRule rule) { return rule.Id == id; })) throw new ArgumentException("Exception " + item.Id + " names rule " + id + ", which is not bound. Nothing was changed.");
            }
            Generation = generation; Exceptions.AddRange(exceptions);
            Rules = Rules.FindAll(delegate (ProtectionRule rule) { return !released.Contains(rule.Id); });
            Scopes = Scopes.FindAll(delegate (ProtectedScope scope) { return !released.Contains(scope.Rule.Id); });
            foreach (string id in released) { Accepted.Remove(id); Views.Remove(id); if (replaced != null) replaced.Remove(id); Changed.Remove(id); }
            if (Rules.Count == 0) { State = None; Detail = "released"; Exceptions = new List<ProtectionException>(); }
            else if (State == Violated && Changed.Count == 0) { State = Enforced; Detail = Rules.Count + " protected range(s) intact"; }
        }

        // Every rule for a reply. scene: the timeline now, to tell what changed (null right after Bind: nothing did).
        internal List<object> Describe(List<SceneTrack> scene)
        {
            List<object> told = new List<object>();
            bool verified = State == Enforced || State == Violated;
            Dictionary<string, List<ViewItem>> live = verified && scene != null ? See(scene) : null;
            if (!verified && scene != null) new TrackKeys().Assign(scene);
            foreach (ProtectionRule rule in Rules)
            {
                Dictionary<string, object> item = new Dictionary<string, object>
                {
                    { "id", rule.Id }, { "mode", rule.Mode }, { "start", rule.Start / RipplePlanner.PerSecond }, { "end", rule.End / RipplePlanner.PerSecond }, { "digest", DigestOf(rule.Id) }
                };
                if (rule.Tracks != null) item["track_indices"] = rule.Tracks.OrderBy(delegate (int index) { return index; }).ToArray();
                if (rule.EventIds != null) item["event_ids"] = rule.EventIds.OrderBy(delegate (string id) { return id; }, StringComparer.Ordinal).ToArray();
                List<ViewItem> view = null;
                if (verified) view = live != null ? live[rule.Id] : Views[rule.Id];
                // Event IDs are new after a reopen, so a rule on named events cannot be read until it is bound again.
                else if (scene != null && rule.EventIds == null) try { view = ProtectedView.Of(scene, ProtectedScope.Of(rule, scene)); } catch (ArgumentException) { }
                string current = view == null ? null : ProtectedView.Digest(rule, view);
                List<string> held;
                item["current"] = current;
                item["intact"] = verified ? (object)!Changed.Contains(rule.Id) : current == null ? null : (object)(Accepted.TryGetValue(rule.Id, out held) && held.Contains(current));
                if (view != null) item["events"] = view.FindAll(delegate (ViewItem seen) { return seen.Own && !seen.Layer && !seen.Key.StartsWith("order ", StringComparison.Ordinal); }).Count;
                told.Add(item);
            }
            return told;
        }

        internal Dictionary<string, object> Beat()
        {
            return new Dictionary<string, object> { { "state", State }, { "generation", Generation }, { "rules", Rules.Count }, { "detail", Detail }, { "project", ProjectPath } };
        }
    }

    // The saved bindings, keyed by project path, in <mailbox>/protection.json. A file that cannot be read is never overwritten by Save.
    internal static class ProtectionStore
    {
        internal const string FileName = "protection.json";

        internal static string Key(string projectPath) { return Path.GetFullPath(projectPath).ToLowerInvariant(); }

        // The saved binding of this project, as unverified until this session checks it (none when nothing is saved). An unreadable file
        // or record gives unverified with the reason.
        internal static ProtectionBinding Load(string home, string projectPath)
        {
            ProtectionBinding binding = new ProtectionBinding { ProjectPath = projectPath };
            string path = Path.Combine(home, FileName);
            if (!File.Exists(path)) return binding;
            try
            {
                object raw;
                Dictionary<string, object> bindings = Protocol.ReadObject(path);
                if (!bindings.TryGetValue("bindings", out raw) || !(raw is Dictionary<string, object>)) throw new ArgumentException("no bindings map");
                Dictionary<string, object> map = (Dictionary<string, object>)raw;
                if (!map.TryGetValue(Key(projectPath), out raw)) return binding;
                Parse((Dictionary<string, object>)raw, binding);
                binding.State = ProtectionBinding.Unverified;
                binding.Detail = "bound in an earlier session and not checked in this one";
            }
            catch (Exception)
            {
                binding = new ProtectionBinding { ProjectPath = projectPath, State = ProtectionBinding.Unverified, Detail = "the saved protection record is unreadable" };
            }
            return binding;
        }

        // Writes the binding for its project; an empty or released binding removes the record. Throws when the file exists and cannot be read.
        internal static void Save(string home, ProtectionBinding binding, string projectPath)
        {
            string path = Path.Combine(home, FileName);
            Dictionary<string, object> bindings = new Dictionary<string, object>();
            if (File.Exists(path))
            {
                object raw;
                if (!Protocol.ReadObject(path).TryGetValue("bindings", out raw) || !(raw is Dictionary<string, object>))
                    throw new ArgumentException("The saved protection record is unreadable; it was not overwritten. Inspect " + path + ".");
                bindings = (Dictionary<string, object>)raw;
            }
            string key = Key(projectPath);
            if (binding.Rules.Count == 0) { if (!bindings.Remove(key)) return; }
            else bindings[key] = Record(binding, projectPath);
            Protocol.WriteAtomic(path, new Dictionary<string, object> { { "bindings", bindings } });
        }

        private static Dictionary<string, object> Record(ProtectionBinding binding, string projectPath)
        {
            List<object> rules = new List<object>();
            foreach (ProtectionRule rule in binding.Rules)
            {
                Dictionary<string, object> item = new Dictionary<string, object>
                {
                    { "id", rule.Id }, { "mode", rule.Mode }, { "start_ticks", rule.Start.ToString(CultureInfo.InvariantCulture) }, { "end_ticks", rule.End.ToString(CultureInfo.InvariantCulture) }
                };
                if (rule.Label != null) item["label"] = rule.Label;
                if (rule.Tracks != null) item["track_indices"] = rule.Tracks.Select(delegate (int index) { return (object)index; }).ToArray();
                if (rule.EventIds != null) item["event_ids"] = rule.EventIds.Select(delegate (string id) { return (object)id; }).ToArray();
                rules.Add(item);
            }
            Dictionary<string, object> digests = new Dictionary<string, object>();
            foreach (KeyValuePair<string, List<string>> pair in binding.Accepted) digests[pair.Key] = pair.Value.ToArray();
            List<object> exceptions = new List<object>();
            foreach (ProtectionException item in binding.Exceptions)
                exceptions.Add(new Dictionary<string, object>
                {
                    { "id", item.Id }, { "rules", item.Rules.Select(delegate (string id) { return (object)id; }).ToArray() }, { "steps_sha256", item.StepsSha256 }, { "used", item.Used }
                });
            return new Dictionary<string, object>
            {
                { "path", projectPath }, { "generation", binding.Generation ?? "" }, { "workspace", binding.Workspace ?? "" },
                { "rules", rules.ToArray() }, { "digests", digests }, { "exceptions", exceptions.ToArray() }
            };
        }

        private static void Parse(Dictionary<string, object> record, ProtectionBinding binding)
        {
            binding.Generation = (string)record["generation"];
            binding.Workspace = (string)record["workspace"];
            foreach (object raw in (object[])record["rules"])
            {
                Dictionary<string, object> item = (Dictionary<string, object>)raw;
                ProtectionRule rule = new ProtectionRule
                {
                    Id = (string)item["id"], Mode = (string)item["mode"], Start = Int64.Parse((string)item["start_ticks"], CultureInfo.InvariantCulture),
                    End = Int64.Parse((string)item["end_ticks"], CultureInfo.InvariantCulture)
                };
                object value;
                if (item.TryGetValue("label", out value)) rule.Label = (string)value;
                if (item.TryGetValue("track_indices", out value)) rule.Tracks = new HashSet<int>(((object[])value).Select(delegate (object index) { return Convert.ToInt32(index, CultureInfo.InvariantCulture); }));
                if (item.TryGetValue("event_ids", out value)) rule.EventIds = new HashSet<string>(((object[])value).Select(delegate (object id) { return (string)id; }));
                ProtectionRule.AxesOf(rule.Mode);
                binding.Rules.Add(rule);
            }
            foreach (KeyValuePair<string, object> pair in (Dictionary<string, object>)record["digests"])
                binding.Accepted[pair.Key] = new List<string>(((object[])pair.Value).Select(delegate (object digest) { return (string)digest; }));
            foreach (object raw in (object[])record["exceptions"])
            {
                Dictionary<string, object> item = (Dictionary<string, object>)raw;
                ProtectionException exception = new ProtectionException { Id = (string)item["id"], StepsSha256 = (string)item["steps_sha256"], Used = (bool)item["used"] };
                foreach (object rule in (object[])item["rules"]) exception.Rules.Add((string)rule);
                binding.Exceptions.Add(exception);
            }
        }
    }
}
