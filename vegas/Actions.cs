using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using ScriptPortal.Vegas;

namespace CutBridge.VegasConnector
{
    internal sealed class Actions
    {
        private readonly Vegas vegas;
        private readonly Project project;
        private static readonly HashSet<string> ImageExtensions = new HashSet<string>(StringComparer.OrdinalIgnoreCase)
            { ".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".tga", ".psd", ".webp", ".heic" };

        private readonly Session session;

        internal Actions(Vegas host, Session state) { vegas = host; project = host.Project; session = state; }
        private static double Seconds(Timecode value) { return value.ToMilliseconds() / 1000.0; }
        // Numbers in messages: invariant, so a French Windows does not print "0,71".
        private static string N(double value) { return OutputRules.N(value); }
        private static Timecode Time(double value) { return Timecode.FromSeconds(value); }
        private static string Id(TrackEvent ev) { return ev.EventID.ToString(System.Globalization.CultureInfo.InvariantCulture); }

        // Measured in VEGAS 23: Take.Offset is in event time, so the source position is Offset x PlaybackRate.
        // A 96 s offset at rate 0.5 rendered source 49 s at 2 s into the event (SSIM 0.953).
        private static double SourceOffset(TrackEvent ev) { return ev.ActiveTake == null ? 0 : Seconds(ev.ActiveTake.Offset) * ev.PlaybackRate; }
        private static Timecode TakeOffset(double sourceSeconds, double rate) { return Time(sourceSeconds / rate); }

        // Timeline mutations: they record revisions and are the only actions undo_last can revert.
        internal static bool Changes(string action)
        {
            return action == "set_project" || action == "add_clips" || action == "edit_event" || action == "split_event"
                || action == "delete_event" || action == "set_audio" || action == "set_event_speed" || action == "set_event_motion"
                || action == "add_effect" || action == "remove_effect" || action == "set_transition" || action == "undo_last";
        }

        private static double Linear(double db) { return OutputRules.Linear(db); }

        // Names the failing VEGAS call: its own messages ("Invalid envelope.") do not say which step threw.
        private static void Step(string what, Action action)
        {
            try { action(); }
            catch (Exception error) { throw new InvalidOperationException("VEGAS failed while " + what + ": " + error.Message, error); }
        }
        private static object Db(double linear) { return linear <= 0 ? null : (object)Math.Round(20 * Math.Log10(linear), 3); }

        private static object EnvelopeInfo(Track track)
        {
            Envelope envelope = track.Envelopes.FindByType(EnvelopeType.Volume);
            if (envelope == null) return null;
            List<object> points = new List<object>();
            foreach (EnvelopePoint point in envelope.Points)
                points.Add(new Dictionary<string, object> { { "time", Seconds(point.X) }, { "value", point.Y }, { "volume_db", Db(point.Y) }, { "curve", point.Curve.ToString() } });
            return new Dictionary<string, object> { { "min", envelope.Min }, { "max", envelope.Max }, { "neutral", envelope.Neutral }, { "points", points } };
        }

        private static double[] Vertex(VideoMotionVertex vertex) { return new double[] { vertex.X, vertex.Y }; }

        private static object MotionInfo(VideoEvent ev)
        {
            List<object> keys = new List<object>();
            foreach (VideoMotionKeyframe key in ev.VideoMotion.Keyframes)
                keys.Add(new Dictionary<string, object>
                {
                    { "time", Seconds(key.Position) }, { "type", key.Type.ToString() }, { "smoothness", key.Smoothness }, { "rotation", key.Rotation },
                    { "top_left", Vertex(key.TopLeft) }, { "top_right", Vertex(key.TopRight) },
                    { "bottom_right", Vertex(key.BottomRight) }, { "bottom_left", Vertex(key.BottomLeft) }
                });
            return new Dictionary<string, object>
            {
                { "maintain_aspect_ratio", ev.MaintainAspectRatio }, { "scale_to_fill", ev.VideoMotion.ScaleToFill }, { "keyframes", keys }
            };
        }

        internal static bool Writes(string action) { return Changes(action) || action == "save_project" || action == "render"; }

        internal object Execute(string action, Dictionary<string, object> p, DateTime expires)
        {
            Protocol.EnsureFresh(expires);
            string token = Protocol.TakeOptional(p, "project_token");
            string expected = Protocol.TakeOptional(p, "expected_revision");
            if (token != null && token != session.ProjectToken)
                throw new ArgumentException("The open project changed since this command was prepared (project_token mismatch). Nothing was changed; inspect get_project again.");
            if (Writes(action) && session.RequestCreatedUtc < session.ProjectChangedUtc)
                throw new ArgumentException("A project was opened or closed after this command was created. Nothing was changed; inspect get_project again.");
            if (expected != null && expected != (session.RevisionBefore ?? Revision()))
                throw new ArgumentException("The timeline changed since expected_revision. Nothing was changed; inspect get_project again.");
            object result;
            switch (action)
            {
                case "get_project": return GetProject(p);
                case "list_renderers": Protocol.Keys(p); return ListRenderers();
                case "list_effects": return ListEffects(p);
                case "probe_media": return ProbeMedia(p, expires);
                case "set_project": result = SetProject(p, expires); break;
                case "add_clips": result = AddClips(p, expires); break;
                case "edit_event": result = EditEvent(p, expires); break;
                case "split_event": result = SplitEvent(p, expires); break;
                case "delete_event": result = DeleteEvent(p, expires); break;
                case "set_audio": result = SetAudio(p, expires); break;
                case "set_event_speed": result = SetEventSpeed(p, expires); break;
                case "set_event_motion": result = SetEventMotion(p, expires); break;
                case "add_effect": result = AddEffect(p, expires); break;
                case "remove_effect": result = RemoveEffect(p, expires); break;
                case "set_transition": result = SetTransition(p, expires); break;
                case "undo_last": return UndoLast(p);
                case "save_project": return Receipt(SaveProject(p, expires), null);
                case "render": return Receipt(Render(p, expires), null);
                default: throw new ArgumentException("Unsupported action: " + action);
            }
            string after = Revision();
            session.LastJobId = session.JobId; session.LastAction = action;
            session.LastRevisionBefore = session.RevisionBefore; session.LastRevisionAfter = after;
            return Receipt(result, after);
        }

        // Adds identity fields to an action result without changing its existing keys.
        private Dictionary<string, object> Receipt(object result, string revision)
        {
            Dictionary<string, object> merged = result as Dictionary<string, object>;
            if (merged == null)
            {
                merged = new Dictionary<string, object>();
                foreach (System.ComponentModel.PropertyDescriptor item in System.ComponentModel.TypeDescriptor.GetProperties(result))
                    merged[item.Name] = item.GetValue(result);
            }
            merged["project_token"] = session.ProjectToken;
            merged["revision"] = revision ?? Revision();
            if (session.RevisionBefore != null) merged["revision_before"] = session.RevisionBefore;
            return merged;
        }

        // Read-only fingerprint of everything an edit plan depends on. It never writes project data.
        internal string Revision()
        {
            System.Text.StringBuilder text = new System.Text.StringBuilder();
            text.Append(project.Video.Width).Append('x').Append(project.Video.Height).Append('@')
                .Append(project.Video.FrameRate.ToString("R", System.Globalization.CultureInfo.InvariantCulture)).Append('|');
            foreach (Track track in project.Tracks)
            {
                text.Append('T').Append(track.Index).Append(track.IsVideo() ? 'v' : 'a').Append(track.Events.Count).Append('|');
                // ponytail: effects count by plug-in and bypass only; parameter values are not fingerprinted.
                AppendEffects(text, track.Effects);
                AudioTrack audio = track as AudioTrack;
                if (audio != null)
                {
                    text.Append('V').Append(audio.Volume.ToString("R", System.Globalization.CultureInfo.InvariantCulture));
                    Envelope envelope = track.Envelopes.FindByType(EnvelopeType.Volume);
                    if (envelope != null)
                        foreach (EnvelopePoint point in envelope.Points)
                            text.Append('E').Append(point.X.Nanos).Append(':').Append(point.Y.ToString("R", System.Globalization.CultureInfo.InvariantCulture));
                    text.Append('|');
                }
                foreach (TrackEvent ev in track.Events)
                {
                    VideoEvent video = ev as VideoEvent;
                    if (video != null)
                    {
                        AppendEffects(text, video.Effects);
                        Effect fadeIn = ev.FadeIn.Transition as Effect, fadeOut = ev.FadeOut.Transition as Effect;
                        text.Append("Ti").Append(fadeIn == null || fadeIn.PlugIn == null ? "" : fadeIn.PlugIn.UniqueID)
                            .Append("To").Append(fadeOut == null || fadeOut.PlugIn == null ? "" : fadeOut.PlugIn.UniqueID);
                    }
                    if (video != null)
                        foreach (VideoMotionKeyframe key in video.VideoMotion.Keyframes)
                            text.Append(OutputRules.MotionKey(key.Position.Nanos, key.TopLeft.X, key.TopLeft.Y, key.BottomRight.X, key.BottomRight.Y, key.Rotation));
                    Take take = ev.ActiveTake;
                    text.Append(ev.EventID).Append(',').Append(ev.Start.Nanos).Append(',').Append(ev.Length.Nanos).Append(',')
                        .Append(take == null ? "" : take.Offset.Nanos.ToString(System.Globalization.CultureInfo.InvariantCulture)).Append(',')
                        .Append(take == null ? "" : take.MediaPath).Append(',').Append(ev.Mute ? 1 : 0).Append(',')
                        .Append(ev.FadeIn.Length.Nanos).Append(',').Append(ev.FadeOut.Length.Nanos).Append(',')
                        .Append(ev.PlaybackRate.ToString("R", System.Globalization.CultureInfo.InvariantCulture)).Append(';');
                }
            }
            return Protocol.Fingerprint(text.ToString());
        }

        private static void AppendEffects(System.Text.StringBuilder text, Effects effects)
        {
            foreach (Effect fx in effects) text.Append('X').Append(fx.PlugIn == null ? "" : fx.PlugIn.UniqueID).Append(fx.Bypass ? 'b' : 'a');
        }

        private object GetProject(Dictionary<string, object> p)
        {
            Protocol.Keys(p, "offset", "limit", "track_indices", "start", "end", "detail");
            bool detail = Protocol.Boolean(p, "detail", false);
            int offset = Protocol.Integer(p, "offset", 0, Int32.MaxValue, 0);
            int limit = Protocol.Integer(p, "limit", 1, 500, 500);
            HashSet<int> filter = p.ContainsKey("track_indices") ? Protocol.Indices(p, "track_indices", 256) : null;
            double from = Protocol.Seconds(p, "start", 0);
            double to = p.ContainsKey("end") ? Protocol.Number(p, "end", 0, 2592000) : Double.MaxValue;
            if (to <= from) throw new ArgumentException("end must be greater than start.");
            List<object> tracks = new List<object>();
            int matched = 0, returned = 0, total = 0;
            bool tracksTruncated = false;
            foreach (Track track in project.Tracks)
            {
                total += track.Events.Count;
                if (filter != null && !filter.Contains(track.Index)) continue;
                if (tracks.Count >= 256) { tracksTruncated = true; continue; }
                List<object> events = new List<object>(); int eventIndex = 0, trackMatched = 0;
                foreach (TrackEvent ev in track.Events)
                {
                    int index = eventIndex++;
                    if (!Protocol.Overlaps(Seconds(ev.Start), Seconds(ev.Length), from, to)) continue;
                    trackMatched++;
                    if (matched++ < offset || returned >= limit) continue;
                    returned++;
                    Take take = ev.ActiveTake;
                    Dictionary<string, object> item = new Dictionary<string, object>
                    {
                        { "track_index", track.Index }, { "event_index", index }, { "event_id", Id(ev) }, { "name", ev.Name },
                        { "start", Seconds(ev.Start) }, { "duration", Seconds(ev.Length) },
                        { "path", take == null ? null : take.MediaPath }, { "offset", SourceOffset(ev) },
                        { "mute", ev.Mute }, { "fade_in", Seconds(ev.FadeIn.Length) }, { "fade_out", Seconds(ev.FadeOut.Length) },
                        { "playback_rate", ev.PlaybackRate }
                    };
                    VideoEvent videoEvent = ev as VideoEvent;
                    if (detail && videoEvent != null)
                    {
                        item["motion"] = MotionInfo(videoEvent);
                        item["effects"] = EffectsInfo(videoEvent.Effects, false);
                        item["transition_in"] = TransitionInfo(ev.FadeIn);
                        item["transition_out"] = TransitionInfo(ev.FadeOut);
                    }
                    events.Add(item);
                }
                Dictionary<string, object> trackItem = new Dictionary<string, object>
                {
                    { "track_index", track.Index }, { "type", track.IsVideo() ? "video" : "audio" }, { "name", track.Name },
                    { "event_count", track.Events.Count }, { "matched_events", trackMatched },
                    { "events_truncated", events.Count < trackMatched }, { "events", events }
                };
                AudioTrack audioTrack = track as AudioTrack;
                if (detail && audioTrack != null)
                {
                    trackItem["volume"] = audioTrack.Volume; trackItem["volume_db"] = Db(audioTrack.Volume);
                    trackItem["volume_envelope"] = EnvelopeInfo(track);
                }
                VideoTrack videoTrack = track as VideoTrack;
                if (detail && videoTrack != null) { trackItem["composite_mode"] = videoTrack.CompositeMode.ToString(); trackItem["composite_level"] = videoTrack.CompositeLevel; trackItem["effects"] = EffectsInfo(videoTrack.Effects, false); }
                tracks.Add(trackItem);
            }
            object next = matched > offset + returned ? (object)(offset + returned) : null;
            return new Dictionary<string, object>
            {
                { "path", project.FilePath }, { "duration", Seconds(project.Length) },
                { "video", new { width = project.Video.Width, height = project.Video.Height, fps = project.Video.FrameRate } }, { "tracks", tracks },
                { "track_count", project.Tracks.Count }, { "event_count", total }, { "matched_events", matched },
                { "returned_events", returned }, { "offset", offset }, { "limit", limit }, { "next_offset", next },
                { "truncated", next != null || tracksTruncated }, { "tracks_truncated", tracksTruncated },
                { "project_token", session.ProjectToken }, { "revision", Revision() }
            };
        }

        // Track gain and optional volume automation. Values are read back from VEGAS after writing.
        private object SetAudio(Dictionary<string, object> p, DateTime expires)
        {
            Protocol.Keys(p, "track_index", "volume_db", "envelope", "replace_envelope");
            Protocol.Required(p, "track_index");
            int index = Protocol.Integer(p, "track_index", 0, 100000, -1);
            AudioTrack track = index >= 0 && index < project.Tracks.Count ? project.Tracks[index] as AudioTrack : null;
            if (track == null) throw new ArgumentException("track_index must designate an audio track (absolute project index).");
            if (!p.ContainsKey("volume_db") && !p.ContainsKey("envelope")) throw new ArgumentException("Supply volume_db and/or envelope.");
            double gainDb = p.ContainsKey("volume_db") ? Protocol.Number(p, "volume_db", -60, 12) : 0;
            List<double[]> points = null;
            if (p.ContainsKey("envelope"))
            {
                points = new List<double[]>(); double previous = -1, length = Seconds(project.Length);
                foreach (object raw in Protocol.Array(p, "envelope", 500))
                {
                    Dictionary<string, object> point = Protocol.Object(raw, "envelope point");
                    Protocol.Keys(point, "time", "volume_db");
                    double time = Protocol.Number(point, "time", 0, 2592000);
                    string timeProblem = OutputRules.EnvelopeTimeProblem(time, previous, length);
                    if (timeProblem != null) throw new ArgumentException(timeProblem);
                    points.Add(new double[] { time, Protocol.Number(point, "volume_db", -60, 12) }); previous = time;
                }
            }
            Envelope existing = track.Envelopes.FindByType(EnvelopeType.Volume);
            if (points != null && existing != null && existing.Points.Count > 0 && !Protocol.Boolean(p, "replace_envelope", false))
                throw new ArgumentException("The track already has volume automation; pass replace_envelope=true to replace it.");
            Protocol.EnsureFresh(expires);
            Envelope created = null;
            using (UndoGuard undo = new UndoGuard(this, "CutBridge audio levels"))
            try
            {
                if (points != null)
                {
                    Envelope envelope = existing;
                    if (envelope == null)
                    {
                        Step("adding the volume envelope", delegate { track.Envelopes.Add(new Envelope(EnvelopeType.Volume)); });
                        // VEGAS keeps its own object: the one passed to Add is not valid afterwards.
                        envelope = created = track.Envelopes.FindByType(EnvelopeType.Volume);
                        if (envelope == null) throw new InvalidOperationException("VEGAS did not attach a volume envelope to the track.");
                    }
                    // Points are written as linear gain; refuse when VEGAS reports another scale or range.
                    // Measured in VEGAS 23: neutral 1, max 2 (+6.02 dB).
                    double neutral = 0, max = 0, min = 0;
                    Step("reading the envelope scale", delegate { neutral = envelope.Neutral; max = envelope.Max; min = envelope.Min; });
                    string problem = OutputRules.EnvelopeProblem(neutral, min, max, points);
                    if (problem != null) throw new ArgumentException("Volume envelope: " + problem + ". Nothing was written.");
                    Step("clearing envelope points", delegate { envelope.Points.Clear(); });
                    // Measured in VEGAS 23: a point at 0 s survives Clear and cannot be added again; overwrite it.
                    for (int i = 0; i < points.Count; i++)
                    {
                        double[] point = points[i];
                        EnvelopePoint at = envelope.Points.GetPointAtX(Time(point[0]));
                        if (at != null) Step("setting envelope point " + i, delegate { at.Y = Linear(point[1]); });
                        else Step("writing envelope point " + i, delegate { envelope.Points.Add(new EnvelopePoint(Time(point[0]), Linear(point[1]))); });
                    }
                    // A surviving 0 s point that was not requested holds the first requested level, so nothing ramps in.
                    EnvelopePoint origin = envelope.Points.GetPointAtX(Time(0));
                    if (origin != null && points[0][0] > 0) Step("aligning the 0 s point", delegate { origin.Y = Linear(points[0][1]); });
                }
                if (p.ContainsKey("volume_db")) track.Volume = (float)Linear(gainDb);
                undo.Commit();
            }
            catch
            {
                // Remove what this call attached so a refused or failed request leaves no envelope behind.
                if (created != null) try { track.Envelopes.Remove(created); } catch (Exception) { }
                throw;
            }
            vegas.UpdateUI();
            return new Dictionary<string, object>
            {
                { "track_index", index }, { "volume", track.Volume }, { "volume_db", Db(track.Volume) }, { "volume_envelope", EnvelopeInfo(track) }
            };
        }

        private static readonly Dictionary<string, VideoKeyframeType> Interpolations = new Dictionary<string, VideoKeyframeType>
        {
            { "linear", VideoKeyframeType.Linear }, { "hold", VideoKeyframeType.Hold }, { "slow", VideoKeyframeType.Slow },
            { "fast", VideoKeyframeType.Fast }, { "smooth", VideoKeyframeType.Smooth }, { "sharp", VideoKeyframeType.Sharp }
        };

        private static VideoMotionBounds Rectangle(double x, double y, double width, double height)
        {
            return new VideoMotionBounds(new VideoMotionVertex((float)x, (float)y), new VideoMotionVertex((float)(x + width), (float)y),
                new VideoMotionVertex((float)(x + width), (float)(y + height)), new VideoMotionVertex((float)x, (float)(y + height)));
        }

        // Pan/crop as a source-pixel rectangle per keyframe (origin top-left). A rectangle larger than the
        // source shrinks it inside the frame; a smaller one crops and zooms. Time is relative to the event start.
        private object SetEventMotion(Dictionary<string, object> p, DateTime expires)
        {
            Protocol.Keys(p, "event_id", "track_index", "event_index", "keyframes", "replace");
            VideoEvent ev = Event(p) as VideoEvent;
            if (ev == null) throw new ArgumentException("Selected event is not a video event.");
            if (ev.Locked) throw new ArgumentException("Selected event is locked.");
            VideoStream stream = ev.ActiveTake == null ? null : ev.ActiveTake.MediaStream as VideoStream;
            if (stream == null) throw new ArgumentException("Event has no video source take.");
            double duration = Seconds(ev.Length);
            List<double[]> keys = new List<double[]>(); List<VideoKeyframeType> types = new List<VideoKeyframeType>(); double previous = -1;
            foreach (object raw in Protocol.Array(p, "keyframes", 16))
            {
                Dictionary<string, object> key = Protocol.Object(raw, "keyframe");
                Protocol.Keys(key, "time", "x", "y", "width", "height", "interpolation");
                double time = Protocol.Number(key, "time", 0, 2592000);
                string timeProblem = OutputRules.KeyframeTimeProblem(keys.Count, time, previous, duration);
                if (timeProblem != null) throw new ArgumentException(timeProblem);
                double width = Protocol.Number(key, "width", 1, 100000), height = Protocol.Number(key, "height", 1, 100000);
                keys.Add(new double[] { time, Protocol.Number(key, "x", -100000, 100000), Protocol.Number(key, "y", -100000, 100000), width, height });
                string name = key.ContainsKey("interpolation") ? Protocol.String(key, "interpolation") : "linear"; VideoKeyframeType type;
                if (!Interpolations.TryGetValue(name, out type)) throw new ArgumentException("interpolation must be linear, hold, slow, fast, smooth or sharp.");
                types.Add(type); previous = time;
            }
            VideoMotionKeyframes existing = ev.VideoMotion.Keyframes;
            bool untouched = existing.Count == 1 && existing[0].Rotation == 0
                && Math.Abs(existing[0].TopLeft.X) < 0.5 && Math.Abs(existing[0].TopLeft.Y) < 0.5
                && Math.Abs(existing[0].BottomRight.X - stream.Width) < 0.5 && Math.Abs(existing[0].BottomRight.Y - stream.Height) < 0.5;
            if (!untouched && !Protocol.Boolean(p, "replace", false))
                throw new ArgumentException("The event already has pan/crop; pass replace=true to replace it.");
            Protocol.EnsureFresh(expires);
            using (UndoGuard undo = new UndoGuard(this, "CutBridge event motion"))
            {
                Step("removing earlier keyframes", delegate { for (int i = existing.Count - 1; i > 0; i--) existing.RemoveAt(i); });
                for (int i = 1; i < keys.Count; i++)
                {
                    double at = keys[i][0];
                    Step("adding keyframe " + i, delegate { existing.Add(new VideoMotionKeyframe(Time(at))); });
                }
                // Write through the keyframes VEGAS stored, matched by position, not through the objects passed to Add.
                for (int i = 0; i < keys.Count; i++)
                {
                    int index = i; VideoMotionKeyframe stored = null;
                    foreach (VideoMotionKeyframe candidate in existing)
                        if (Math.Abs(Seconds(candidate.Position) - keys[i][0]) < 0.0005) stored = candidate;
                    if (stored == null) throw new InvalidOperationException("VEGAS did not keep the keyframe at " + N(keys[i][0]) + " s.");
                    Step("setting keyframe " + i, delegate
                    {
                        if (stored.Rotation != 0) stored.RotateBy(-stored.Rotation);
                        stored.Bounds = Rectangle(keys[index][1], keys[index][2], keys[index][3], keys[index][4]); stored.Type = types[index];
                    });
                }
                undo.Commit();
            }
            vegas.UpdateUI();
            Dictionary<string, object> receipt = EventReceipt(ev);
            receipt["source_size"] = new int[] { stream.Width, stream.Height };
            receipt["project_size"] = new int[] { project.Video.Width, project.Video.Height };
            receipt["motion"] = MotionInfo(ev);
            return receipt;
        }

        // Installed plug-ins, deduplicated: VEGAS lists the same plug-in under several folders.
        private static void Collect(PlugInNode node, string name, Dictionary<string, PlugInNode> found)
        {
            foreach (PlugInNode child in node)
            {
                if (child.IsContainer) Collect(child, name, found);
                else if ((name == null || child.Name == name) && !found.ContainsKey(child.UniqueID)) found[child.UniqueID] = child;
            }
        }

        private PlugInNode Root(string kind)
        {
            if (kind == "video") return vegas.VideoFX;
            if (kind == "transition") return vegas.Transitions;
            throw new ArgumentException("kind must be video or transition.");
        }

        private PlugInNode FindPlugIn(string kind, string name)
        {
            Dictionary<string, PlugInNode> found = new Dictionary<string, PlugInNode>();
            Collect(Root(kind), name, found);
            if (found.Count == 0) throw new ArgumentException("No installed " + kind + " plug-in named '" + name + "'. Call list_effects for exact names.");
            if (found.Count > 1) throw new ArgumentException("Several " + kind + " plug-ins are named '" + name + "'.");
            foreach (PlugInNode node in found.Values) return node;
            return null;
        }

        private static List<string> PresetNames(EffectPresets presets)
        {
            List<string> names = new List<string>();
            if (presets != null) foreach (EffectPreset preset in presets) names.Add(preset.Name);
            return names;
        }

        private static string PresetOf(Effect fx)
        {
            try { return fx.CurrentPreset == null ? null : fx.CurrentPreset.Name; }
            catch (Exception) { return null; } // VEGAS throws when the settings match no named preset
        }

        private static object ParameterValue(OFXParameter parameter)
        {
            OFXDoubleParameter d = parameter as OFXDoubleParameter; if (d != null) return d.Value;
            OFXIntegerParameter i = parameter as OFXIntegerParameter; if (i != null) return i.Value;
            OFXBooleanParameter b = parameter as OFXBooleanParameter; if (b != null) return b.Value;
            OFXChoiceParameter c = parameter as OFXChoiceParameter; if (c != null) return c.Value == null ? null : c.Value.Name;
            OFXRGBAParameter rgba = parameter as OFXRGBAParameter; if (rgba != null) return new double[] { rgba.Value.R, rgba.Value.G, rgba.Value.B, rgba.Value.A };
            OFXRGBParameter rgb = parameter as OFXRGBParameter; if (rgb != null) return new double[] { rgb.Value.R, rgb.Value.G, rgb.Value.B };
            OFXDouble2DParameter p2 = parameter as OFXDouble2DParameter; if (p2 != null) return new double[] { p2.Value.X, p2.Value.Y };
            OFXStringParameter s = parameter as OFXStringParameter; if (s != null) return s.Value;
            return null;
        }

        // Names a failed add_effect can offer: list_effects cannot list parameters of an unattached effect.
        private static string ParameterNames(Effect fx)
        {
            try
            {
                List<string> names = new List<string>();
                foreach (OFXParameter parameter in fx.OFXEffect.Parameters)
                {
                    OFXParameterType type = parameter.ParameterType;
                    if (type != OFXParameterType.Page && type != OFXParameterType.Group && type != OFXParameterType.PushButton && !parameter.Secret) names.Add(parameter.Name);
                }
                return "Available parameters: " + String.Join(", ", names.ToArray()) + ".";
            }
            catch (Exception) { return "Its parameter names could not be read."; }
        }

        private static List<object> ParametersInfo(Effect fx)
        {
            List<object> list = new List<object>();
            if (!fx.IsOFX) return list;
            foreach (OFXParameter parameter in fx.OFXEffect.Parameters)
            {
                OFXParameterType type = parameter.ParameterType;
                if (type == OFXParameterType.Page || type == OFXParameterType.Group || type == OFXParameterType.PushButton || parameter.Secret) continue;
                Dictionary<string, object> item = new Dictionary<string, object>
                {
                    { "name", parameter.Name }, { "label", parameter.Label }, { "type", type.ToString() },
                    { "can_animate", parameter.CanAnimate }, { "animated", parameter.IsAnimated }, { "value", ParameterValue(parameter) }
                };
                OFXChoiceParameter choice = parameter as OFXChoiceParameter;
                if (choice != null) { List<string> names = new List<string>(); foreach (OFXChoice c in choice.Choices) names.Add(c.Name); item["choices"] = names; }
                list.Add(item);
            }
            return list;
        }

        private static List<object> EffectsInfo(Effects effects, bool parameters)
        {
            List<object> list = new List<object>();
            foreach (Effect fx in effects)
            {
                Dictionary<string, object> item = new Dictionary<string, object>
                {
                    { "index", fx.Index }, { "plugin", fx.PlugIn == null ? null : fx.PlugIn.Name }, { "preset", PresetOf(fx) }, { "bypass", fx.Bypass }
                };
                if (parameters) item["parameters"] = ParametersInfo(fx);
                list.Add(item);
            }
            return list;
        }

        private static object TransitionInfo(Fade fade)
        {
            Effect transition = fade.Transition as Effect;
            if (transition == null) return null;
            return new Dictionary<string, object>
            {
                { "plugin", transition.PlugIn == null ? null : transition.PlugIn.Name }, { "preset", PresetOf(transition) }, { "duration", Seconds(fade.Length) }
            };
        }

        private object ListEffects(Dictionary<string, object> p)
        {
            Protocol.Keys(p, "kind", "name");
            string kind = p.ContainsKey("kind") ? Protocol.String(p, "kind") : "video";
            if (!p.ContainsKey("name"))
            {
                Dictionary<string, PlugInNode> all = new Dictionary<string, PlugInNode>();
                Collect(Root(kind), null, all);
                List<object> items = new List<object>();
                foreach (PlugInNode node in all.Values)
                    items.Add(new Dictionary<string, object> { { "name", node.Name }, { "ofx", node.IsOFX }, { "presets", PresetNames(node.Presets).Count } });
                return new Dictionary<string, object> { { "kind", kind }, { "plugins", items } };
            }
            PlugInNode plugIn = FindPlugIn(kind, Protocol.String(p, "name"));
            Dictionary<string, object> result = new Dictionary<string, object>
            {
                { "kind", kind }, { "name", plugIn.Name }, { "ofx", plugIn.IsOFX }, { "presets", PresetNames(plugIn.Presets) }
            };
            // Measured: an effect that is not attached has no OFX parameters (null reference). add_effect replies with them.
            result["parameters"] = null;
            result["parameters_note"] = "Parameters exist only on an attached effect: vegas_add_effect returns them in its receipt. Use the preset names listed here.";
            return result;
        }

        private static readonly Dictionary<string, OFXInterpolationType> OFXInterpolations = new Dictionary<string, OFXInterpolationType>
        {
            { "linear", OFXInterpolationType.Linear }, { "hold", OFXInterpolationType.Hold }, { "slow", OFXInterpolationType.Slow },
            { "fast", OFXInterpolationType.Fast }, { "smooth", OFXInterpolationType.Smooth }, { "sharp", OFXInterpolationType.Sharp }
        };

        private static double[] Numbers(Dictionary<string, object> spec, string name, int min, int max)
        {
            object[] raw = Protocol.Array(spec, name, max);
            if (raw.Length < min) throw new ArgumentException(name + " needs at least " + min + " numbers.");
            double[] values = new double[raw.Length];
            for (int i = 0; i < raw.Length; i++)
                values[i] = Protocol.Number(new Dictionary<string, object> { { name, raw[i] } }, name, -1000000, 1000000);
            return values;
        }

        // One parameter: a constant (number, boolean, choice, color or point) or number keyframes in seconds from the event start.
        private void SetParameter(Effect fx, Dictionary<string, object> spec, double duration)
        {
            Protocol.Keys(spec, "name", "number", "boolean", "choice", "color", "point", "keyframes");
            string name = Protocol.String(spec, "name");
            if (spec.Count != 2) throw new ArgumentException("Parameter '" + name + "' needs exactly one of number, boolean, choice, color, point or keyframes.");
            if (!fx.IsOFX) throw new ArgumentException("Plug-in '" + fx.PlugIn.Name + "' has no OFX parameters; use a preset.");
            OFXParameter parameter = fx.OFXEffect.FindParameterByName(name);
            if (parameter == null) throw new ArgumentException("Plug-in '" + fx.PlugIn.Name + "' has no parameter '" + name + "'. " + ParameterNames(fx));
            string wrong = "Parameter '" + name + "' is " + parameter.ParameterType + "; supply a matching value field.";
            if (spec.ContainsKey("keyframes"))
            {
                OFXDoubleParameter d = parameter as OFXDoubleParameter;
                if (d == null || !parameter.CanAnimate) throw new ArgumentException("Only animatable Double parameters take keyframes. " + wrong);
                double previous = -1;
                foreach (object raw in Protocol.Array(spec, "keyframes", 64))
                {
                    Dictionary<string, object> key = Protocol.Object(raw, "keyframe");
                    Protocol.Keys(key, "time", "number", "interpolation");
                    double time = Protocol.Number(key, "time", 0, 2592000), value = Protocol.Number(key, "number", -1000000, 1000000);
                    if (time <= previous) throw new ArgumentException("Parameter keyframe times must be strictly increasing.");
                    if (time > duration + 0.000001) throw new ArgumentException("Parameter keyframe time " + N(time) + " s is beyond the target duration (" + N(duration) + " s).");
                    string how = key.ContainsKey("interpolation") ? Protocol.String(key, "interpolation") : "linear"; OFXInterpolationType type;
                    if (!OFXInterpolations.TryGetValue(how, out type)) throw new ArgumentException("interpolation must be linear, hold, slow, fast, smooth or sharp.");
                    Step("setting " + name + " at " + N(time) + " s", delegate { d.SetValueAtTime(Time(time), value, type); });
                    previous = time;
                }
            }
            else if (spec.ContainsKey("number"))
            {
                double value = Protocol.Number(spec, "number", -1000000, 1000000);
                OFXDoubleParameter d = parameter as OFXDoubleParameter; OFXIntegerParameter i = parameter as OFXIntegerParameter;
                if (d != null) Step("setting " + name, delegate { d.Value = value; });
                else if (i != null && value == Math.Floor(value)) Step("setting " + name, delegate { i.Value = (int)value; });
                else throw new ArgumentException(wrong);
            }
            else if (spec.ContainsKey("boolean"))
            {
                OFXBooleanParameter b = parameter as OFXBooleanParameter; if (b == null) throw new ArgumentException(wrong);
                bool value = Protocol.Boolean(spec, "boolean", false);
                Step("setting " + name, delegate { b.Value = value; });
            }
            else if (spec.ContainsKey("choice"))
            {
                OFXChoiceParameter c = parameter as OFXChoiceParameter; if (c == null) throw new ArgumentException(wrong);
                string wanted = Protocol.String(spec, "choice"); OFXChoice match = null;
                foreach (OFXChoice candidate in c.Choices) if (candidate.Name == wanted) match = candidate;
                if (match == null) throw new ArgumentException("Parameter '" + name + "' has no choice '" + wanted + "'.");
                Step("setting " + name, delegate { c.Value = match; });
            }
            else if (spec.ContainsKey("color"))
            {
                double[] v = Numbers(spec, "color", 3, 4);
                foreach (double channel in v) if (channel < 0 || channel > 1) throw new ArgumentException("color channels are 0..1.");
                OFXRGBAParameter rgba = parameter as OFXRGBAParameter; OFXRGBParameter rgb = parameter as OFXRGBParameter;
                if (rgba != null) Step("setting " + name, delegate { rgba.Value = new OFXColor(v[0], v[1], v[2], v.Length == 4 ? v[3] : 1); });
                else if (rgb != null) Step("setting " + name, delegate { rgb.Value = new OFXColor(v[0], v[1], v[2]); });
                else throw new ArgumentException(wrong);
            }
            else
            {
                double[] v = Numbers(spec, "point", 2, 2);
                OFXDouble2DParameter p2 = parameter as OFXDouble2DParameter; if (p2 == null) throw new ArgumentException(wrong);
                Step("setting " + name, delegate { OFXDouble2D point = p2.Value; point.X = v[0]; point.Y = v[1]; p2.Value = point; });
            }
            Step("notifying " + name, delegate { parameter.ParameterChanged(); });
        }

        // An event (event_id or indices) or a whole video track (track_index alone, absolute index).
        private Effects EffectTarget(Dictionary<string, object> p, out double duration, out Dictionary<string, object> receipt)
        {
            if (p.ContainsKey("event_id") || p.ContainsKey("event_index"))
            {
                VideoEvent ev = Event(p) as VideoEvent;
                if (ev == null) throw new ArgumentException("Selected event is not a video event.");
                if (ev.Locked) throw new ArgumentException("Selected event is locked.");
                duration = Seconds(ev.Length); receipt = EventReceipt(ev);
                return ev.Effects;
            }
            else
            {
                int index = Protocol.Integer(p, "track_index", 0, 100000, -1);
                VideoTrack track = index >= 0 && index < project.Tracks.Count ? project.Tracks[index] as VideoTrack : null;
                if (track == null) throw new ArgumentException("Target an event (event_id or indices) or a video track (track_index alone, absolute index).");
                duration = Seconds(project.Length); receipt = new Dictionary<string, object> { { "track_index", index } };
                return track.Effects;
            }
        }

        // Adds one video effect at the end of the target's chain.
        private object AddEffect(Dictionary<string, object> p, DateTime expires)
        {
            Protocol.Keys(p, "event_id", "track_index", "event_index", "plugin", "preset", "parameters");
            double duration; Dictionary<string, object> receipt;
            Effects effects = EffectTarget(p, out duration, out receipt);
            PlugInNode plugIn = FindPlugIn("video", Protocol.String(p, "plugin"));
            string preset = p.ContainsKey("preset") ? Protocol.String(p, "preset") : null;
            if (preset != null && !PresetNames(plugIn.Presets).Contains(preset))
                throw new ArgumentException("Plug-in '" + plugIn.Name + "' has no preset '" + preset + "'. Call list_effects with its name.");
            object[] parameters = p.ContainsKey("parameters") ? Protocol.Array(p, "parameters", 32) : new object[0];
            Protocol.EnsureFresh(expires);
            Effect fx = null;
            int before = effects.Count;
            using (UndoGuard undo = new UndoGuard(this, "CutBridge add effect"))
            {
                try
                {
                    // Measured on a track: the object AddEffect returns accepts a preset but fails later reads (E_FAIL).
                    // Work through the effect VEGAS stored, last in the chain. Only an effect that grew the chain by exactly one
                    // is ours: otherwise fx stays null and nothing is removed or configured.
                    Step("adding " + plugIn.Name, delegate { effects.AddEffect(plugIn); });
                    if (effects.Count != before + 1)
                        throw new InvalidOperationException("VEGAS did not add " + plugIn.Name + " (the chain went from " + before + " to " + effects.Count + " effects).");
                    Step("reading the added effect", delegate { fx = effects[before]; });
                    if (fx.PlugIn == null || fx.PlugIn.UniqueID != plugIn.UniqueID)
                        throw new InvalidOperationException("VEGAS did not store " + plugIn.Name + " at the end of the chain.");
                    if (preset != null) Step("applying preset " + preset, delegate { fx.Preset = preset; });
                    foreach (object raw in parameters) SetParameter(fx, Protocol.Object(raw, "parameter"), duration);
                }
                catch (Exception)
                {
                    // Leave no half-configured effect behind; the error still reports unknown partial effects if removal fails.
                    // AddEffect may have grown the chain and then thrown: the new effect is the one at index `before`.
                    if (effects.Count == before + 1) try { effects.Remove(effects[before]); } catch (Exception) { }
                    throw;
                }
                undo.Commit();
            }
            vegas.UpdateUI();
            receipt["added_index"] = before;
            receipt["effects"] = EffectsInfo(effects, false);
            try { receipt["parameters"] = ParametersInfo(fx); }
            catch (Exception error) { receipt["parameters_error"] = error.Message; }
            return receipt;
        }

        private object RemoveEffect(Dictionary<string, object> p, DateTime expires)
        {
            Protocol.Keys(p, "event_id", "track_index", "event_index", "index", "plugin");
            double duration; Dictionary<string, object> receipt;
            Effects effects = EffectTarget(p, out duration, out receipt);
            int index = Protocol.Integer(p, "index", 0, 1000, -1);
            if (index < 0 || index >= effects.Count) throw new ArgumentException("Effect index out of range. Inspect get_project detail=true.");
            string name = Protocol.String(p, "plugin");
            Effect fx = effects[index];
            // The caller names the plug-in it read, so a shifted chain is refused instead of removing another effect.
            if (fx.PlugIn == null || fx.PlugIn.Name != name)
                throw new ArgumentException("Effect " + index + " is " + (fx.PlugIn == null ? "unknown" : fx.PlugIn.Name) + ", not " + name + ". Nothing was changed.");
            Protocol.EnsureFresh(expires);
            int countBefore = effects.Count; bool removed = false;
            using (UndoGuard undo = new UndoGuard(this, "CutBridge remove effect"))
            {
                Step("removing " + name, delegate { removed = effects.Remove(fx); });
                // Not committed when VEGAS removed nothing, so an unchanged timeline leaves no empty undo entry.
                if (removed) undo.Commit();
            }
            if (!removed || effects.Count != countBefore - 1)
                throw new InvalidOperationException("VEGAS did not remove " + name + " (effect count " + countBefore + " -> " + effects.Count + ").");
            vegas.UpdateUI();
            receipt["effects"] = EffectsInfo(effects, false);
            return receipt;
        }

        // A transition on an event's fade-in or fade-out. Without an overlapping neighbour it blends with the tracks below.
        private object SetTransition(Dictionary<string, object> p, DateTime expires)
        {
            Protocol.Keys(p, "event_id", "track_index", "event_index", "side", "plugin", "preset", "duration");
            VideoEvent ev = Event(p) as VideoEvent;
            if (ev == null) throw new ArgumentException("Selected event is not a video event.");
            if (ev.Locked) throw new ArgumentException("Selected event is locked.");
            string side = Protocol.String(p, "side");
            if (side != "in" && side != "out") throw new ArgumentException("side must be in or out.");
            double length = Protocol.Number(p, "duration", 0.001, 3600);
            if (length > Seconds(ev.Length)) throw new ArgumentException("duration " + N(length) + " s exceeds the event length (" + N(Seconds(ev.Length)) + " s).");
            PlugInNode plugIn = FindPlugIn("transition", Protocol.String(p, "plugin"));
            string preset = p.ContainsKey("preset") ? Protocol.String(p, "preset") : null;
            if (preset != null && !PresetNames(plugIn.Presets).Contains(preset))
                throw new ArgumentException("Transition '" + plugIn.Name + "' has no preset '" + preset + "'. Call list_effects with kind transition.");
            Fade fade = side == "in" ? ev.FadeIn : ev.FadeOut;
            Timecode previousLength = fade.Length;
            bool hadTransition = fade.Transition != null;
            Protocol.EnsureFresh(expires);
            using (UndoGuard undo = new UndoGuard(this, "CutBridge transition"))
            {
                try
                {
                    Step("setting the fade length", delegate { fade.Length = Time(length); });
                    Step("attaching " + plugIn.Name, delegate { fade.Transition = new Effect(plugIn); });
                    if (preset != null) Step("applying preset " + preset, delegate { ((Effect)fade.Transition).Preset = preset; });
                }
                catch (Exception)
                {
                    // Like add_effect: restore the fade length and drop a transition this call attached. A previous
                    // transition cannot be restored; the failure reply reports revision_after for inspection.
                    try { fade.Length = previousLength; if (!hadTransition) fade.Transition = null; } catch (Exception) { }
                    throw;
                }
                undo.Commit();
            }
            vegas.UpdateUI();
            Dictionary<string, object> receipt = EventReceipt(ev);
            receipt["transition_in"] = TransitionInfo(ev.FadeIn);
            receipt["transition_out"] = TransitionInfo(ev.FadeOut);
            return receipt;
        }

        // The event keeps its timeline start and duration; rate < 1 consumes less source (slow motion).
        private object SetEventSpeed(Dictionary<string, object> p, DateTime expires)
        {
            Protocol.Keys(p, "event_id", "track_index", "event_index", "rate");
            TrackEvent ev = Event(p);
            if (ev.Locked) throw new ArgumentException("Selected event is locked.");
            double rate = Protocol.Number(p, "rate", 0.1, 4);
            if (ev.ActiveTake == null) throw new ArgumentException("Event has no active source take.");
            double source = SourceOffset(ev);
            ValidateSource(ev.ActiveTake.Media, ev.ActiveTake.MediaStream, source, Seconds(ev.Length), rate);
            double length = Seconds(ev.Length), start = Seconds(ev.Start), previous = ev.PlaybackRate;
            Protocol.EnsureFresh(expires);
            using (UndoGuard undo = new UndoGuard(this, "CutBridge event speed"))
            {
                Step("setting the playback rate", delegate { ev.PlaybackRate = rate; });
                // Keep the same first source frame: the stored offset scales with the rate.
                Step("restoring the source position", delegate { ev.ActiveTake.Offset = TakeOffset(source, rate); });
                if (Math.Abs(Seconds(ev.Length) - length) > 0.0005) Step("restoring the event length", delegate { ev.Length = Time(length); });
                if (Math.Abs(Seconds(ev.Start) - start) > 0.0005) Step("restoring the event start", delegate { ev.Start = Time(start); });
                undo.Commit();
            }
            vegas.UpdateUI();
            Dictionary<string, object> receipt = EventReceipt(ev);
            receipt["rate"] = ev.PlaybackRate; receipt["previous_rate"] = previous;
            receipt["start"] = Seconds(ev.Start); receipt["duration"] = Seconds(ev.Length);
            receipt["source_offset"] = SourceOffset(ev);
            receipt["source_seconds_used"] = Seconds(ev.Length) * ev.PlaybackRate;
            return receipt;
        }

        // Wraps UndoBlock. When the guarded work fails (Commit never reached) and the timeline fingerprint is unchanged, the
        // block is cancelled so VEGAS keeps no empty undo entry that a later Project.Undo() would consume instead of the
        // previous job (REL-11). A failure with partial effects keeps its entry so undo_last can still revert them.
        private sealed class UndoGuard : IDisposable
        {
            private readonly Actions owner; private readonly UndoBlock block; private readonly string before; private bool committed;
            internal UndoGuard(Actions owner, string name)
            {
                this.owner = owner; before = owner.Revision(); block = new UndoBlock(owner.project, name);
            }
            internal void Commit() { committed = true; }
            public void Dispose()
            {
                string after = null;
                if (!committed) try { after = owner.Revision(); } catch (Exception) { }
                if (OutputRules.ShouldCancelUndoBlock(committed, before, after)) try { block.Cancel = true; } catch (Exception) { }
                block.Dispose();
            }
        }

        private object UndoLast(Dictionary<string, object> p)
        {
            Protocol.Keys(p, "job_id");
            string job = Protocol.String(p, "job_id");
            if (session.LastJobId == null || job != session.LastJobId)
                throw new ArgumentException("Only the most recent completed CutBridge timeline mutation in this project can be undone. Nothing was changed.");
            string current = session.RevisionBefore;
            if (current != session.LastRevisionAfter)
                throw new ArgumentException("The timeline changed after that job (by VEGAS, the user or another command). Undo refused; nothing was changed.");
            string undone = session.LastAction, expectedAfter = session.LastRevisionBefore;
            project.Undo();
            vegas.UpdateUI(); vegas.WaitForIdle();
            string after = Revision();
            // Observed in VEGAS 23: Undo can apply after this call returns. Never report false for a deferred undo.
            bool restored = after == expectedAfter;
            // Consumed only once something was restored; otherwise the same job can be retried (a late-applied undo
            // changes the revision, so the retry is then refused by the revision check above, never doubled).
            if (restored) session.LastJobId = session.LastAction = session.LastRevisionBefore = session.LastRevisionAfter = null;
            return new Dictionary<string, object>
            {
                { "undone_job_id", job }, { "undone_action", undone }, { "revision", after },
                { "restored", restored ? (object)true : null }, { "expected_revision", expectedAfter },
                { "verify", restored ? null : OutputRules.UndoNotVisibleMessage },
                { "project_token", session.ProjectToken }, { "revision_before", current }
            };
        }

        private object ListRenderers()
        {
            List<object> renderers = new List<object>();
            foreach (Renderer renderer in vegas.Renderers)
            {
                List<string> templates = new List<string>();
                foreach (RenderTemplate template in renderer.Templates)
                    if (template.IsValid()) templates.Add(template.Name);
                if (templates.Count > 0) renderers.Add(new { name = renderer.Name, extensions = renderer.FileExtensions, templates = templates });
            }
            return new { renderers = renderers };
        }

        private static string InputPath(string path)
        {
            path = Protocol.AbsolutePath(path);
            if (!File.Exists(path)) throw new ArgumentException("Input file not found: " + path);
            if (Path.GetExtension(path).Equals(".veg", StringComparison.OrdinalIgnoreCase))
                throw new ArgumentException("Nested VEGAS projects are not supported as clip inputs.");
            return path;
        }

        private Media OpenMedia(string path)
        {
            // Names the file: VEGAS's own error does not, and a bad file in a batch must be identifiable.
            Media media = null;
            Step("opening " + path, delegate { media = project.MediaPool.Find(path) ?? Media.CreateInstance(project, path); });
            if (!media.IsValid() || media.IsOffline()) throw new ArgumentException("VEGAS cannot read media: " + path);
            return media;
        }

        private static bool IsImage(Media media)
        {
            return ImageExtensions.Contains(Path.GetExtension(media.FilePath)) && media.HasVideo() && !media.HasAudio() && !media.IsImageSequence();
        }

        private static object MediaInfo(Media media)
        {
            VideoStream video = media.GetVideoStreamByIndex(0);
            return new
            {
                path = media.FilePath, duration = Seconds(media.Length), has_video = media.HasVideo(), has_audio = media.HasAudio(),
                video_duration = video == null ? 0 : Seconds(video.Length),
                audio_duration = media.GetAudioStreamByIndex(0) == null ? 0 : Seconds(media.GetAudioStreamByIndex(0).Length),
                is_image = IsImage(media), width = video == null ? 0 : video.Width, height = video == null ? 0 : video.Height,
                fps = video == null ? 0 : video.FrameRate, alpha = video == null ? null : video.AlphaChannel.ToString()
            };
        }

        private object ProbeMedia(Dictionary<string, object> p, DateTime expires)
        {
            Protocol.Keys(p, "paths");
            object[] paths = Protocol.Array(p, "paths", 100);
            foreach (object raw in paths)
                if (!(raw is string)) throw new ArgumentException("Each paths item must be a string.");
            // One unreadable file must not hide the others: it gets its own {path, error} entry.
            // A format that opens a modal dialog still blocks this thread; that cannot be caught here.
            List<object> result = new List<object>();
            foreach (string raw in paths)
            {
                Protocol.EnsureFresh(expires);
                try { result.Add(MediaInfo(OpenMedia(InputPath(raw)))); }
                catch (ArgumentException error) { result.Add(new { path = raw, error = error.Message }); }
                catch (InvalidOperationException error) { result.Add(new { path = raw, error = error.Message }); }
            }
            return new { media = result };
        }

        private object SetProject(Dictionary<string, object> p, DateTime expires)
        {
            Protocol.Keys(p, "width", "height", "fps");
            if (p.Count == 0) throw new ArgumentException("Supply at least one project property.");
            int width = Protocol.Integer(p, "width", 16, 16384, project.Video.Width);
            int height = Protocol.Integer(p, "height", 16, 16384, project.Video.Height);
            double fps = p.ContainsKey("fps") ? Protocol.Number(p, "fps", 1, 240) : project.Video.FrameRate;
            Protocol.EnsureFresh(expires);
            using (UndoGuard undo = new UndoGuard(this, "CutBridge project settings"))
            {
                if (p.ContainsKey("width")) project.Video.Width = width;
                if (p.ContainsKey("height")) project.Video.Height = height;
                if (p.ContainsKey("fps")) project.Video.FrameRate = fps;
                undo.Commit();
            }
            vegas.UpdateUI(); return new { width = project.Video.Width, height = project.Video.Height, fps = project.Video.FrameRate };
        }

        private sealed class ClipPlan
        {
            internal string Path, Name;
            internal double Start, Duration, Offset, FadeIn, FadeOut;
            internal int VideoTrack, AudioTrack;
            internal bool IncludeAudio;
            internal string Alpha;
            internal Media Media;
            internal MediaStream Video, Audio;
        }

        // Measured in VEGAS 23: a ProRes 4444 file with alpha is read as opaque until its media alpha mode is set.
        private static readonly Dictionary<string, VideoAlphaType> AlphaModes = new Dictionary<string, VideoAlphaType>
        {
            { "none", VideoAlphaType.None }, { "straight", VideoAlphaType.Straight }, { "premultiplied", VideoAlphaType.Premultiplied }
        };

        private object AddClips(Dictionary<string, object> p, DateTime expires)
        {
            Protocol.Keys(p, "clips");
            List<ClipPlan> plans = new List<ClipPlan>();
            foreach (object raw in Protocol.Array(p, "clips", 256))
            {
                Dictionary<string, object> clip = Protocol.Object(raw, "clip");
                Protocol.Keys(clip, "path", "start", "duration", "offset", "video_track", "audio_track", "include_audio", "name", "fade_in", "fade_out", "alpha");
                ClipPlan plan = new ClipPlan
                {
                    Path = InputPath(Protocol.String(clip, "path")),
                    Start = Protocol.Number(clip, "start", 0, 2592000), Duration = Protocol.Number(clip, "duration", 0.000001, 2592000),
                    Offset = Protocol.Seconds(clip, "offset", 0), FadeIn = Protocol.Seconds(clip, "fade_in", 0), FadeOut = Protocol.Seconds(clip, "fade_out", 0),
                    VideoTrack = Protocol.Integer(clip, "video_track", 0, 31, 0), AudioTrack = Protocol.Integer(clip, "audio_track", 0, 31, 0),
                    IncludeAudio = Protocol.Boolean(clip, "include_audio", true), Name = clip.ContainsKey("name") ? Protocol.String(clip, "name") : null,
                    Alpha = clip.ContainsKey("alpha") ? Protocol.String(clip, "alpha") : null
                };
                if (plan.Alpha != null && !AlphaModes.ContainsKey(plan.Alpha)) throw new ArgumentException("alpha must be none, straight or premultiplied.");
                Protocol.Fades(plan.Duration, plan.FadeIn, plan.FadeOut); plans.Add(plan);
            }
            // Open every source and validate all source ranges before adding any tracks or events.
            foreach (ClipPlan plan in plans)
            {
                Protocol.EnsureFresh(expires); plan.Media = OpenMedia(plan.Path);
                plan.Video = plan.Media.GetVideoStreamByIndex(0);
                plan.Audio = plan.IncludeAudio ? plan.Media.GetAudioStreamByIndex(0) : null;
                if (plan.Video == null && plan.Audio == null) throw new ArgumentException("Clip has no selected readable video or audio stream: " + plan.Path);
                if (plan.Alpha != null && plan.Video == null) throw new ArgumentException("alpha needs a video stream: " + plan.Path);
                if (plan.Video != null) ValidateSource(plan.Media, plan.Video, plan.Offset, plan.Duration, 1);
                if (plan.Audio != null) ValidateSource(plan.Media, plan.Audio, plan.Offset, plan.Duration, 1);
            }
            Protocol.EnsureFresh(expires);
            List<object> added = new List<object>();
            using (UndoGuard undo = new UndoGuard(this, "CutBridge add clips"))
            {
                foreach (ClipPlan plan in plans)
                {
                    TrackEvent video = null, audio = null;
                    // A media-level property: every event using this file shares it.
                    if (plan.Alpha != null) Step("setting the media alpha mode", delegate { ((VideoStream)plan.Video).AlphaChannel = AlphaModes[plan.Alpha]; });
                    if (plan.Video != null) video = AddEvent(GetTrack(true, plan.VideoTrack), plan, plan.Video);
                    if (plan.Audio != null) audio = AddEvent(GetTrack(false, plan.AudioTrack), plan, plan.Audio);
                    if (video != null) added.Add(new { track_index = video.Track.Index, event_index = video.Index, event_id = Id(video), type = "video",
                        alpha = ((VideoStream)plan.Video).AlphaChannel.ToString() });
                    if (audio != null) added.Add(new { track_index = audio.Track.Index, event_index = audio.Index, event_id = Id(audio), type = "audio" });
                    if (video != null && audio != null)
                    {
                        TrackEventGroup group = new TrackEventGroup(project);
                        project.TrackEventGroups.Add(group); group.Add(video); group.Add(audio);
                    }
                }
                undo.Commit();
            }
            vegas.UpdateUI(); return new { added_clips = plans.Count, added_events = added };
        }

        private Track GetTrack(bool video, int typedIndex)
        {
            List<Track> tracks = new List<Track>();
            foreach (Track track in project.Tracks)
                if ((video && track.IsVideo() && !((VideoTrack)track).IsAdjustmentTrack) || (!video && track.IsAudio())) tracks.Add(track);
            while (tracks.Count <= typedIndex)
            {
                Track track = video ? (Track)new VideoTrack(project, project.Tracks.Count, "CutBridge Video " + (tracks.Count + 1))
                    : new AudioTrack(project, project.Tracks.Count, "CutBridge Audio " + (tracks.Count + 1));
                project.Tracks.Add(track); tracks.Add(track);
            }
            return tracks[typedIndex];
        }

        private TrackEvent AddEvent(Track track, ClipPlan plan, MediaStream stream)
        {
            TrackEvent ev = track.IsVideo()
                ? (TrackEvent)new VideoEvent(project, Time(plan.Start), Time(plan.Duration), plan.Name ?? Path.GetFileNameWithoutExtension(plan.Path))
                : new AudioEvent(project, Time(plan.Start), Time(plan.Duration), plan.Name ?? Path.GetFileNameWithoutExtension(plan.Path));
            track.Events.Add(ev);
            Take take = Take.CreateInstance(project, stream); ev.Takes.Add(take); take.Offset = Time(plan.Offset);
            ev.Loop = false; ev.FadeIn.Length = Time(plan.FadeIn); ev.FadeOut.Length = Time(plan.FadeOut);
            return ev;
        }

        private static void ValidateSource(Media media, MediaStream stream, double offset, double duration, double rate)
        {
            if (IsImage(media))
            {
                // VEGAS stores a still's offset as -1e-7 s; anything under half a millisecond is zero.
                if (Math.Abs(offset) > 0.0005) throw new ArgumentException("Still images require source offset zero.");
                return;
            }
            double length = Seconds(stream.Length);
            if (length <= 0) throw new ArgumentException("Cannot determine source duration: " + media.FilePath);
            if (offset + duration * rate > length + 0.000001)
                throw new ArgumentException(OutputRules.SourceRangeMessage(stream is VideoStream ? "video" : "audio", offset, duration, rate, length, media.FilePath));
        }

        // event_id is stable across insertions and deletions; indices are accepted for older clients.
        // When both are supplied they must designate the same event.
        private TrackEvent Event(Dictionary<string, object> p)
        {
            TrackEvent byId = null;
            if (p.ContainsKey("event_id"))
            {
                long id = Protocol.EventId(p, "event_id");
                foreach (Track track in project.Tracks)
                    foreach (TrackEvent candidate in track.Events)
                        if (candidate.EventID == id)
                        {
                            if (byId != null) throw new ArgumentException("event_id is not unique in this project; use expected_revision with indices.");
                            byId = candidate;
                        }
                if (byId == null) throw new ArgumentException("event_id no longer exists in the open project. Nothing was changed; inspect get_project again.");
                if (!p.ContainsKey("track_index") && !p.ContainsKey("event_index")) return byId;
            }
            Protocol.Required(p, "track_index"); Protocol.Required(p, "event_index");
            int trackIndex = Protocol.Integer(p, "track_index", 0, Int32.MaxValue, -1);
            int eventIndex = Protocol.Integer(p, "event_index", 0, Int32.MaxValue, -1);
            if (trackIndex >= project.Tracks.Count || eventIndex >= project.Tracks[trackIndex].Events.Count)
                throw new ArgumentException("Event indices are out of range. Inspect get_project again.");
            TrackEvent byIndex = project.Tracks[trackIndex].Events[eventIndex];
            if (byId != null && byId.EventID != byIndex.EventID)
                throw new ArgumentException("track_index/event_index no longer designate event_id. Nothing was changed; inspect get_project again.");
            return byIndex;
        }

        private static Dictionary<string, object> EventReceipt(TrackEvent ev)
        {
            return new Dictionary<string, object> { { "track_index", ev.Track.Index }, { "event_index", ev.Index }, { "event_id", Id(ev) } };
        }

        private object EditEvent(Dictionary<string, object> p, DateTime expires)
        {
            Protocol.Keys(p, "event_id", "track_index", "event_index", "start", "duration", "offset", "mute", "fade_in", "fade_out");
            TrackEvent ev = Event(p);
            if (ev.Locked) throw new ArgumentException("Selected event is locked.");
            double start = Protocol.Seconds(p, "start", Seconds(ev.Start));
            double duration = Protocol.Seconds(p, "duration", Seconds(ev.Length));
            double offset = Protocol.Seconds(p, "offset", SourceOffset(ev));
            double fadeIn = Protocol.Seconds(p, "fade_in", Seconds(ev.FadeIn.Length));
            double fadeOut = Protocol.Seconds(p, "fade_out", Seconds(ev.FadeOut.Length));
            bool mute = Protocol.Boolean(p, "mute", ev.Mute);
            Protocol.Fades(duration, fadeIn, fadeOut);
            if (p.ContainsKey("offset") || p.ContainsKey("duration"))
            {
                if (ev.ActiveTake == null) throw new ArgumentException("Event has no active source take to edit.");
                if (ev.PlaybackRate <= 0) throw new ArgumentException("Unsupported nonpositive event playback rate.");
                ValidateSource(ev.ActiveTake.Media, ev.ActiveTake.MediaStream, offset, duration, ev.PlaybackRate);
            }
            Protocol.EnsureFresh(expires);
            using (UndoGuard undo = new UndoGuard(this, "CutBridge edit event"))
            {
                if (p.ContainsKey("start")) ev.Start = Time(start);
                if (p.ContainsKey("duration")) ev.Length = Time(duration);
                if (p.ContainsKey("offset")) ev.ActiveTake.Offset = TakeOffset(offset, ev.PlaybackRate);
                if (p.ContainsKey("mute")) ev.Mute = mute;
                if (p.ContainsKey("fade_in")) ev.FadeIn.Length = Time(fadeIn);
                if (p.ContainsKey("fade_out")) ev.FadeOut.Length = Time(fadeOut);
                undo.Commit();
            }
            vegas.UpdateUI(); return EventReceipt(ev);
        }

        private object SplitEvent(Dictionary<string, object> p, DateTime expires)
        {
            Protocol.Keys(p, "event_id", "track_index", "event_index", "position");
            TrackEvent ev = Event(p);
            if (ev.Locked) throw new ArgumentException("Selected event is locked.");
            double position = Protocol.Number(p, "position", 0, 2592000);
            double offset = position - Seconds(ev.Start);
            if (offset <= 0 || offset >= Seconds(ev.Length))
                throw new ArgumentException("Split position " + N(position) + " s must be strictly inside the selected event (" + N(Seconds(ev.Start)) + " to " + N(Seconds(ev.Start) + Seconds(ev.Length)) + " s).");
            Protocol.EnsureFresh(expires);
            TrackEvent right;
            using (UndoGuard undo = new UndoGuard(this, "CutBridge split event")) { right = ev.Split(Time(offset)); undo.Commit(); }
            vegas.UpdateUI();
            Dictionary<string, object> receipt = EventReceipt(ev);
            receipt["right_event_index"] = right.Index; receipt["right_event_id"] = Id(right);
            return receipt;
        }

        private object DeleteEvent(Dictionary<string, object> p, DateTime expires)
        {
            Protocol.Keys(p, "event_id", "track_index", "event_index"); TrackEvent ev = Event(p);
            if (ev.Locked) throw new ArgumentException("Selected event is locked.");
            Protocol.EnsureFresh(expires);
            Dictionary<string, object> receipt = EventReceipt(ev);
            using (UndoGuard undo = new UndoGuard(this, "CutBridge delete event")) { ev.Track.Events.Remove(ev); undo.Commit(); }
            vegas.UpdateUI(); receipt["deleted"] = true; return receipt;
        }

        private string OutputPath(Dictionary<string, object> p, bool projectFile)
        {
            string path = Protocol.AbsolutePath(Protocol.String(p, "path"));
            string problem = OutputRules.OutputProblem(path, projectFile, Protocol.Boolean(p, "overwrite", false), File.Exists, Directory.Exists,
                delegate(string candidate)
                {
                    if (project.MediaPool.Find(candidate) != null) return true;
                    // Canonical comparison: case, 8.3 names and trailing separators must not hide a source file.
                    foreach (Media media in project.MediaPool)
                        if (OutputRules.SamePath(media.FilePath, candidate)) return true;
                    return false;
                }, project.FilePath);
            if (problem != null) throw new ArgumentException(problem);
            return path;
        }

        private object SaveProject(Dictionary<string, object> p, DateTime expires)
        {
            Protocol.Keys(p, "path", "overwrite"); Protocol.Boolean(p, "overwrite", false);
            string path = OutputPath(p, true); Protocol.EnsureFresh(expires);
            if (!project.SaveProject(path) || !File.Exists(path)) throw new IOException("VEGAS did not save the project.");
            return new { path = path };
        }

        private object Render(Dictionary<string, object> p, DateTime expires)
        {
            Protocol.Keys(p, "path", "renderer", "template", "start", "duration", "overwrite");
            Protocol.Boolean(p, "overwrite", false);
            string path = OutputPath(p, false);
            string rendererName = Protocol.String(p, "renderer"), templateName = Protocol.String(p, "template");
            Renderer selectedRenderer = null; RenderTemplate selected = null;
            foreach (Renderer renderer in vegas.Renderers)
            {
                if (renderer.Name != rendererName) continue;
                foreach (RenderTemplate template in renderer.Templates)
                    if (template.Name == templateName && template.IsValid()) { selectedRenderer = renderer; selected = template; break; }
            }
            if (selected == null) throw new ArgumentException("Exact installed renderer/template not found; call list_renderers.");
            double start = Protocol.Seconds(p, "start", 0), projectDuration = Seconds(project.Length);
            double duration = Protocol.Seconds(p, "duration", projectDuration - start);
            if (duration <= 0 || start + duration > projectDuration + 0.000001)
                throw new ArgumentException("Render region must be positive and inside the project duration.");
            bool extensionMatches = false;
            string extension = Path.GetExtension(path);
            foreach (string allowed in selected.FileExtensions ?? selectedRenderer.FileExtensions)
                if (String.Equals(extension, "." + allowed.TrimStart('*', '.'), StringComparison.OrdinalIgnoreCase)) extensionMatches = true;
            if (!extensionMatches) throw new ArgumentException("Output extension does not match the selected render template.");
            List<string> warnings = RenderWarnings(selected, start, duration);
            string gpuNote = OutputRules.GpuNote(rendererName, templateName);
            if (gpuNote != null) warnings.Add(gpuNote);
            bool existed = File.Exists(path);
            // The visible output path is written only by a complete render: VEGAS renders to a sibling temporary file.
            string temp = OutputRules.RenderPartialPath(path, session.JobId ?? Guid.NewGuid().ToString("N"));
            if (File.Exists(temp) && !Protocol.DeleteQuietly(temp)) throw new IOException("A stale temporary render file cannot be removed: " + temp);
            Protocol.EnsureFresh(expires);
            // UseSelection renders the UI timeline selection and ignores Start/Length (see Batch Render.cs).
            RenderArgs args = new RenderArgs(project)
            {
                OutputFile = temp, RenderTemplate = selected, Start = Time(start), Length = Time(duration), UseSelection = false,
                ShowOpenButtonsOnComplete = false
            };
            RenderStatus status;
            session.ActiveRender = args;
            Stopwatch renderClock = Stopwatch.StartNew();
            try { status = project.Render(args); }
            catch (Exception) { if (File.Exists(temp)) Protocol.DeleteQuietly(temp); throw; } // only the temporary file; the final path was never touched
            finally { session.ActiveRender = null; renderClock.Stop(); }
            double elapsed = renderClock.Elapsed.TotalSeconds;
            bool tempExists = File.Exists(temp);
            if (status != RenderStatus.Complete || !tempExists)
            {
                bool removed = !tempExists || Protocol.DeleteQuietly(temp);
                throw new IOException(OutputRules.RenderFailureMessage(status.ToString(), status == RenderStatus.Canceled, tempExists, removed, path, temp, existed));
            }
            string moveError = OutputRules.Promote(temp, path, 41);
            if (moveError != null)
                throw new IOException("VEGAS finished the render but it could not be moved onto " + path + " (" + moveError + "). The finished render is kept at " + temp
                    + (existed ? "; the previous file at " + path + " is unchanged." : "."));
            return new Dictionary<string, object>
            {
                { "path", path }, { "status", status.ToString() }, { "start", start }, { "duration", duration },
                { "template", TemplateInfo(selected) }, { "warnings", warnings }, { "replaced_existing", existed },
                { "elapsed_seconds", Math.Round(elapsed, 2) }, { "realtime_factor", OutputRules.RealtimeFactor(duration, elapsed) }
            };
        }

        private static object Read(Func<object> getter)
        {
            try { return getter(); } catch (Exception) { return null; }
        }

        private static Dictionary<string, object> TemplateInfo(RenderTemplate template)
        {
            return new Dictionary<string, object>
            {
                { "name", template.Name }, { "width", Read(() => template.VideoWidth) }, { "height", Read(() => template.VideoHeight) },
                { "fps", Read(() => template.VideoFrameRate) }, { "video_codec", Read(() => template.VideoCodec) }
            };
        }

        // Measured mistake: a 60 fps capture rendered from a default 29.97 project halves the motion. Warn before it happens again.
        private List<string> RenderWarnings(RenderTemplate template, double regionStart, double regionLength)
        {
            List<string> warnings = new List<string>();
            double projectFps = project.Video.FrameRate, sourceFps = 0;
            // Effective rate = source rate x playback rate; muted events and tracks do not count. Seconds per rate give the dominant one.
            Dictionary<double, double> seconds = new Dictionary<double, double>();
            foreach (Track track in project.Tracks)
            {
                if (track.Mute) continue;
                foreach (TrackEvent ev in track.Events)
                {
                    VideoStream stream = ev.ActiveTake == null || ev.Mute ? null : ev.ActiveTake.MediaStream as VideoStream;
                    if (stream == null || ev.PlaybackRate <= 0 || IsImage(ev.ActiveTake.Media)) continue;
                    // Only what the render region covers counts: a 60 fps clip outside it must not warn.
                    double inside = OutputRules.OverlapSeconds(Seconds(ev.Start), Seconds(ev.Length), regionStart, regionLength);
                    if (inside <= 0) continue;
                    double effective = Math.Round(stream.FrameRate * ev.PlaybackRate, 3);
                    if (effective > sourceFps) sourceFps = effective;
                    double known; seconds.TryGetValue(effective, out known); seconds[effective] = known + inside;
                }
            }
            double dominant = 0, most = -1;
            foreach (KeyValuePair<double, double> item in seconds) if (item.Value > most) { most = item.Value; dominant = item.Key; }
            object fps = Read(() => template.VideoFrameRate), width = Read(() => template.VideoWidth), height = Read(() => template.VideoHeight);
            double renderFps = fps is double && (double)fps > 0 ? (double)fps : projectFps;
            if (fps is double && (double)fps > 0 && Math.Abs((double)fps - projectFps) > 0.01)
                warnings.Add("Template frame rate " + N((double)fps) + " differs from the project frame rate " + N(projectFps) + ".");
            if (OutputRules.FrameRateVerdict(sourceFps, Math.Max(projectFps, fps is double ? (double)fps : 0)) == 2)
                warnings.Add("Video sources run at " + N(sourceFps) + " fps but the render is " + N(renderFps)
                    + " fps. Set the project frame rate with set_project and choose a matching template.");
            else if (OutputRules.FrameRateVerdict(dominant, renderFps) == 1)
                warnings.Add("Note: most video runs at " + N(dominant) + " fps and the render is " + N(renderFps)
                    + " fps. The small difference is usually harmless (e.g. 60 vs 59.94); no action needed.");
            if (width is int && (int)width > 0 && height is int && ((int)width != project.Video.Width || (int)height != project.Video.Height))
                warnings.Add("Template size " + width + "x" + height + " differs from the project size " + project.Video.Width + "x" + project.Video.Height + ".");
            return warnings;
        }
    }
}
