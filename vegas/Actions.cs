using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using ScriptPortal.Vegas;

namespace CutBridge.VegasConnector
{
    // Thrown by an action that failed after partial effects so Bridge.Run merges those details into the failed reply's result.
    internal sealed class ActionFailureException : InvalidOperationException
    {
        internal readonly Dictionary<string, object> Details;
        // Set when VEGAS was asked to undo after the failure: Bridge must not read the timeline then (a read after Project.Undo() hung VEGAS).
        internal bool SkipRevisionRead;
        internal ActionFailureException(string message, Dictionary<string, object> details, Exception inner)
            : base(message, inner)
        {
            Details = details;
        }
    }

    internal sealed class Actions
    {
        private readonly Vegas vegas;
        private readonly Project project;
        private static readonly HashSet<string> ImageExtensions = new HashSet<string>(StringComparer.OrdinalIgnoreCase)
            { ".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".tga", ".psd", ".webp", ".heic" };

        private readonly Session session;

        internal Actions(Vegas host, Session state) { vegas = host; project = host.Project; session = state; }
        // The revision Execute compared with expected_revision; read actions reuse it (this instance serves one job).
        private string checkedRevision;
        // Batch only: the IDs of the events the running step makes, in reply order (null outside a batch).
        private List<long> produced;
        private void Produce(TrackEvent ev)
        {
            if (produced == null) return;
            produced.Add(ev.EventID);
            if (known != null) known[ev.EventID] = ev;
        }
        // Batch only: events by ID, so that 64 steps do not each walk a long timeline. An entry is checked before it is used.
        private Dictionary<long, TrackEvent> known;
        // One redraw per job: a batch does it once after its last step (measured with 64 steps on 1536 events: docs/verification.md).
        private void Refresh() { if (openBlocks == 0) vegas.UpdateUI(); }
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
                || action == "add_effect" || action == "remove_effect" || action == "set_effect" || action == "set_transition" || action == "undo_last"
                || action == "merge_project" || action == "set_markers" || action == "add_generated" || action == "replace_media"
                || action == "set_event_velocity" || action == "set_track_motion" || action == "add_adjustment_track" || action == "set_captions"
                || action == "add_subtitles" || action == "batch" || action == "ripple";
        }

        // Every action Execute accepts, published in the heartbeat so the server refuses an action this build lacks before
        // queueing it (a build that does not publish the list gets "Unsupported action" from Execute instead).
        internal static readonly string[] Supported =
        {
            "get_project", "list_renderers", "list_effects", "probe_media", "set_project", "add_clips", "merge_project", "edit_event",
            "split_event", "delete_event", "set_audio", "set_event_speed", "set_event_motion", "add_effect", "remove_effect", "set_effect",
            "set_markers", "add_generated", "snapshot", "preflight", "preview_effect", "new_project", "open_project", "replace_media",
            "set_event_velocity", "set_track_motion", "add_adjustment_track", "set_captions", "add_subtitles", "generate_proxies",
            "set_transition", "undo_last", "save_project", "render", "batch", "ripple", "preview_batch", "bind_protection", "protection_status"
        };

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

        // new_project replaces the whole project, so it is refused for a request made before the last open or close; it is not
        // a recorded mutation (undo_last can never revert it).
        // preview_effect adds and removes an effect within the job and keeps nothing, so it is not a recorded mutation either.
        internal static bool Writes(string action)
        {
            return Changes(action) || action == "save_project" || action == "render" || action == "new_project" || action == "open_project"
                || action == "preview_effect" || action == "generate_proxies";
        }

        internal object Execute(string action, Dictionary<string, object> p, DateTime expires)
        {
            Protocol.EnsureFresh(expires);
            string token = Protocol.TakeOptional(p, "project_token");
            string expected = Protocol.TakeOptional(p, "expected_revision"), exception = Protocol.TakeOptional(p, "protection_exception");
            if ((action == "preview_batch" || action == "bind_protection") && (token == null || expected == null))
                throw new ArgumentException(action + " needs project_token and expected_revision: it names the project it was made for. Nothing was changed.");
            if (token != null && token != session.ProjectToken)
                throw new ArgumentException("The open project changed since this command was prepared (project_token mismatch). Nothing was changed; inspect get_project again.");
            if (Writes(action) && session.RequestCreatedUtc < session.ProjectChangedUtc)
                throw new ArgumentException("A project was opened or closed after this command was created. Nothing was changed; inspect get_project again.");
            if (expected != null && expected != (checkedRevision = session.RevisionBefore ?? Revision()))
                throw new ArgumentException("The timeline changed since expected_revision. Nothing was changed; inspect get_project again.");
            object result;
            if ((action == "batch" || action == "preview_batch") && p.ContainsKey("expected_protection"))
            {
                string generation = Protocol.String(p, "expected_protection");
                ProtectionBinding active = Checked();
                if (active.State != ProtectionBinding.Enforced || active.Generation != generation)
                    throw new ArgumentException("The required protection is missing or changed. Nothing was changed. Check protection status and preview again.");
                p.Remove("expected_protection");
            }
            guard = Protect(action, p, exception, token != null && expected != null);
            switch (action)
            {
                case "bind_protection": return BindProtection(p);
                case "protection_status": return ProtectionStatus(p);
                case "get_project": return GetProject(p);
                case "list_renderers": Protocol.Keys(p); return ListRenderers();
                case "list_effects": return ListEffects(p);
                case "probe_media": return ProbeMedia(p, expires);
                case "set_project": result = SetProject(p, expires); break;
                case "add_clips": result = AddClips(p, expires); break;
                case "merge_project": result = MergeProject(p, expires); break;
                case "edit_event": result = EditEvent(p, expires); break;
                case "split_event": result = SplitEvent(p, expires); break;
                case "delete_event": result = DeleteEvent(p, expires); break;
                case "set_audio": result = SetAudio(p, expires); break;
                case "set_event_speed": result = SetEventSpeed(p, expires); break;
                case "set_event_motion": result = SetEventMotion(p, expires); break;
                case "add_effect": result = AddEffect(p, expires); break;
                case "remove_effect": result = RemoveEffect(p, expires); break;
                case "set_effect": result = SetEffect(p, expires); break;
                case "set_markers": result = SetMarkers(p, expires); break;
                case "add_generated": result = AddGenerated(p, expires); break;
                case "snapshot": return Snapshot(p, expires);
                case "preflight": return Preflight(p);
                case "preview_batch": return PreviewBatch(p, exception);
                case "preview_effect": return PreviewEffect(p, expires);
                case "new_project": return NewProject(p, expires);
                case "open_project": return OpenProject(p, expires);
                case "replace_media": result = ReplaceMedia(p, expires); break;
                case "set_event_velocity": result = SetEventVelocity(p, expires); break;
                case "set_track_motion": result = SetTrackMotion(p, expires); break;
                case "add_adjustment_track": result = AddAdjustmentTrack(p, expires); break;
                case "set_captions": result = SetCaptions(p, expires); break;
                case "add_subtitles": result = AddSubtitles(p, expires); break;
                case "generate_proxies": return GenerateProxies(p, expires);
                case "set_transition": result = SetTransition(p, expires); break;
                case "ripple": result = Ripple(p, expires); break;
                case "batch": result = Batch(p, expires); break;
                case "undo_last": return UndoLast(p);
                case "save_project": result = SaveProject(p, expires); FollowProject(Protocol.String(p, "path")); return Receipt(result, null);
                case "render": return Receipt(Render(p, expires), null);
                default: throw new ArgumentException("Unsupported action: " + action);
            }
            if (action != "batch") CheckAfterEdit();     // a batch checks before it closes its undo entry
            string after = Revision();
            session.LastReadRevision = after;
            session.LastJobId = session.JobId; session.LastAction = action;
            session.LastRevisionBefore = session.RevisionBefore; session.LastRevisionAfter = after; session.UndoRevoked = false;
            Dictionary<string, object> receipt = Receipt(result, after);
            if (guard != null) receipt["protection"] = guard.Told();
            return receipt;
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
        // Take.Media and Take.MediaPath cost about 1.4 ms per call in VEGAS 23, the other reads here microseconds (measured
        // 2026-12-06 at 5000 events): a take's path is reused while its signature holds and VEGAS reports no media pool
        // change, and only a generated take's media is read, for its generator.
        internal string Revision()
        {
            if (session.TakePathsStale) { session.TakePathsStale = false; session.TakePaths.Clear(); }
            Dictionary<long, string[]> paths = new Dictionary<long, string[]>();
            System.Text.StringBuilder text = new System.Text.StringBuilder();
            text.Append(project.Video.Width).Append('x').Append(project.Video.Height).Append('@')
                .Append(project.Video.FrameRate.ToString("R", System.Globalization.CultureInfo.InvariantCulture)).Append('|');
            text.Append('Q').Append(project.Video.RenderQuality).Append('B')
                .Append(project.Ruler.BeatsPerMinute.ToString("R", System.Globalization.CultureInfo.InvariantCulture)).Append('/').Append(project.Ruler.BeatsPerMeasure).Append('|');
            foreach (Marker marker in project.Markers) { text.Append('M').Append(marker.Position.Nanos); AppendName(text, marker.Label); }
            foreach (Region region in project.Regions) { text.Append('R').Append(region.Position.Nanos).Append('+').Append(region.Length.Nanos); AppendName(text, region.Label); }
            foreach (CommandMarker marker in project.CommandMarkers) { text.Append('K').Append(marker.Position.Nanos).Append(marker.CommandType); AppendName(text, marker.CommandParameter); }
            foreach (Track track in project.Tracks)
            {
                text.Append(OutputRules.TrackHeader(track.Index, track.IsVideo(), track.Events.Count, track.Mute, track.Solo));
                AppendName(text, track.Name);
                VideoTrack videoTrack = track as VideoTrack;
                if (videoTrack != null)
                {
                    text.Append('C').Append(videoTrack.CompositeMode).Append(':')
                        .Append(Convert.ToDouble(videoTrack.CompositeLevel).ToString("R", System.Globalization.CultureInfo.InvariantCulture));
                    try
                    {
                        InUndoBlock(delegate
                        {
                            foreach (TrackMotionKeyframe key in videoTrack.TrackMotion.MotionKeyframes)
                                text.Append('M').Append(key.Position.Nanos).Append(':').Append(key.PositionX).Append(',').Append(key.PositionY).Append(',')
                                    .Append(key.Width).Append(',').Append(key.Height).Append(',').Append(key.RotationZ).Append(key.Type);
                            return true;
                        });
                    }
                    catch (Exception) { text.Append("M?"); }
                }
                AppendEffects(text, track.Effects);
                AudioTrack audio = track as AudioTrack;
                if (audio != null)
                {
                    text.Append('V').Append(audio.Volume.ToString("R", System.Globalization.CultureInfo.InvariantCulture));
                    text.Append('|');
                }
                // Every envelope of the track, with its curves: ripple moves them all, and a changed curve is a change.
                try
                {
                    foreach (Envelope envelope in track.Envelopes)
                    {
                        text.Append('E').Append(envelope.Type);
                        foreach (EnvelopePoint point in envelope.Points)
                            text.Append(',').Append(point.X.Nanos).Append(':').Append(point.Y.ToString("R", System.Globalization.CultureInfo.InvariantCulture)).Append(point.Curve);
                    }
                    text.Append('|');
                }
                catch (Exception) { text.Append("E?"); }
                foreach (TrackEvent ev in track.Events)
                {
                    VideoEvent video = ev as VideoEvent;
                    if (video != null)
                    {
                        AppendEffects(text, video.Effects);
                        Effect fadeIn = ev.FadeIn.Transition as Effect, fadeOut = ev.FadeOut.Transition as Effect;
                        text.Append("Ti"); if (fadeIn != null) AppendEffect(text, fadeIn);
                        text.Append("To"); if (fadeOut != null) AppendEffect(text, fadeOut);
                    }
                    if (video != null)
                        foreach (VideoMotionKeyframe key in video.VideoMotion.Keyframes)
                            text.Append(OutputRules.MotionKey(key.Position.Nanos, key.TopLeft.X, key.TopLeft.Y, key.BottomRight.X, key.BottomRight.Y, key.Rotation,
                                key.Type.ToString(), key.Smoothness));
                    if (video != null)
                    {
                        text.Append('S').Append(video.ResampleMode);
                        try
                        {
                            Envelope velocity = Velocity(video);
                            if (velocity != null) foreach (EnvelopePoint point in velocity.Points)
                                text.Append('W').Append(point.X.Nanos).Append(':').Append(point.Y.ToString("R", System.Globalization.CultureInfo.InvariantCulture)).Append(point.Curve);
                        }
                        catch (Exception) { text.Append("W?"); }
                    }
                    AudioEvent audioEvent = ev as AudioEvent;
                    if (audioEvent != null) { text.Append('Z').Append(audioEvent.Normalize ? 1 : 0); AppendEffects(text, audioEvent.Effects); }
                    text.Append('F').Append(ev.FadeIn.Curve).Append('/').Append(ev.FadeOut.Curve).Append('G')
                        .Append(ev.FadeIn.Gain.ToString("R", System.Globalization.CultureInfo.InvariantCulture));
                    Take take = ev.ActiveTake;
                    bool generated = take != null && take.IsGenerator;
                    // A title's text and style live on its generated media, not on the event.
                    Media media = generated ? take.Media : null;
                    if (media != null && media.Generator != null) AppendEffect(text, media.Generator);
                    AppendName(text, ev.Name);
                    string path = null;
                    if (take != null)
                    {
                        string[] known = OutputRules.TakePath(session.TakePaths, ev.EventID, OutputRules.TakeSignature(take.Name, take.StreamIndex, generated),
                            delegate { return take.MediaPath; });
                        paths[ev.EventID] = known; path = known[1];
                    }
                    text.Append(ev.EventID).Append(',').Append(ev.Start.Nanos).Append(',').Append(ev.Length.Nanos).Append(',')
                        .Append(take == null ? "" : take.Offset.Nanos.ToString(System.Globalization.CultureInfo.InvariantCulture)).Append(',')
                        .Append(take == null ? "" : path).Append(',').Append(ev.Mute ? 1 : 0).Append(',')
                        .Append(ev.FadeIn.Length.Nanos).Append(',').Append(ev.FadeOut.Length.Nanos).Append(',')
                        .Append(ev.PlaybackRate.ToString("R", System.Globalization.CultureInfo.InvariantCulture)).Append(';');
                }
            }
            session.TakePaths = paths;   // only the events still on the timeline
            return Protocol.Fingerprint(text.ToString());
        }

        // Length-prefixed, so a name containing separators cannot imitate another timeline.
        private static void AppendName(System.Text.StringBuilder text, string name)
        {
            text.Append('N').Append(name == null ? -1 : name.Length).Append(':').Append(name);
        }

        private static void AppendEffects(System.Text.StringBuilder text, Effects effects)
        {
            foreach (Effect fx in effects) AppendEffect(text, fx);
        }

        // Plug-in, bypass and OFX parameter values, with the keyframes of animated Double parameters. Measured on 2026-10-17:
        // a Brightness change in the Video FX window raised no VEGAS change event, so this fingerprint is its only trace (CB-03).
        // Secret parameters are plug-in state, not settings. Every parameter is read on each revision: these reads cost
        // microseconds (live check 13, 2026-12-06), and no change event would invalidate a cache of them.
        private static void AppendEffect(System.Text.StringBuilder text, Effect fx)
        {
            text.Append('X').Append(fx.PlugIn == null ? "" : fx.PlugIn.UniqueID).Append(fx.Bypass ? 'b' : 'a');
            try
            {
                if (!fx.IsOFX) { AppendName(text, PresetOf(fx)); return; } // audio plug-ins: the preset is all that can be read
                foreach (OFXParameter parameter in fx.OFXEffect.Parameters)
                {
                    OFXParameterType type = parameter.ParameterType;
                    if (type == OFXParameterType.Page || type == OFXParameterType.Group || type == OFXParameterType.PushButton || parameter.Secret) continue;
                    AppendName(text, parameter.Name);
                    text.Append('=').Append(OutputRules.FingerprintValue(ParameterValue(parameter)));
                    OFXDoubleParameter animated = parameter as OFXDoubleParameter;
                    if (animated != null && parameter.IsAnimated)
                        foreach (OFXDoubleKeyframe key in animated.Keyframes)
                            text.Append('K').Append(key.Time.Nanos).Append(':').Append(OutputRules.FingerprintValue(key.Value)).Append(key.Interpolation);
                }
            }
            catch (Exception) { text.Append("P?"); } // unreadable parameters: the plug-in and bypass still count
        }

        // Counts always; with detail, the markers and regions themselves (at most 500 of each) and the ruler tempo.
        private Dictionary<string, object> MarkersInfo(bool detail)
        {
            Dictionary<string, object> info = new Dictionary<string, object>
            {
                { "marker_count", project.Markers.Count }, { "region_count", project.Regions.Count },
                { "bpm", project.Ruler.BeatsPerMinute }, { "beats_per_measure", project.Ruler.BeatsPerMeasure },
                { "caption_count", project.CommandMarkers.Count }
            };
            if (!detail) return info;
            List<object> captions = new List<object>();
            foreach (CommandMarker marker in project.CommandMarkers)
                if (captions.Count < 500) captions.Add(new Dictionary<string, object> { { "time", Seconds(marker.Position) }, { "kind", CaptionKind(marker.CommandType) }, { "text", marker.CommandParameter } });
            info["captions"] = captions;
            List<object> markers = new List<object>(), regions = new List<object>();
            foreach (Marker marker in project.Markers) if (markers.Count < 500) markers.Add(new Dictionary<string, object> { { "time", Seconds(marker.Position) }, { "label", marker.Label } });
            foreach (Region region in project.Regions)
                if (regions.Count < 500) regions.Add(new Dictionary<string, object> { { "start", Seconds(region.Position) }, { "duration", Seconds(region.Length) }, { "label", region.Label } });
            info["markers"] = markers; info["regions"] = regions;
            return info;
        }

        private object GetProject(Dictionary<string, object> p)
        {
            Protocol.Keys(p, "offset", "limit", "track_indices", "start", "end", "detail", "event_ids", "summary");
            bool detail = Protocol.Boolean(p, "detail", false), summary = Protocol.Boolean(p, "summary", false);
            HashSet<long> wanted = null;
            if (p.ContainsKey("event_ids"))
            {
                wanted = new HashSet<long>();
                foreach (object raw in Protocol.Array(p, "event_ids", 100)) wanted.Add(Protocol.EventId(new Dictionary<string, object> { { "event_ids", raw } }, "event_ids"));
            }
            int offset = Protocol.Integer(p, "offset", 0, Int32.MaxValue, 0);
            int limit = Protocol.Integer(p, "limit", 1, 500, 500);
            HashSet<int> filter = p.ContainsKey("track_indices") ? Protocol.Indices(p, "track_indices", 256) : null;
            double from = Protocol.Seconds(p, "start", 0);
            double to = p.ContainsKey("end") ? Protocol.Number(p, "end", 0, 2592000) : Double.MaxValue;
            if (to <= from) throw new ArgumentException("end must be greater than start.");
            Dictionary<long, long> groups = detail ? GroupNumbers() : null;
            List<object> tracks = new List<object>();
            int matched = 0, returned = 0, total = 0;
            bool tracksTruncated = false;
            foreach (Track track in project.Tracks)
            {
                total += track.Events.Count;
                if (filter != null && !filter.Contains(track.Index)) continue;
                if (tracks.Count >= 256) { tracksTruncated = true; continue; }
                List<object> events = new List<object>(); int eventIndex = 0, trackMatched = 0;
                double first = Double.MaxValue, last = 0;
                foreach (TrackEvent ev in track.Events)
                {
                    int index = eventIndex++;
                    if (summary)
                    {
                        double begin = Seconds(ev.Start), stop = begin + Seconds(ev.Length);
                        if (!Protocol.Overlaps(begin, stop - begin, from, to)) continue;
                        trackMatched++; matched++; first = Math.Min(first, begin); last = Math.Max(last, stop);
                        continue;
                    }
                    if (wanted != null && !wanted.Contains(ev.EventID)) continue;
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
                    if (detail)
                    {
                        long group; groups.TryGetValue(ev.EventID, out group);     // valid at this revision only: VEGAS has no group identity
                        item["locked"] = ev.Locked; item["group"] = group;
                        item["fade_in_curve"] = ev.FadeIn.Curve.ToString().ToLowerInvariant(); item["fade_out_curve"] = ev.FadeOut.Curve.ToString().ToLowerInvariant();
                    }
                    if (detail && videoEvent != null)
                    {
                        item["resample_mode"] = ResampleName(videoEvent.ResampleMode);
                        item["motion"] = MotionInfo(videoEvent);
                        item["effects"] = EffectsInfo(videoEvent.Effects, false);
                        item["transition_in"] = TransitionInfo(ev.FadeIn);
                        item["transition_out"] = TransitionInfo(ev.FadeOut);
                        item["velocity"] = VelocityInfo(videoEvent);
                        Media generated = take == null || !take.IsGenerator ? null : take.Media;   // Take.Media costs about 1.4 ms
                        if (generated != null && generated.Generator != null)
                            item["generator"] = new Dictionary<string, object> { { "plugin", generated.Generator.PlugIn == null ? null : generated.Generator.PlugIn.Name }, { "preset", PresetOf(generated.Generator) }, { "fingerprint", EffectFingerprint(generated.Generator) } };
                    }
                    AudioEvent audioDetail = ev as AudioEvent;
                    if (detail && audioDetail != null)
                    {
                        item["effects"] = EffectsInfo(audioDetail.Effects, false);
                        item["gain_db"] = Db(ev.FadeIn.Gain); item["normalize"] = audioDetail.Normalize;
                    }
                    events.Add(item);
                }
                Dictionary<string, object> trackItem = new Dictionary<string, object>
                {
                    { "track_index", track.Index }, { "type", track.IsVideo() ? "video" : "audio" }, { "name", track.Name },
                    { "mute", track.Mute }, { "solo", track.Solo },
                    { "event_count", track.Events.Count }, { "matched_events", trackMatched },
                    { "events_truncated", events.Count < trackMatched }, { "events", events }
                };
                if (summary)
                {
                    trackItem.Remove("events"); trackItem.Remove("events_truncated");
                    trackItem["start"] = trackMatched == 0 ? null : (object)first; trackItem["end"] = trackMatched == 0 ? null : (object)last;
                }
                AudioTrack audioTrack = track as AudioTrack;
                if (detail && audioTrack != null)
                {
                    trackItem["volume"] = audioTrack.Volume; trackItem["volume_db"] = Db(audioTrack.Volume);
                    trackItem["volume_envelope"] = EnvelopeInfo(track);
                    trackItem["effects"] = EffectsInfo(audioTrack.Effects, false);
                }
                VideoTrack videoTrack = track as VideoTrack;
                if (videoTrack != null) trackItem["adjustment"] = videoTrack.IsAdjustmentTrack;
                if (detail && videoTrack != null)
                {
                    trackItem["composite_mode"] = videoTrack.CompositeMode.ToString(); trackItem["composite_level"] = videoTrack.CompositeLevel;
                    trackItem["effects"] = EffectsInfo(videoTrack.Effects, false);
                    trackItem["track_motion"] = TrackMotionInfo(videoTrack);
                }
                tracks.Add(trackItem);
            }
            object next = !summary && matched > offset + returned ? (object)(offset + returned) : null;
            Dictionary<string, object> markers = MarkersInfo(detail);
            Dictionary<string, object> reply = new Dictionary<string, object>
            {
                { "path", project.FilePath }, { "duration", Seconds(project.Length) },
                { "video", new Dictionary<string, object> { { "width", project.Video.Width }, { "height", project.Video.Height }, { "fps", project.Video.FrameRate },
                    { "render_quality", project.Video.RenderQuality.ToString().ToLowerInvariant() } } },
                { "markers", markers }, { "tracks", tracks },
                { "track_count", project.Tracks.Count }, { "event_count", total }, { "matched_events", matched },
                { "returned_events", returned }, { "offset", offset }, { "limit", limit }, { "next_offset", next },
                { "truncated", next != null || tracksTruncated }, { "tracks_truncated", tracksTruncated },
                { "project_token", session.ProjectToken }, { "revision", session.LastReadRevision = checkedRevision ?? Revision() }
            };
            if (summary) reply["summary"] = true;
            if (wanted != null && matched < wanted.Count) reply["events_not_found"] = wanted.Count - matched;
            return reply;
        }

        // Track gain and optional volume automation. Values are read back from VEGAS after writing.
        private object SetAudio(Dictionary<string, object> p, DateTime expires)
        {
            Protocol.Keys(p, "track_index", "volume_db", "envelope", "replace_envelope", "trim_to_project");
            Protocol.Required(p, "track_index");
            int index = Protocol.Integer(p, "track_index", 0, 100000, -1);
            AudioTrack track = index >= 0 && index < project.Tracks.Count ? project.Tracks[index] as AudioTrack : null;
            if (track == null)
            {
                List<int> audioTracks = new List<int>();
                for (int i = 0; i < project.Tracks.Count; i++) if (project.Tracks[i] is AudioTrack) audioTracks.Add(i);
                throw new ArgumentException(OutputRules.AudioTrackMessage(audioTracks));
            }
            AudioStep step = AudioStep.Parse(p, Seconds(project.Length));
            double gainDb = step.GainDb;
            int duckIntervals = step.DuckIntervals;
            List<double[]> points = step.Points;
            Envelope existing = track.Envelopes.FindByType(EnvelopeType.Volume);
            if (points != null && existing != null && existing.Points.Count > 0 && !step.Replace) throw new ArgumentException(AudioStep.NeedsReplace);
            List<Timecode> savedTimes = null; List<double> savedValues = null; List<CurveType> savedCurves = null;
            if (points != null && existing != null)
            {
                // Validate against VEGAS's reported scale and snapshot existing points before opening the undo block or clearing.
                double neutral = 0, max = 0, min = 0;
                Step("reading the envelope scale", delegate { neutral = existing.Neutral; max = existing.Max; min = existing.Min; });
                string existingProblem = OutputRules.EnvelopeProblem(neutral, min, max, points);
                if (existingProblem != null) throw new ArgumentException("Volume envelope: " + existingProblem + ". Nothing was written.");
                savedTimes = new List<Timecode>(); savedValues = new List<double>(); savedCurves = new List<CurveType>();
                foreach (EnvelopePoint point in existing.Points) { savedTimes.Add(point.X); savedValues.Add(point.Y); savedCurves.Add(point.Curve); }
            }
            float previousVolume = track.Volume;
            Protocol.EnsureFresh(expires);
            Envelope created = null;
            bool envelopeCleared = false, volumeChanged = false;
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
                        // Points are written as linear gain; refuse when VEGAS reports another scale or range.
                        // Measured in VEGAS 23: neutral 1, max 2 (+6.02 dB).
                        double neutral = 0, max = 0, min = 0;
                        Step("reading the envelope scale", delegate { neutral = envelope.Neutral; max = envelope.Max; min = envelope.Min; });
                        string problem = OutputRules.EnvelopeProblem(neutral, min, max, points);
                        if (problem != null) throw new ArgumentException("Volume envelope: " + problem + ". Nothing was written.");
                    }
                    Step("clearing envelope points", delegate { envelope.Points.Clear(); });
                    envelopeCleared = true;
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
                if (p.ContainsKey("volume_db"))
                {
                    Step("setting the track volume", delegate { track.Volume = (float)Linear(gainDb); });
                    volumeChanged = true;
                }
                undo.Commit();
            }
            catch (Exception error)
            {
                // Restore track gain and any cleared/created envelope so a failure leaves the previous automation intact.
                List<string> rollbackErrors = new List<string>();
                if (volumeChanged)
                    try { track.Volume = previousVolume; }
                    catch (Exception rollbackError) { rollbackErrors.Add("track volume: " + rollbackError.Message); }
                if (created != null)
                    try { track.Envelopes.Remove(created); }
                    catch (Exception rollbackError) { rollbackErrors.Add("removing volume envelope: " + rollbackError.Message); }
                else if (envelopeCleared && existing != null && savedTimes != null)
                {
                    try
                    {
                        existing.Points.Clear();
                        for (int i = 0; i < savedTimes.Count; i++)
                        {
                            EnvelopePoint at = existing.Points.GetPointAtX(savedTimes[i]);
                            if (at != null) { at.Y = savedValues[i]; at.Curve = savedCurves[i]; }
                            else existing.Points.Add(new EnvelopePoint(savedTimes[i], savedValues[i], savedCurves[i]));
                        }
                    }
                    catch (Exception rollbackError) { rollbackErrors.Add("restoring volume envelope: " + rollbackError.Message); }
                }
                if (rollbackErrors.Count > 0)
                    throw new InvalidOperationException(OutputRules.RollbackFailureMessage(error.Message, rollbackErrors), error);
                throw;
            }
            Refresh();
            var receipt = new Dictionary<string, object>
            {
                { "track_index", index }, { "volume", track.Volume }, { "volume_db", Db(track.Volume) }, { "volume_envelope", EnvelopeInfo(track) }
            };
            if (duckIntervals > 0) receipt["duck_intervals_applied"] = duckIntervals;
            return receipt;
        }

        private static readonly Dictionary<string, VideoKeyframeType> Interpolations = new Dictionary<string, VideoKeyframeType>
        {
            { "linear", VideoKeyframeType.Linear }, { "hold", VideoKeyframeType.Hold }, { "slow", VideoKeyframeType.Slow },
            { "fast", VideoKeyframeType.Fast }, { "smooth", VideoKeyframeType.Smooth }, { "sharp", VideoKeyframeType.Sharp }
        };

        private sealed class SavedMotionKeyframe
        {
            internal Timecode Position;
            internal VideoMotionVertex TopLeft, TopRight, BottomRight, BottomLeft, Center;
            internal VideoKeyframeType Type;
            internal float Smoothness;
            internal double Rotation;
        }

        private static VideoMotionBounds Rectangle(double x, double y, double width, double height)
        {
            return new VideoMotionBounds(new VideoMotionVertex((float)x, (float)y), new VideoMotionVertex((float)(x + width), (float)y),
                new VideoMotionVertex((float)(x + width), (float)(y + height)), new VideoMotionVertex((float)x, (float)(y + height)));
        }

        // Anything but one keyframe on the whole source frame.
        private static bool PanCropSet(VideoEvent ev, VideoStream stream)
        {
            VideoMotionKeyframes keys = ev.VideoMotion.Keyframes;
            return !(keys.Count == 1 && keys[0].Rotation == 0
                && Math.Abs(keys[0].TopLeft.X) < 0.5 && Math.Abs(keys[0].TopLeft.Y) < 0.5
                && Math.Abs(keys[0].BottomRight.X - stream.Width) < 0.5 && Math.Abs(keys[0].BottomRight.Y - stream.Height) < 0.5);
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
            Protocol.Required(p, "keyframes");
            BoxStep step = BoxStep.Parse(p, 16, duration);
            List<double[]> keys = step.Keys;
            List<VideoKeyframeType> types = step.Interpolations.ConvertAll(delegate (string name) { return Interpolations[name]; });
            VideoMotionKeyframes existing = ev.VideoMotion.Keyframes;
            if (PanCropSet(ev, stream) && !step.Replace) throw new ArgumentException("The event already has pan/crop; pass replace=true to replace it.");
            List<SavedMotionKeyframe> saved = new List<SavedMotionKeyframe>();
            foreach (VideoMotionKeyframe key in existing)
                saved.Add(new SavedMotionKeyframe
                {
                    Position = key.Position, TopLeft = key.TopLeft, TopRight = key.TopRight,
                    BottomRight = key.BottomRight, BottomLeft = key.BottomLeft, Center = key.Center,
                    Type = key.Type, Smoothness = key.Smoothness, Rotation = key.Rotation
                });
            Protocol.EnsureFresh(expires);
            bool mutated = false;
            using (UndoGuard undo = new UndoGuard(this, "CutBridge event motion"))
            try
            {
                mutated = true;   // before the step: a throw part way through the removal must still be rolled back
                Step("removing earlier keyframes", delegate { for (int i = existing.Count - 1; i > 0; i--) existing.RemoveAt(i); });
                for (int i = 1; i < keys.Count; i++)
                {
                    double at = keys[i][0];
                    Step("adding keyframe " + i, delegate { existing.Add(new VideoMotionKeyframe(Time(at))); });
                }
                // Match every requested keyframe to VEGAS's stored keyframes before mutating any bounds.
                List<VideoMotionKeyframe> current = new List<VideoMotionKeyframe>();
                double[] storedTimes = new double[existing.Count];
                for (int j = 0; j < existing.Count; j++) { current.Add(existing[j]); storedTimes[j] = Seconds(existing[j].Position); }
                double[] requestedTimes = new double[keys.Count];
                for (int i = 0; i < keys.Count; i++) requestedTimes[i] = keys[i][0];
                int[] matched;
                string matchError = OutputRules.MatchKeyframeTimes(requestedTimes, storedTimes, 0.0005, out matched);
                if (matchError != null) throw new InvalidOperationException(matchError);
                for (int i = 0; i < keys.Count; i++)
                {
                    int index = i; VideoMotionKeyframe stored = current[matched[i]];
                    Step("setting keyframe " + i, delegate
                    {
                        if (stored.Rotation != 0) stored.RotateBy(-stored.Rotation);
                        stored.Bounds = Rectangle(keys[index][1], keys[index][2], keys[index][3], keys[index][4]); stored.Type = types[index];
                    });
                }
                undo.Commit();
            }
            catch (Exception error)
            {
                List<string> rollbackErrors = new List<string>();
                if (mutated)
                {
                    try
                    {
                        for (int i = existing.Count - 1; i > 0; i--) existing.RemoveAt(i);
                        for (int i = 1; i < saved.Count; i++) existing.Add(new VideoMotionKeyframe(saved[i].Position));
                        bool[] used = new bool[existing.Count];
                        for (int i = 0; i < saved.Count; i++)
                        {
                            int match = -1;
                            for (int j = 0; j < existing.Count; j++)
                                if (!used[j] && existing[j].Position.Nanos == saved[i].Position.Nanos) { match = j; break; }
                            if (match < 0)
                            {
                                double bestDiff = 0.0005;
                                for (int j = 0; j < existing.Count; j++)
                                {
                                    if (used[j]) continue;
                                    double diff = Math.Abs(Seconds(existing[j].Position) - Seconds(saved[i].Position));
                                    if (diff < bestDiff) { match = j; bestDiff = diff; }
                                }
                            }
                            if (match < 0) { rollbackErrors.Add("keyframe at " + N(Seconds(saved[i].Position)) + " s"); continue; }
                            used[match] = true;
                            VideoMotionKeyframe restored = existing[match];
                            if (restored.Rotation != 0) restored.RotateBy(-restored.Rotation);
                            restored.Bounds = new VideoMotionBounds(saved[i].TopLeft, saved[i].TopRight, saved[i].BottomRight, saved[i].BottomLeft);
                            restored.Center = saved[i].Center;
                            restored.Type = saved[i].Type;
                            restored.Smoothness = saved[i].Smoothness;
                            if (Math.Abs(restored.Rotation - saved[i].Rotation) > 0.000001) restored.Rotation = saved[i].Rotation;
                        }
                    }
                    catch (Exception rollbackError) { rollbackErrors.Add("restoring pan/crop: " + rollbackError.Message); }
                }
                if (rollbackErrors.Count > 0)
                    throw new InvalidOperationException(OutputRules.RollbackFailureMessage(error.Message, rollbackErrors), error);
                throw;
            }
            Refresh();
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
            if (kind == "audio") return vegas.AudioFX;
            throw new ArgumentException("kind must be video, audio or transition.");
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
                OFXDoubleParameter animated = parameter as OFXDoubleParameter;
                if (animated != null && parameter.IsAnimated)
                {
                    // Times in seconds from the event start, as add_effect writes them; at most 64 listed, all counted.
                    List<object> keys = new List<object>(); int total = 0;
                    foreach (OFXDoubleKeyframe key in animated.Keyframes)
                        if (total++ < 64)
                            keys.Add(new Dictionary<string, object> { { "time", Seconds(key.Time) }, { "number", key.Value }, { "interpolation", InterpolationName(key.Interpolation) } });
                    item["keyframes"] = keys; item["keyframes_total"] = total;
                }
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
                    { "index", fx.Index }, { "plugin", fx.PlugIn == null ? null : fx.PlugIn.Name }, { "preset", PresetOf(fx) }, { "bypass", fx.Bypass },
                    { "fingerprint", EffectFingerprint(fx) }
                };
                string lut = LutPath(fx);
                if (lut != null) item["lut_path"] = lut;
                if (parameters) { item["ofx"] = fx.IsOFX; item["parameters"] = ParametersInfo(fx); }
                list.Add(item);
            }
            return list;
        }

        // The table file an effect reads, or null: its content can change under the same name, which no fingerprint of the settings shows.
        private static string LutPath(Effect fx)
        {
            try
            {
                if (!fx.IsOFX) return null;
                foreach (OFXParameter parameter in fx.OFXEffect.Parameters)
                {
                    OFXStringParameter text = parameter as OFXStringParameter;
                    if (text != null && parameter.Name.IndexOf("lut", StringComparison.OrdinalIgnoreCase) >= 0 && parameter.Name.IndexOf("file", StringComparison.OrdinalIgnoreCase) >= 0
                        && !String.IsNullOrEmpty(text.Value)) return text.Value;
                }
            }
            catch (Exception) { }     // unreadable parameters: the fingerprint already says so
            return null;
        }

        // Two effects with one fingerprint have the same plug-in, bypass, settings and keyframes, as far as VEGAS lets them be read.
        private static string EffectFingerprint(Effect fx)
        {
            System.Text.StringBuilder text = new System.Text.StringBuilder();
            AppendEffect(text, fx);
            return Protocol.Fingerprint(text.ToString());
        }

        private static object TransitionInfo(Fade fade)
        {
            Effect transition = fade.Transition as Effect;
            if (transition == null) return null;
            return new Dictionary<string, object>
            {
                { "plugin", transition.PlugIn == null ? null : transition.PlugIn.Name }, { "preset", PresetOf(transition) }, { "duration", Seconds(fade.Length) },
                { "fingerprint", EffectFingerprint(transition) }
            };
        }

        private static string InterpolationName(OFXInterpolationType type)
        {
            foreach (KeyValuePair<string, OFXInterpolationType> pair in OFXInterpolations) if (pair.Value == type) return pair.Key;
            return type.ToString().ToLowerInvariant();
        }

        // A generated media's generator (a title's text and style), and every event that shows it: changing it changes them all.
        private Dictionary<string, object> GeneratorInfo(Media media)
        {
            Effect generator = media.Generator;
            return new Dictionary<string, object>
            {
                { "plugin", generator.PlugIn == null ? null : generator.PlugIn.Name }, { "preset", PresetOf(generator) }, { "ofx", generator.IsOFX },
                { "parameters", ParametersInfo(generator) }, { "shared_by", EventsUsing(media) }
            };
        }

        private List<string> EventsUsing(Media media)
        {
            List<string> ids = new List<string>();
            foreach (Track track in project.Tracks)
                foreach (TrackEvent ev in track.Events)
                    foreach (Take take in ev.Takes)
                        if (take.Media != null && take.Media.MediaID.Equals(media.MediaID)) { ids.Add(Id(ev)); break; }
            return ids;
        }

        // One chain read back, an event's (event_id) or a track's (track_index): each effect with its parameters and keyframes,
        // and for an event its generator. Read-only: no undo block, nothing written; a locked event can be read.
        private object InspectEffects(Dictionary<string, object> p)
        {
            if (p.ContainsKey("kind") || p.ContainsKey("name"))
                throw new ArgumentException("kind and name list installed plug-ins; inspect a chain with event_id or track_index alone.");
            double duration; Dictionary<string, object> target; string kind;
            Effects effects = EffectTarget(p, out duration, out target, out kind, true);
            Dictionary<string, object> result = new Dictionary<string, object> { { "target", target }, { "kind", kind }, { "effects", EffectsInfo(effects, true) } };
            if (p.ContainsKey("event_id"))
            {
                Take take = Event(p).ActiveTake;
                Media media = take == null ? null : take.Media;
                result["generator"] = media != null && media.Generator != null ? GeneratorInfo(media) : null;
            }
            result["project_token"] = session.ProjectToken; result["revision"] = checkedRevision ?? Revision();
            return result;
        }

        private object ListEffects(Dictionary<string, object> p)
        {
            Protocol.Keys(p, "kind", "name", "event_id", "track_index");
            if (p.ContainsKey("event_id") || p.ContainsKey("track_index")) return InspectEffects(p);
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

        private sealed class ParsedKeyframe
        {
            internal double Time, Value;
            internal OFXInterpolationType Type;
        }

        private sealed class ParsedParameter
        {
            internal OutputRules.EffectParameterRequest Request;
            internal bool BoolValue;
            internal string TextValue;
            internal double[] PointValue;
            internal List<ParsedKeyframe> Keyframes;
        }

        private static ParsedParameter TextParameter(string rtf)
        {
            return new ParsedParameter
            {
                Request = new OutputRules.EffectParameterRequest { Name = "Text", Field = "text" },
                TextValue = rtf
            };
        }

        // Parses and validates every parameter spec (and all its keyframes) before opening an undo block or mutating VEGAS.
        private static List<ParsedParameter> ParseParameters(object[] rawParameters, double duration)
        {
            List<ParsedParameter> parsed = new List<ParsedParameter>();
            if (rawParameters == null) return parsed;
            foreach (object raw in rawParameters)
            {
                Dictionary<string, object> spec = Protocol.Object(raw, "parameter");
                Protocol.Keys(spec, "name", "number", "boolean", "choice", "color", "point", "text", "keyframes");
                string name = Protocol.String(spec, "name");
                if (spec.Count != 2) throw new ArgumentException("Parameter '" + name + "' needs exactly one of number, boolean, choice, color, point, text or keyframes.");
                ParsedParameter item = new ParsedParameter { Request = new OutputRules.EffectParameterRequest { Name = name } };
                if (spec.ContainsKey("keyframes"))
                {
                    item.Request.Field = "keyframes";
                    List<ParsedKeyframe> keys = new List<ParsedKeyframe>();
                    List<double> times = new List<double>();
                    double previous = -1;
                    foreach (object rawKey in Protocol.Array(spec, "keyframes", 64))
                    {
                        Dictionary<string, object> key = Protocol.Object(rawKey, "keyframe");
                        Protocol.Keys(key, "time", "number", "interpolation");
                        double time = Protocol.Number(key, "time", 0, 2592000), value = Protocol.Number(key, "number", -1000000, 1000000);
                        string timeProblem = OutputRules.ParameterKeyframeTimeProblem(time, previous, duration);
                        if (timeProblem != null) throw new ArgumentException(timeProblem);
                        string how = key.ContainsKey("interpolation") ? Protocol.String(key, "interpolation") : "linear"; OFXInterpolationType type;
                        if (!OFXInterpolations.TryGetValue(how, out type)) throw new ArgumentException("interpolation must be linear, hold, slow, fast, smooth or sharp.");
                        keys.Add(new ParsedKeyframe { Time = time, Value = value, Type = type });
                        times.Add(time);
                        previous = time;
                    }
                    item.Keyframes = keys;
                    item.Request.KeyframeTimes = times.ToArray();
                }
                else if (spec.ContainsKey("number"))
                {
                    item.Request.Field = "number";
                    item.Request.Number = Protocol.Number(spec, "number", -1000000, 1000000);
                }
                else if (spec.ContainsKey("boolean"))
                {
                    item.Request.Field = "boolean";
                    item.BoolValue = Protocol.Boolean(spec, "boolean", false);
                }
                else if (spec.ContainsKey("choice"))
                {
                    item.Request.Field = "choice";
                    item.Request.Choice = Protocol.String(spec, "choice");
                }
                else if (spec.ContainsKey("color"))
                {
                    item.Request.Field = "color";
                    double[] v = Numbers(spec, "color", 3, 4);
                    foreach (double channel in v) if (channel < 0 || channel > 1) throw new ArgumentException("color channels are 0..1.");
                    item.Request.Color = v;
                }
                else if (spec.ContainsKey("text"))
                {
                    item.Request.Field = "text";
                    item.TextValue = Protocol.String(spec, "text");
                }
                else
                {
                    item.Request.Field = "point";
                    item.PointValue = Numbers(spec, "point", 2, 2);
                }
                parsed.Add(item);
            }
            return parsed;
        }

        // Validates every parsed parameter against an attached effect's OFX descriptors before any preset or parameter is written.
        private static void ValidateParametersFor(Effect fx, IList<ParsedParameter> parsed, double duration)
        {
            if (parsed == null || parsed.Count == 0) return;
            List<OutputRules.EffectParameterRequest> requests = new List<OutputRules.EffectParameterRequest>(parsed.Count);
            Dictionary<string, OutputRules.EffectParameterInfo> available = new Dictionary<string, OutputRules.EffectParameterInfo>(StringComparer.Ordinal);
            bool anyMissing = false;
            foreach (ParsedParameter item in parsed)
            {
                requests.Add(item.Request);
                if (!fx.IsOFX || available.ContainsKey(item.Request.Name)) continue;
                OFXParameter parameter = fx.OFXEffect.FindParameterByName(item.Request.Name);
                if (parameter == null) { anyMissing = true; continue; }
                string[] choices = null;
                OFXChoiceParameter choice = parameter as OFXChoiceParameter;
                if (choice != null)
                {
                    List<string> names = new List<string>();
                    foreach (OFXChoice candidate in choice.Choices) names.Add(candidate.Name);
                    choices = names.ToArray();
                }
                available[item.Request.Name] = new OutputRules.EffectParameterInfo
                {
                    Type = parameter.ParameterType.ToString(), CanAnimate = parameter.CanAnimate, Choices = choices
                };
            }
            string plugInName = fx.PlugIn == null ? "unknown" : fx.PlugIn.Name;
            string problem = OutputRules.ValidateEffectParameters(plugInName, fx.IsOFX, available, anyMissing ? ParameterNames(fx) : "", requests, duration);
            if (problem != null) throw new ArgumentException(problem);
        }

        private static void ApplyParameters(Effect fx, IList<ParsedParameter> parsed)
        {
            foreach (ParsedParameter item in parsed) ApplyParameter(fx, item);
        }

        // One validated parameter: a constant (number, boolean, choice, color, text or point) or number keyframes in seconds from the event start.
        private static void ApplyParameter(Effect fx, ParsedParameter item)
        {
            string name = item.Request.Name;
            OFXParameter parameter = fx.OFXEffect.FindParameterByName(name);
            if (parameter == null) throw new InvalidOperationException("Plug-in '" + (fx.PlugIn == null ? "unknown" : fx.PlugIn.Name) + "' has no parameter '" + name + "'.");
            if (item.Request.Field == "keyframes")
            {
                OFXDoubleParameter d = (OFXDoubleParameter)parameter;
                foreach (ParsedKeyframe key in item.Keyframes)
                {
                    ParsedKeyframe k = key;
                    Step("setting " + name + " at " + N(k.Time) + " s", delegate { d.SetValueAtTime(Time(k.Time), k.Value, k.Type); });
                }
            }
            else if (item.Request.Field == "number")
            {
                OFXDoubleParameter d = parameter as OFXDoubleParameter; OFXIntegerParameter i = parameter as OFXIntegerParameter;
                if (d != null) Step("setting " + name, delegate { d.Value = item.Request.Number; });
                else Step("setting " + name, delegate { i.Value = (int)item.Request.Number; });
            }
            else if (item.Request.Field == "boolean")
            {
                OFXBooleanParameter b = (OFXBooleanParameter)parameter;
                Step("setting " + name, delegate { b.Value = item.BoolValue; });
            }
            else if (item.Request.Field == "choice")
            {
                OFXChoiceParameter c = (OFXChoiceParameter)parameter;
                OFXChoice match = null;
                foreach (OFXChoice candidate in c.Choices) if (candidate.Name == item.Request.Choice) match = candidate;
                if (match == null) throw new ArgumentException("Parameter '" + name + "' has no choice '" + item.Request.Choice + "'.");
                Step("setting " + name, delegate { c.Value = match; });
            }
            else if (item.Request.Field == "color")
            {
                double[] v = item.Request.Color;
                OFXRGBAParameter rgba = parameter as OFXRGBAParameter; OFXRGBParameter rgb = parameter as OFXRGBParameter;
                if (rgba != null) Step("setting " + name, delegate { rgba.Value = new OFXColor(v[0], v[1], v[2], v.Length == 4 ? v[3] : 1); });
                else Step("setting " + name, delegate { rgb.Value = new OFXColor(v[0], v[1], v[2]); });
            }
            else if (item.Request.Field == "text")
            {
                OFXStringParameter s = (OFXStringParameter)parameter;
                Step("setting " + name, delegate { s.Value = item.TextValue; });
            }
            else
            {
                double[] v = item.PointValue;
                OFXDouble2DParameter p2 = (OFXDouble2DParameter)parameter;
                Step("setting " + name, delegate { OFXDouble2D point = p2.Value; point.X = v[0]; point.Y = v[1]; p2.Value = point; });
            }
            Step("notifying " + name, delegate { parameter.ParameterChanged(); });
        }

        // An event (event_id or indices) or a whole video track (track_index alone, absolute index).
        // The effect chain of an event or a track, video or audio (kind). Audio plug-ins are DirectX/VST, not OFX: presets only
        // (probe 2026-10-22: Track Compressor on a track and on an event took a preset, read it back, bypassed and was removed).
        private Effects EffectTarget(Dictionary<string, object> p, out double duration, out Dictionary<string, object> receipt, out string kind, bool reading = false)
        {
            if (p.ContainsKey("event_id") || p.ContainsKey("event_index"))
            {
                TrackEvent ev = Event(p);
                if (ev.Locked && !reading) throw new ArgumentException("Selected event is locked.");
                duration = Seconds(ev.Length); receipt = EventReceipt(ev);
                VideoEvent video = ev as VideoEvent;
                kind = video != null ? "video" : "audio";
                return video != null ? video.Effects : ((AudioEvent)ev).Effects;
            }
            else
            {
                int index = Protocol.Integer(p, "track_index", 0, 100000, -1);
                Track track = index >= 0 && index < project.Tracks.Count ? project.Tracks[index] : null;
                if (track == null) throw new ArgumentException("Target an event (event_id or indices) or a track (track_index alone, absolute index).");
                duration = Seconds(project.Length); receipt = new Dictionary<string, object> { { "track_index", index } };
                kind = track.IsVideo() ? "video" : "audio";
                return track.Effects;
            }
        }

        private static void RefuseParametersOn(PlugInNode plugIn, int count)
        {
            if (count > 0 && !plugIn.IsOFX)
                throw new ArgumentException("'" + plugIn.Name + "' is not an OFX plug-in: its parameters cannot be read or set. Pass a preset (list_effects names them). Nothing was changed.");
        }

        // What can be checked of an effect or a transition before it exists: the plug-in, its preset, its weight, the shape of its parameters.
        private PlugInNode PlannedEffect(string kind, string name, string preset, object[] parameters, double duration, bool allowHeavy, out List<ParsedParameter> parsed)
        {
            PlugInNode plugIn = FindPlugIn(kind, name);
            string heavy = OutputRules.HeavyEffect(plugIn.Name, project.Video.Height);
            if (heavy != null && !allowHeavy) throw new ArgumentException(heavy);
            if (preset != null && !PresetNames(plugIn.Presets).Contains(preset))
                throw new ArgumentException((kind == "transition" ? "Transition '" : "Plug-in '") + plugIn.Name + "' has no preset '" + preset + "'. Call list_effects with "
                    + (kind == "transition" ? "kind transition." : "its name."));
            RefuseParametersOn(plugIn, parameters.Length);
            parsed = ParseParameters(parameters, duration);
            return plugIn;
        }

        // Adds one video effect at the end of the target's chain.
        private object AddEffect(Dictionary<string, object> p, DateTime expires)
        {
            Protocol.Keys(p, "event_id", "track_index", "event_index", "plugin", "preset", "parameters", "allow_heavy");
            double duration; Dictionary<string, object> receipt; string kind;
            Effects effects = EffectTarget(p, out duration, out receipt, out kind);
            string preset = p.ContainsKey("preset") ? Protocol.String(p, "preset") : null;
            List<ParsedParameter> parsed;
            PlugInNode plugIn = PlannedEffect(kind, Protocol.String(p, "plugin"), preset, StepRules.OptionalArray(p, "parameters", 32), duration,
                Protocol.Boolean(p, "allow_heavy", false), out parsed);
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
                    ValidateParametersFor(fx, parsed, duration);
                    if (preset != null) Step("applying preset " + preset, delegate { fx.Preset = preset; });
                    ApplyParameters(fx, parsed);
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
            Refresh();
            receipt["added_index"] = before;
            receipt["effects"] = EffectsInfo(effects, false);
            try { receipt["parameters"] = ParametersInfo(fx); }
            catch (Exception error) { receipt["parameters_error"] = error.Message; }
            return receipt;
        }

        private object RemoveEffect(Dictionary<string, object> p, DateTime expires)
        {
            Protocol.Keys(p, "event_id", "track_index", "event_index", "index", "plugin");
            double duration; Dictionary<string, object> receipt; string kind;
            Effects effects = EffectTarget(p, out duration, out receipt, out kind);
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
            Refresh();
            receipt["effects"] = EffectsInfo(effects, false);
            return receipt;
        }

        // Changes an effect already in a chain: an exact preset, then OFX parameters. Like remove_effect, the caller names the
        // plug-in it read at that index, so a shifted chain is refused. Parameter names, types, choices, colours and keyframes are
        // validated before applying the preset or writing any value; a runtime VEGAS failure on a later write still reports revision_after.
        private object SetEffect(Dictionary<string, object> p, DateTime expires)
        {
            if (Protocol.Boolean(p, "generator", false)) return SetGenerator(p, expires);
            Dictionary<string, object> receipt; Effects effects; string preset; List<ParsedParameter> parsed;
            Effect fx = PlannedSetting(p, out receipt, out effects, out preset, out parsed);
            int index = fx.Index;
            Protocol.EnsureFresh(expires);
            using (UndoGuard undo = new UndoGuard(this, "CutBridge set effect"))
            {
                string chosen = preset;      // C# 5: a delegate cannot capture an out argument
                if (chosen != null) Step("applying preset " + chosen, delegate { fx.Preset = chosen; });
                ApplyParameters(fx, parsed);
                undo.Commit();
            }
            Refresh();
            receipt["index"] = index;
            receipt["effects"] = EffectsInfo(effects, false);
            try { receipt["parameters"] = ParametersInfo(fx); }
            catch (Exception error) { receipt["parameters_error"] = error.Message; }
            return receipt;
        }

        // set_effect up to its first write: only reads, shared with the forecast.
        private Effect PlannedSetting(Dictionary<string, object> p, out Dictionary<string, object> receipt, out Effects effects, out string preset, out List<ParsedParameter> parsed)
        {
            Protocol.Keys(p, "event_id", "track_index", "event_index", "index", "plugin", "preset", "parameters", "generator", "include_shared", "text", "font", "size");
            if (p.ContainsKey("include_shared") || p.ContainsKey("text") || p.ContainsKey("font") || p.ContainsKey("size"))
                throw new ArgumentException("include_shared, text, font and size apply to generator: true. Nothing was changed.");
            double duration; string kind;
            effects = EffectTarget(p, out duration, out receipt, out kind);
            int index = Protocol.Integer(p, "index", 0, 1000, -1);
            if (index < 0 || index >= effects.Count) throw new ArgumentException("Effect index out of range. Inspect get_project detail=true.");
            string name = Protocol.String(p, "plugin");
            Effect fx = effects[index];
            if (fx.PlugIn == null || fx.PlugIn.Name != name)
                throw new ArgumentException("Effect " + index + " is " + (fx.PlugIn == null ? "unknown" : fx.PlugIn.Name) + ", not " + name + ". Nothing was changed.");
            preset = p.ContainsKey("preset") ? Protocol.String(p, "preset") : null;
            if (preset != null && !PresetNames(fx.PlugIn.Presets).Contains(preset))
                throw new ArgumentException("Plug-in '" + name + "' has no preset '" + preset + "'. Call list_effects with its name.");
            object[] parameters = StepRules.OptionalArray(p, "parameters", 32);
            if (preset == null && parameters.Length == 0) throw new ArgumentException("Supply preset and/or parameters. Nothing was changed.");
            RefuseParametersOn(fx.PlugIn, parameters.Length);
            parsed = ParseParameters(parameters, duration);
            ValidateParametersFor(fx, parsed, duration);
            return fx;
        }

        // Changes an event's generated media in place (a title's text and style, a solid colour): its length, fades, effects,
        // pan/crop and the parameters not named stay. A media several events show is refused unless include_shared, since the
        // change shows on all of them. All parameters are validated before applying the preset, text or any parameter.
        private object SetGenerator(Dictionary<string, object> p, DateTime expires)
        {
            VideoEvent ev; string preset, rtf; List<string> shared; List<ParsedParameter> parsed;
            Effect generator = PlannedGenerator(p, out ev, out preset, out rtf, out shared, out parsed);
            string name = generator.PlugIn.Name;
            Protocol.EnsureFresh(expires);
            using (UndoGuard undo = new UndoGuard(this, "CutBridge set generator"))
            {
                // In add_generated's order: the preset, then the text, then the named parameters.
                string chosen = preset;
                if (chosen != null) Step("applying preset " + chosen, delegate { generator.Preset = chosen; });
                if (rtf != null) ApplyParameter(generator, TextParameter(rtf));
                ApplyParameters(generator, parsed);
                undo.Commit();
            }
            Refresh();
            Dictionary<string, object> receipt = EventReceipt(ev);
            receipt["generator"] = name; receipt["shared_by"] = shared; receipt["shared_events"] = shared.Count;
            try { receipt["parameters"] = ParametersInfo(generator); }
            catch (Exception error) { receipt["parameters_error"] = error.Message; }
            return receipt;
        }

        // set_effect generator:true up to its first write: only reads, shared with the forecast.
        private Effect PlannedGenerator(Dictionary<string, object> p, out VideoEvent ev, out string preset, out string rtf, out List<string> shared, out List<ParsedParameter> parsed)
        {
            Protocol.Keys(p, "event_id", "track_index", "event_index", "index", "plugin", "preset", "parameters", "generator", "include_shared", "text", "font", "size");
            if (p.ContainsKey("index")) throw new ArgumentException("Pass index (an effect in the chain) or generator: true, not both. Nothing was changed.");
            if (!p.ContainsKey("event_id") && !p.ContainsKey("event_index")) throw new ArgumentException("generator: true targets an event (event_id or indices), not a track.");
            ev = Event(p) as VideoEvent;
            if (ev == null) throw new ArgumentException("Selected event is not a video event.");
            if (ev.Locked) throw new ArgumentException("Selected event is locked.");
            Media media = ev.ActiveTake == null ? null : ev.ActiveTake.Media;
            if (media == null || media.Generator == null)
                throw new ArgumentException("Selected event's media is not generated (a title or a solid colour); pass index for an effect in its chain.");
            Effect generator = media.Generator;
            string name = Protocol.String(p, "plugin");
            if (generator.PlugIn == null || generator.PlugIn.Name != name)
                throw new ArgumentException("The event's generator is " + (generator.PlugIn == null ? "unknown" : generator.PlugIn.Name) + ", not " + name + ". Nothing was changed.");
            shared = EventsUsing(media);
            if (shared.Count > 1 && !Protocol.Boolean(p, "include_shared", false))
                throw new ArgumentException("This generated media is shown by " + shared.Count + " events (" + String.Join(", ", shared.ToArray())
                    + "); a change shows on all of them. Pass include_shared: true to accept that. Nothing was changed.");
            preset = p.ContainsKey("preset") ? Protocol.String(p, "preset") : null;
            if (preset != null && !PresetNames(generator.PlugIn.Presets).Contains(preset))
                throw new ArgumentException("Generator '" + name + "' has no preset '" + preset + "'. Nothing was changed.");
            object[] parameters = p.ContainsKey("parameters") ? Protocol.Array(p, "parameters", 32) : new object[0];
            foreach (object raw in parameters)
            {
                Dictionary<string, object> spec = Protocol.Object(raw, "parameter");
                // Plain text was stored but rendered nothing (probe 2026-10-21): Text takes RTF only.
                if (spec.ContainsKey("name") && Protocol.String(spec, "name") == "Text" && spec.ContainsKey("text") && !Protocol.String(spec, "text").StartsWith("{\\rtf", StringComparison.Ordinal))
                    throw new ArgumentException("The Text parameter is RTF; pass text (with font and size) instead. Nothing was changed.");
            }
            rtf = null;
            if (p.ContainsKey("text"))
            {
                // Only a title has a Text parameter; say so first rather than asking for a font a solid colour cannot take.
                OFXStringParameter current = generator.IsOFX ? generator.OFXEffect.FindParameterByName("Text") as OFXStringParameter : null;
                if (current == null)
                    throw new ArgumentException("text, font and size apply to a title (Titles & Text); '" + name + "' has no Text parameter. Nothing was changed.");
                string font = p.ContainsKey("font") ? Protocol.String(p, "font") : null;
                double size = p.ContainsKey("size") ? Protocol.Number(p, "size", 4, 500) : 0;
                if (font == null || size == 0)
                {
                    string currentFont; double currentSize;
                    if (!OutputRules.TitleStyle(current.Value, out currentFont, out currentSize))
                        throw new ArgumentException("The title's font and size could not be read (its text was not written by CutBridge); pass font and size. Nothing was changed.");
                    if (font == null) font = currentFont;
                    if (size == 0) size = currentSize;
                }
                rtf = OutputRules.TitleRtf(Protocol.String(p, "text"), font, size);
            }
            else if (p.ContainsKey("font") || p.ContainsKey("size")) throw new ArgumentException("font and size need text. Nothing was changed.");
            if (preset == null && parameters.Length == 0 && rtf == null) throw new ArgumentException("Supply preset, parameters and/or text. Nothing was changed.");
            RefuseParametersOn(generator.PlugIn, parameters.Length + (rtf == null ? 0 : 1));
            double duration = Seconds(ev.Length);
            parsed = ParseParameters(parameters, duration);
            ValidateParametersFor(generator, parsed, duration);
            return generator;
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
            string preset = p.ContainsKey("preset") ? Protocol.String(p, "preset") : null;
            List<ParsedParameter> none;
            PlugInNode plugIn = PlannedEffect("transition", Protocol.String(p, "plugin"), preset, new object[0], length, true, out none);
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
            Refresh();
            Dictionary<string, object> receipt = EventReceipt(ev);
            receipt["transition_in"] = TransitionInfo(ev.FadeIn);
            receipt["transition_out"] = TransitionInfo(ev.FadeOut);
            List<double[]> neighbours = new List<double[]>();
            foreach (TrackEvent other in ev.Track.Events)
                if (other.EventID != ev.EventID) neighbours.Add(new double[] { Seconds(other.Start), Seconds(other.End) });
            string overlap = OutputRules.TransitionOverlapWarning(side, Seconds(ev.Start), Seconds(ev.End), length, neighbours);
            receipt["warnings"] = overlap == null ? new List<string>() : new List<string> { overlap };
            return receipt;
        }

        private sealed class SpeedSnapshot
        {
            internal double Source, PreviousRate;
            internal Timecode Length, Start, Offset;
        }

        // The event keeps its timeline start and duration; rate < 1 consumes less source (slow motion).
        private object SetEventSpeed(Dictionary<string, object> p, DateTime expires)
        {
            Protocol.Keys(p, "event_id", "track_index", "event_index", "rate", "include_group");
            TrackEvent ev = Event(p);
            double rate = Protocol.Number(p, "rate", 0.1, 4);
            // include_group: every event grouped with this one (the sound of a clip, usually) gets the same rate in the same
            // undo entry. If VEGAS fails half way, the events already changed are set back before the error is returned, so
            // picture and sound are not left at different rates (undo_last cannot revert a failed job).
            List<TrackEvent> targets = new List<TrackEvent> { ev };
            if (Protocol.Boolean(p, "include_group", false) && ev.IsGrouped && ev.Group != null)
                foreach (TrackEvent other in ev.Group) if (other.EventID != ev.EventID) targets.Add(other);
            List<SpeedSnapshot> before = new List<SpeedSnapshot>();
            foreach (TrackEvent target in targets)
            {
                if (target.Locked) throw new ArgumentException("Event " + Id(target) + " is locked. Nothing was changed.");
                if (target.ActiveTake == null) throw new ArgumentException("Event " + Id(target) + " has no active source take. Nothing was changed.");
                double source = SourceOffset(target);
                ValidateSource(target.ActiveTake.Media, target.ActiveTake.MediaStream, source, Seconds(target.Length), rate);
                before.Add(new SpeedSnapshot
                {
                    Source = source, PreviousRate = target.PlaybackRate,
                    Length = target.Length, Start = target.Start, Offset = target.ActiveTake.Offset
                });
            }
            Protocol.EnsureFresh(expires);
            using (UndoGuard undo = new UndoGuard(this, "CutBridge event speed"))
            {
                int reached = -1;
                try
                {
                    for (int i = 0; i < targets.Count; i++)
                    {
                        reached = i;
                        ApplyRate(targets[i], rate, before[i].Source, before[i].Length, before[i].Start);
                    }
                }
                catch (Exception error)
                {
                    // Best effort: each event touched goes back to its previous rate, source offset, length and start. When
                    // that succeeds the timeline is unchanged and the guard drops the empty undo entry; rollback errors are surfaced.
                    List<string> rollbackErrors = new List<string>();
                    for (int i = 0; i <= reached; i++)
                    {
                        try { ApplyRate(targets[i], before[i].PreviousRate, before[i].Source, before[i].Length, before[i].Start, before[i].Offset); }
                        catch (Exception rollbackError) { rollbackErrors.Add("event " + Id(targets[i]) + ": " + rollbackError.Message); }
                    }
                    if (rollbackErrors.Count > 0)
                        throw new InvalidOperationException(OutputRules.RollbackFailureMessage(error.Message, rollbackErrors), error);
                    throw;
                }
                undo.Commit();
            }
            Refresh();
            Dictionary<string, object> receipt = EventReceipt(ev);
            receipt["rate"] = ev.PlaybackRate; receipt["previous_rate"] = before[0].PreviousRate;
            receipt["start"] = Seconds(ev.Start); receipt["duration"] = Seconds(ev.Length);
            receipt["source_offset"] = SourceOffset(ev);
            receipt["source_seconds_used"] = Seconds(ev.Length) * ev.PlaybackRate;
            List<object> changed = new List<object>();
            foreach (TrackEvent target in targets)
            {
                Dictionary<string, object> item = new Dictionary<string, object>
                {
                    { "event_id", Id(target) }, { "track_index", target.Track.Index }, { "type", target.MediaType.ToString().ToLowerInvariant() },
                    { "rate", target.PlaybackRate }, { "source_offset", SourceOffset(target) }
                };
                AudioEvent audio = target as AudioEvent;
                // Read back, not assumed: VEGAS keeps the pitch of a slowed audio event (live check: 660 Hz stayed 660 Hz at 0.5).
                if (audio != null) { item["stretch_method"] = audio.Method.ToString(); item["pitch_lock"] = audio.PitchLock; }
                changed.Add(item);
            }
            receipt["events"] = changed;
            return receipt;
        }

        // One event at a new rate, keeping its first source frame (the stored offset scales with the rate), exact length and exact start.
        private static void ApplyRate(TrackEvent target, double rate, double source, Timecode length, Timecode start, Timecode exactOffset = null)
        {
            Step("setting the playback rate of " + Id(target), delegate { target.PlaybackRate = rate; });
            Timecode offset = exactOffset ?? TakeOffset(source, rate);
            Step("restoring the source position of " + Id(target), delegate { target.ActiveTake.Offset = offset; });
            if (OutputRules.ShouldRestoreTime(target.Length.Nanos, length.Nanos)) Step("restoring the length of " + Id(target), delegate { target.Length = length; });
            if (OutputRules.ShouldRestoreTime(target.Start.Nanos, start.Nanos)) Step("restoring the start of " + Id(target), delegate { target.Start = start; });
        }

        // VEGAS creates a track's TrackMotion only while an undo block is open (probe 5c, 2026-10-22: outside a script,
        // TrackMotionInitialize threw E_UNEXPECTED; inside a cancelled UndoBlock it read the keyframes). Scripts always run in
        // one, the panel's jobs do not. Reads outside a guard open a cancelled block, which leaves no undo entry.
        private static int openBlocks;     // UndoGuard nesting; every job runs on the UI thread

        private T InUndoBlock<T>(Func<T> body)
        {
            if (openBlocks > 0) return body();
            using (UndoBlock block = new UndoBlock(project, "CutBridge read")) { block.Cancel = true; return body(); }
        }

        // Wraps UndoBlock. When the guarded work fails (Commit never reached) and the timeline fingerprint is unchanged, the
        // block is cancelled so VEGAS keeps no empty undo entry that a later Project.Undo() would consume instead of the
        // previous job (REL-11). A failure with partial effects keeps its entry in VEGAS's own undo history (Edit > Undo);
        // undo_last refuses a failed job, and the failure reply's revision_after says the timeline changed.
        private sealed class UndoGuard : IDisposable
        {
            private readonly Actions owner; private readonly UndoBlock block; private readonly string before; private bool committed;
            private readonly bool nested;
            internal UndoGuard(Actions owner, string name)
            {
                // A step of a batch joins the batch's open block: no second UndoBlock, no revision read, no cancel decision.
                this.owner = owner; nested = openBlocks > 0;
                if (nested) { openBlocks++; return; }
                // Bridge read RevisionBefore just before this job and no action changes the project before its guard,
                // so it is reused: Revision() walks every event.
                this.owner = owner; before = owner.session.RevisionBefore ?? owner.Revision(); block = new UndoBlock(owner.project, name); openBlocks++;
            }
            internal void Commit() { committed = true; }
            public void Dispose()
            {
                if (nested) { openBlocks--; return; }
                string after = null;
                if (!committed) try { after = owner.Revision(); } catch (Exception) { }
                if (OutputRules.ShouldCancelUndoBlock(committed, before, after)) try { block.Cancel = true; } catch (Exception) { }
                openBlocks--; block.Dispose();
            }
        }

        // vegas_batch: the steps run in order inside ONE VEGAS undo block, the batch's own. A failing step: the timeline is read while
        // the block is still open. Unchanged: the block is cancelled (nothing to undo). Changed: the block is closed with its entry on
        // top and Project.Undo() is the LAST VEGAS call of the job, as UndoLast does; nothing is read after it (a read after
        // Project.Undo() hung VEGAS), so the reply takes no revision_after and Bridge skips its own read (SkipRevisionRead).
        private object Batch(Dictionary<string, object> p, DateTime expires)
        {
            Protocol.Keys(p, "steps", "file_guards");     // media, which only the protection check reads, was taken by Protect
            List<string> actions; List<Dictionary<string, object>> parameters;
            ReadSteps(p, out actions, out parameters);
            Protocol.EnsureFresh(expires);
            string before = session.RevisionBefore;
            List<List<long>> made = new List<List<long>>();
            List<object> receipts = new List<object>();
            int current = 0;
            known = EventIndex();
            Protocol.CheckPreviewFiles(p);
            UndoBlock block = new UndoBlock(project, "CutBridge batch");
            openBlocks++;
            try
            {
                for (current = 0; current < actions.Count; current++)
                {
                    ResolveReferences(current, parameters[current], made);
                    List<long> events = new List<long>();
                    made.Add(events); produced = events;
                    object result;
                    try { result = RunStep(actions[current], parameters[current], expires); }
                    finally { produced = null; }
                    receipts.Add(StepReceipt(current, actions[current], result, events));
                }
                ProtectionViolation touched = Recheck();
                if (touched != null) { current = actions.Count - 1; throw new ProtectedRangeException(touched); }
            }
            catch (Exception error)
            {
                string timeline = null, undoError = null, rollback = "unknown", failedAction = actions[current];
                try { timeline = Revision(); } catch (Exception) { }
                string decision = BatchRules.Rollback(before, timeline, receipts.Count);
                bool closed = false, cancelled = false;
                openBlocks--;   // first: nothing below may leave later jobs believing a block is open
                if (decision == "cancel")
                {
                    rollback = "not_needed";
                    try { block.Cancel = true; cancelled = true; } catch (Exception) { }
                }
                try { block.Dispose(); closed = true; } catch (Exception closing) { undoError = closing.Message; }
                if (decision == "undo")
                {
                    // Only a block that closed put the batch's entry on top of the undo history: else Undo would take another one.
                    // Redrawn first: undoing a title VEGAS had never drawn hung it (2026-12-23), its own preview thread waiting for this one.
                    rollback = "failed";
                    try { vegas.UpdateUI(); } catch (Exception) { }
                    if (closed) try { project.Undo(); rollback = "requested"; } catch (Exception undoFailure) { undoError = undoFailure.Message; }
                    try { vegas.UpdateUI(); } catch (Exception) { }
                }
                // A cancelled block leaves the previous job's entry on top, as after a failed single edit. In every other case
                // undo_last is refused until the next mutation.
                if (!cancelled) { session.LastJobId = null; session.LastAction = null; }
                Dictionary<string, object> details = new Dictionary<string, object>
                {
                    { "failed_step", current }, { "failed_action", failedAction }, { "applied_steps", receipts.Count },
                    { "rollback", rollback }, { "expected_revision", before }, { "revision_before", before }
                };
                if (rollback == "not_needed") details["revision_after"] = timeline;
                if (undoError != null) details["undo_error"] = undoError;
                ProtectedRangeException reached = error as ProtectedRangeException;
                if (reached != null) details["protection"] = reached.Violation.ToDictionary();
                if (guard != null) guard.Binding.Restore(guard.Bound);
                ActionFailureException failure = new ActionFailureException(
                    BatchRules.FailureMessage(current, failedAction, error.Message, rollback, undoError, receipts.Count), details, error);
                failure.SkipRevisionRead = rollback != "not_needed";   // unknown: an equal revision would read as proof that nothing changed
                throw failure;
            }
            // Success never cancels, even with an unchanged fingerprint: it does not cover every property, and undo_last of this job
            // would then take the entry of an earlier edit.
            openBlocks--; block.Dispose();
            vegas.UpdateUI();
            return new Dictionary<string, object> { { "steps", receipts }, { "step_count", receipts.Count } };
        }

        // Every event by ID, or null when an ID is not unique (each step then looks for its event itself, and refuses that ID).
        private Dictionary<long, TrackEvent> EventIndex()
        {
            Dictionary<long, TrackEvent> index = new Dictionary<long, TrackEvent>();
            foreach (Track track in project.Tracks)
                foreach (TrackEvent ev in track.Events)
                {
                    if (index.ContainsKey(ev.EventID)) return null;
                    index[ev.EventID] = ev;
                }
            return index;
        }

        private static void ReadSteps(Dictionary<string, object> p, out List<string> actions, out List<Dictionary<string, object>> parameters)
        {
            object[] raw = Protocol.Array(p, "steps", 64);
            actions = new List<string>(); parameters = new List<Dictionary<string, object>>();
            for (int i = 0; i < raw.Length; i++)
            {
                Dictionary<string, object> step = Protocol.Object(raw[i], "steps[" + i + "]");
                Protocol.Keys(step, "action", "params");
                string action = Protocol.String(step, "action");
                if (!BatchRules.Allowed(action)) throw new ArgumentException("steps[" + i + "]: " + action + " cannot run in a batch. Nothing was changed.");
                Dictionary<string, object> fields = Protocol.Object(Protocol.Required(step, "params"), "steps[" + i + "].params");
                if (fields.ContainsKey("event_index") || fields.ContainsKey("project_token") || fields.ContainsKey("expected_revision"))
                    throw new ArgumentException("steps[" + i + "]: event_index, project_token and expected_revision are not step fields; target events by event_id. Nothing was changed.");
                actions.Add(action); parameters.Add(fields);
            }
        }

        // "$step.n" in event_id (and in replace_media items): event n of an earlier step's result, resolved when this step runs.
        private static void ResolveReferences(int step, Dictionary<string, object> parameters, List<List<long>> made)
        {
            ResolveReference(parameters, step, made);
            System.Collections.IEnumerable items = parameters.ContainsKey("items") ? parameters["items"] as System.Collections.IEnumerable : null;
            if (items != null)
                foreach (object item in items)
                {
                    Dictionary<string, object> holder = item as Dictionary<string, object>;
                    if (holder != null) ResolveReference(holder, step, made);
                }
        }

        private static void ResolveReference(Dictionary<string, object> holder, int step, List<List<long>> made)
        {
            string text = holder.ContainsKey("event_id") ? holder["event_id"] as string : null;
            if (text == null || !text.StartsWith("$", StringComparison.Ordinal)) return;
            long id;
            string refusal = BatchRules.Resolve(text, step, made, out id);
            if (refusal != null) throw new ArgumentException("steps[" + step + "]: " + refusal);
            holder["event_id"] = id.ToString(System.Globalization.CultureInfo.InvariantCulture);
        }

        private object RunStep(string action, Dictionary<string, object> p, DateTime expires)
        {
            switch (action)
            {
                case "add_clips": return AddClips(p, expires);
                case "edit_event": return EditEvent(p, expires);
                case "split_event": return SplitEvent(p, expires);
                case "delete_event": return DeleteEvent(p, expires);
                case "ripple": return Ripple(p, expires);
                case "set_audio": return SetAudio(p, expires);
                case "set_event_speed": return SetEventSpeed(p, expires);
                case "set_event_motion": return SetEventMotion(p, expires);
                case "set_event_velocity": return SetEventVelocity(p, expires);
                case "set_track_motion": return SetTrackMotion(p, expires);
                case "add_effect": return AddEffect(p, expires);
                case "set_effect": return SetEffect(p, expires);
                case "remove_effect": return RemoveEffect(p, expires);
                case "set_transition": return SetTransition(p, expires);
                case "set_markers": return SetMarkers(p, expires);
                case "set_captions": return SetCaptions(p, expires);
                case "add_generated": return AddGenerated(p, expires);
                case "add_subtitles": return AddSubtitles(p, expires);
                case "add_adjustment_track": return AddAdjustmentTrack(p, expires);
                case "replace_media": return ReplaceMedia(p, expires);
                default: throw new ArgumentException("Unsupported batch step: " + action);
            }
        }

        // The step's scalar receipt fields and the IDs of the events it made (the references later steps use).
        private static Dictionary<string, object> StepReceipt(int index, string action, object result, List<long> events)
        {
            Dictionary<string, object> receipt = new Dictionary<string, object> { { "index", index }, { "action", action } };
            List<object> ids = new List<object>();
            foreach (long id in events) ids.Add(id.ToString(System.Globalization.CultureInfo.InvariantCulture));
            receipt["event_ids"] = ids;
            Dictionary<string, object> full = result as Dictionary<string, object>;
            if (full == null) return receipt;
            foreach (KeyValuePair<string, object> item in full)
                if (item.Key == "warnings" || item.Value == null || item.Value is string || item.Value is bool || item.Value is int || item.Value is long || item.Value is double)
                    receipt[item.Key] = item.Value;
            return receipt;
        }

        // vegas_ripple: events that start at or after start move by delta on the chosen tracks (all tracks when track_indices is
        // omitted; then markers, regions and caption markers move too). close_gap closes the empty span around start, exactly.
        // The plan is pure (OutputRules.RipplePlanner); a refused plan changes nothing. One undo entry (or the batch's).
        private object Ripple(Dictionary<string, object> p, DateTime expires)
        {
            RippleStep step = RippleStep.Parse(p);
            bool closeGap = step.CloseGap, allTracks = step.Tracks == null;
            long start = step.Start, delta = step.Delta;
            HashSet<int> chosen = step.Tracks;
            List<RippleEvent> events = new List<RippleEvent>();
            List<RippleTrack> tracks = new List<RippleTrack>();
            Dictionary<long, TrackEvent> byId = new Dictionary<long, TrackEvent>();
            foreach (Track track in project.Tracks)
            {
                bool inScope = allTracks || chosen.Contains(track.Index);
                foreach (TrackEvent ev in track.Events)
                {
                    long group = 0;
                    if (ev.IsGrouped && ev.Group != null)
                        foreach (TrackEvent other in ev.Group) if (group == 0 || other.EventID < group) group = other.EventID;
                    long begin = ev.Start.Nanos;
                    events.Add(new RippleEvent { Id = ev.EventID, Start = begin, End = begin + ev.Length.Nanos, Group = group, Track = track.Index,
                        Locked = ev.Locked, InScope = inScope, Name = ev.Name });
                    byId[ev.EventID] = ev;
                }
                if (inScope) tracks.Add(ReadRippleTrack(track));
            }
            List<long> markers = new List<long>(), commands = new List<long>();
            List<long[]> regions = new List<long[]>();
            if (allTracks)
            {
                foreach (Marker marker in project.Markers) markers.Add(marker.Position.Nanos);
                foreach (Region region in project.Regions) regions.Add(new long[] { region.Position.Nanos, region.Length.Nanos });
                foreach (CommandMarker command in project.CommandMarkers) commands.Add(command.Position.Nanos);
            }
            double frame = RipplePlanner.PerSecond / Convert.ToDouble(project.Video.FrameRate);
            RipplePlan plan = RipplePlanner.Plan(start, delta, closeGap, allTracks, frame, events, tracks, markers, regions, commands);
            if (plan.Refusal != null) throw new ArgumentException(plan.Refusal + " Nothing was changed.");
            List<string> warnings = new List<string>();
            if (plan.Warning != null) warnings.Add(plan.Warning);
            Protocol.EnsureFresh(expires);
            // Moving forward, the last event goes first; moving back, the first: no event ever lands on one not yet moved.
            if (plan.Shift > 0) plan.Moves.Sort(delegate(RippleMove a, RippleMove b) { return b.From.CompareTo(a.From); });
            else plan.Moves.Sort(delegate(RippleMove a, RippleMove b) { return a.From.CompareTo(b.From); });
            int markerCount = 0, regionCount = 0, envelopeCount = 0;
            using (UndoGuard undo = new UndoGuard(this, "CutBridge ripple"))
            {
                foreach (RippleMove move in plan.Moves)
                {
                    TrackEvent ev = byId[move.Id];
                    // Grouped events may already have moved with their partner: set only what differs from the plan.
                    if (ev.Start.Nanos != move.To) Step("moving event " + move.Id, delegate { ev.Start = Timecode.FromNanos(move.To); });
                }
                if (allTracks)
                {
                    // Copies: VEGAS may reorder its lists while positions change.
                    foreach (Marker marker in new List<Marker>(project.Markers))
                    {
                        long time = marker.Position.Nanos, moved = RipplePlanner.Shifted(time, plan.Point, plan.Shift);
                        if (moved != time) { Step("moving a marker", delegate { marker.Position = Timecode.FromNanos(moved); }); markerCount++; }
                    }
                    foreach (CommandMarker command in new List<CommandMarker>(project.CommandMarkers))
                    {
                        long time = command.Position.Nanos, moved = RipplePlanner.Shifted(time, plan.Point, plan.Shift);
                        if (moved != time) { Step("moving a caption marker", delegate { command.Position = Timecode.FromNanos(moved); }); markerCount++; }
                    }
                    foreach (Region region in new List<Region>(project.Regions))
                    {
                        long begin = region.Position.Nanos, end = begin + region.Length.Nanos;
                        long newBegin = RipplePlanner.Shifted(begin, plan.Point, plan.Shift), newEnd = RipplePlanner.ShiftedEnd(end, plan.Point, plan.Shift);
                        if (newBegin != begin || newEnd != end)
                        {
                            Step("moving a region", delegate { region.Position = Timecode.FromNanos(newBegin); region.Length = Timecode.FromNanos(newEnd - newBegin); });
                            regionCount++;
                        }
                    }
                }
                foreach (Track track in project.Tracks)
                {
                    if (!(allTracks || chosen.Contains(track.Index))) continue;
                    foreach (Envelope envelope in new List<Envelope>(track.Envelopes))
                    {
                        List<long> times = new List<long>(); List<double> values = new List<double>(); List<CurveType> curves = new List<CurveType>();
                        foreach (EnvelopePoint point in envelope.Points) { times.Add(point.X.Nanos); values.Add(point.Y); curves.Add(point.Curve); }
                        bool any = false;
                        foreach (long time in times) if (RipplePlanner.Shifted(time, plan.Point, plan.Shift) != time) any = true;
                        if (!any) continue;
                        // Same rewrite as SetAudio: the 0 s point survives Clear and is overwritten, the others are added again.
                        Step("clearing envelope points", delegate { envelope.Points.Clear(); });
                        for (int i = 0; i < times.Count; i++)
                        {
                            Timecode at = Timecode.FromNanos(RipplePlanner.Shifted(times[i], plan.Point, plan.Shift));
                            EnvelopePoint existing = envelope.Points.GetPointAtX(at);
                            int index = i;
                            if (existing != null) Step("restoring envelope point " + i, delegate { existing.Y = values[index]; existing.Curve = curves[index]; });
                            else Step("writing envelope point " + i, delegate { envelope.Points.Add(new EnvelopePoint(at, values[index], curves[index])); });
                        }
                        envelopeCount += times.Count;
                    }
                }
                undo.Commit();
            }
            Refresh();
            Dictionary<string, object> receipt = new Dictionary<string, object>
            {
                { "moved", plan.Moves.Count }, { "point_seconds", plan.Point / RipplePlanner.PerSecond }, { "shift_seconds", plan.Shift / RipplePlanner.PerSecond },
                { "markers_moved", markerCount }, { "regions_moved", regionCount }, { "envelope_points_moved", envelopeCount }, { "all_tracks", allTracks }
            };
            if (closeGap)
                receipt["closed_gap"] = new Dictionary<string, object> { { "start", plan.GapStart / RipplePlanner.PerSecond }, { "end", plan.GapEnd / RipplePlanner.PerSecond } };
            if (warnings.Count > 0) receipt["warnings"] = warnings;
            return receipt;
        }

        // preview_batch: what the batch would do, from a copy of the timeline (Preview.cs). It reads, and nothing else: no undo entry, no
        // media opened (MediaPool.Find only looks), no UpdateUI, no selection or cursor. The copy is read inside one cancelled undo block,
        // because VEGAS gives track motion only there; the revision is read again at the end, so every forecast proves that nothing moved.
        private object PreviewBatch(Dictionary<string, object> p, string exception)
        {
            Protocol.Keys(p, "steps", "media", "preview_id", "file_guards");
            string sha = exception == null ? null : StepsSha(p);
            Protocol.CheckPreviewFiles(p);
            List<string> actions; List<Dictionary<string, object>> parameters;
            ReadSteps(p, out actions, out parameters);
            Stopwatch clock = Stopwatch.StartNew();
            PreviewProject copy = InUndoBlock<PreviewProject>(ReadPreview);
            long read = clock.ElapsedMilliseconds;
            LiveFacts facts = new LiveFacts(this, p.ContainsKey("media") ? p["media"] as object[] : null);
            ProtectionBinding binding = Checked();
            Dictionary<string, object> result, policy = new Dictionary<string, object> { { "state", binding.State }, { "eligible", binding.State == ProtectionBinding.None } };
            if (binding.State != ProtectionBinding.Enforced)
            {
                result = new Projection(copy, facts).Run(actions, parameters);
                if (binding.State != ProtectionBinding.None) policy["detail"] = binding.Detail;
            }
            else
            {
                ProtectionReport report = ProtectionPolicy.Evaluate(copy, facts, actions, parameters, binding.Rules, binding.Bound());
                result = report.Forecast; policy = report.ToDictionary(binding.State);
                if (exception != null)
                {
                    ProtectionException item = binding.Find(exception);
                    string refusal = report.Count == 0 ? null : item == null ? "exception " + exception + " is not known here" : item.Refusal(report, sha);
                    policy["exception"] = new Dictionary<string, object> { { "id", exception }, { "covers", report.Count > 0 && refusal == null }, { "detail", report.Count == 0 ? "no protected range is reached: not needed" : refusal } };
                }
            }
            result["policy"] = policy;
            long forecast = clock.ElapsedMilliseconds - read;
            string revision = Revision();
            result["project_token"] = session.ProjectToken; result["revision"] = checkedRevision;
            result["timeline_unchanged"] = revision == checkedRevision;
            if (revision != checkedRevision)
                throw new InvalidOperationException("The timeline changed while its forecast was made (revision " + checkedRevision + " became " + revision + "). The forecast is void; read get_project again.");
            if ((string)result["verdict"] != "blocked" && p.ContainsKey("preview_id")) result["preview_id"] = Protocol.String(p, "preview_id");
            result["timing_ms"] = new Dictionary<string, object> { { "read", read }, { "forecast", forecast } };
            return result;
        }

        // The number of each event's group, by event ID. Each group once: asking every event for its group walks a large group as often as it has members.
        private Dictionary<long, long> GroupNumbers()
        {
            Dictionary<long, long> groups = new Dictionary<long, long>(); long number = 0;
            foreach (TrackEventGroup group in project.TrackEventGroups) { number++; foreach (TrackEvent ev in group) groups[ev.EventID] = number; }
            return groups;
        }

        private PreviewProject ReadPreview()
        {
            PreviewProject copy = new PreviewProject
            {
                Fps = Convert.ToDouble(project.Video.FrameRate), Width = project.Video.Width, Height = project.Video.Height, Length = project.Length.Nanos,
                AutoCrossfade = vegas.GetPreference(TPreferenceBOOLType.TPT_fAutoCrossfade),
                QuickFade = vegas.GetPreference(TPreferenceBOOLType.TPT_fQuickfadeAudio) ? vegas.GetPreference(TPreferenceLongLongType.TPT_ntQuickfadeAudioSize) : 0,
                NewPointCurve = vegas.GetPreference(TPreferenceIntType.TPT_eDefaultAudioEnvelopeFadeType)
            };
            Dictionary<long, long> groups = GroupNumbers();
            foreach (Track track in project.Tracks)
            {
                VideoTrack video = track as VideoTrack; AudioTrack audio = track as AudioTrack;
                PreviewTrack item = new PreviewTrack { Live = track.Index, Name = track.Name, Video = video != null, Adjustment = video != null && video.IsAdjustmentTrack, Mute = track.Mute };
                if (video != null) { item.Level = Convert.ToDouble(video.CompositeLevel); item.Blends = !OutputRules.CoversBackdrop(video.CompositeMode.ToString()); }
                if (audio != null) item.Volume = audio.Volume;
                foreach (Envelope envelope in track.Envelopes)
                {
                    PreviewEnvelope points = new PreviewEnvelope { Volume = audio != null && envelope.Type == EnvelopeType.Volume };
                    if (points.Volume) { points.Neutral = envelope.Neutral; points.Min = envelope.Min; points.Max = envelope.Max; }
                    foreach (EnvelopePoint point in envelope.Points) points.Points.Add(new PreviewPoint { X = point.X.Nanos, Y = point.Y, Curve = (int)point.Curve });
                    item.Envelopes.Add(points);
                }
                if (video != null)
                    try
                    {
                        TrackMotion motion = video.TrackMotion;
                        foreach (TrackMotionKeyframe key in motion.MotionKeyframes) item.MotionKeys.Add(key.Position.Nanos);
                        item.HasMotion = item.MotionKeys.Count > 1 || motion.HasMotionData;
                    }
                    catch (Exception) { item.MotionReadable = false; }
                foreach (TrackEvent ev in track.Events)
                {
                    Take take = ev.ActiveTake; long group;
                    item.Events.Add(new PreviewEvent
                    {
                        Id = ev.EventID, Name = ev.Name, Video = video != null, Start = ev.Start.Nanos, Length = ev.Length.Nanos, Rate = ev.PlaybackRate, Mute = ev.Mute, Locked = ev.Locked,
                        HasTake = take != null, Offset = take == null ? 0 : take.Offset.Nanos, FadeIn = ev.FadeIn.Length.Nanos, FadeOut = ev.FadeOut.Length.Nanos,
                        TransitionIn = video != null && ev.FadeIn.Transition != null, TransitionOut = video != null && ev.FadeOut.Transition != null,
                        Group = groups.TryGetValue(ev.EventID, out group) ? group : 0
                    });
                }
                copy.Tracks.Add(item);
            }
            foreach (Marker marker in project.Markers) copy.Markers.Add(marker.Position.Nanos);
            foreach (CommandMarker marker in project.CommandMarkers) copy.Captions.Add(marker.Position.Nanos);
            foreach (Region region in project.Regions) copy.Regions.Add(new long[] { region.Position.Nanos, region.Length.Nanos });
            return copy;
        }

        // What the forecast reads from VEGAS as it goes: only for the events, files and plug-ins the steps name.
        private sealed class LiveFacts : PreviewFacts
        {
            private readonly Actions owner;
            private readonly Dictionary<string, Dictionary<string, object>> probed = new Dictionary<string, Dictionary<string, object>>(StringComparer.OrdinalIgnoreCase);
            private Dictionary<long, TrackEvent> events;

            internal LiveFacts(Actions actions, object[] media)
            {
                owner = actions;
                foreach (object raw in media ?? new object[0])
                {
                    Dictionary<string, object> item = Protocol.Object(raw, "media"); Protocol.Keys(item, "path", "video", "audio");
                    probed[Path.GetFullPath(Protocol.String(item, "path"))] = item;
                }
            }

            private TrackEvent Find(long id)
            {
                if (events == null) events = owner.EventIndex() ?? new Dictionary<long, TrackEvent>();
                TrackEvent ev;
                if (!events.TryGetValue(id, out ev)) throw new InvalidOperationException("Event " + id + " left the timeline while its forecast was made.");
                return ev;
            }

            private static string Refusal(Action check)
            {
                try { check(); return null; }
                catch (ArgumentException error) { return error.Message; }
            }

            private static PreviewSource Stream(MediaStream stream, bool image, string path)
            {
                if (stream == null) return null;
                VideoStream video = stream as VideoStream;
                return new PreviewSource { Image = image, Video = video != null, Seconds = Seconds(stream.Length), Path = path, Width = video == null ? 0 : video.Width, Height = video == null ? 0 : video.Height };
            }

            internal override PreviewSource Source(long eventId)
            {
                Take take = Find(eventId).ActiveTake;
                return take == null || take.Media == null ? null : Stream(take.MediaStream, IsImage(take.Media), take.Media.FilePath);
            }

            internal override PreviewMedia Media(string path)
            {
                string full = InputPath(path);
                Media media = owner.project.MediaPool.Find(full);       // looks; OpenMedia would add the file to the pool
                if (media != null)
                {
                    bool valid = media.IsValid(), offline = valid && media.IsOffline();
                    string refusal = OutputRules.MediaRefusal(full, true, valid, offline, offline ? CloseMediaOnFocusLoss(owner.vegas) : null);
                    if (refusal != null) throw new ArgumentException(refusal);
                    bool still = IsImage(media);
                    return new PreviewMedia { Pooled = true, Video = Stream(media.GetVideoStreamByIndex(0), still, full), Audio = Stream(media.GetAudioStreamByIndex(0), false, full) };
                }
                Dictionary<string, object> facts;
                if (!probed.TryGetValue(full, out facts)) return new PreviewMedia { Read = false };
                PreviewMedia read = new PreviewMedia { Video = Probed(facts, "video", full), Audio = Probed(facts, "audio", full) };
                if (read.Video != null) read.Video.Image = read.Audio == null && ImageExtensions.Contains(Path.GetExtension(full));
                return read;
            }

            private static PreviewSource Probed(Dictionary<string, object> facts, string kind, string path)
            {
                if (!facts.ContainsKey(kind)) return null;
                Dictionary<string, object> stream = Protocol.Object(facts[kind], kind); Protocol.Keys(stream, "seconds", "width", "height");
                return new PreviewSource { Video = kind == "video", Seconds = Protocol.Number(stream, "seconds", 0, Double.MaxValue), Path = path,
                    Width = Protocol.Integer(stream, "width", 0, 1000000, 0), Height = Protocol.Integer(stream, "height", 0, 1000000, 0) };
            }

            internal override string ClosingMedia(string action) { return OutputRules.CloseMediaRefusal(action, CloseMediaOnFocusLoss(owner.vegas)); }

            internal override string PlugIn(string kind, string name, string preset, object[] parameters, double duration, bool allowHeavy)
            {
                List<ParsedParameter> parsed;
                return Refusal(delegate { owner.PlannedEffect(kind, name, preset, parameters, duration, allowHeavy, out parsed); });
            }

            internal override string Generator(string name, string preset, object[] parameters, double duration)
            {
                List<ParsedParameter> parsed;
                return Refusal(delegate { owner.PlannedGenerated(name, preset, parameters, duration, out parsed); });
            }

            private static List<string> Names(Effects effects)
            {
                List<string> names = new List<string>();
                foreach (Effect fx in effects) names.Add(fx.PlugIn == null ? null : fx.PlugIn.Name);
                return names;
            }

            internal override List<string> EventChain(long eventId)
            {
                TrackEvent ev = Find(eventId); VideoEvent video = ev as VideoEvent;
                return Names(video != null ? video.Effects : ((AudioEvent)ev).Effects);
            }

            internal override List<string> TrackChain(int liveIndex) { return Names(owner.project.Tracks[liveIndex].Effects); }

            internal override string SetEffect(Dictionary<string, object> p, long eventId, int liveTrack, int liveIndex)
            {
                Dictionary<string, object> request = new Dictionary<string, object>(p);
                if (eventId == 0) request["track_index"] = liveTrack;       // an earlier step may have shifted the track or the chain
                request["index"] = liveIndex;
                Dictionary<string, object> receipt; Effects effects; string preset; List<ParsedParameter> parsed;
                return Refusal(delegate { owner.PlannedSetting(request, out receipt, out effects, out preset, out parsed); });
            }

            internal override string SetGenerator(Dictionary<string, object> p, long eventId)
            {
                VideoEvent ev; string preset, rtf; List<string> shared; List<ParsedParameter> parsed;
                return Refusal(delegate { owner.PlannedGenerator(new Dictionary<string, object>(p), out ev, out preset, out rtf, out shared, out parsed); });
            }

            internal override bool PanCropSet(long eventId)
            {
                VideoEvent ev = (VideoEvent)Find(eventId);
                VideoStream stream = ev.ActiveTake == null ? null : ev.ActiveTake.MediaStream as VideoStream;
                return stream != null && Actions.PanCropSet(ev, stream);
            }

            internal override bool RampSet(long eventId) { return Velocity((VideoEvent)Find(eventId)) != null; }
        }

        private RippleTrack ReadRippleTrack(Track track)
        {
            RippleTrack item = new RippleTrack { Index = track.Index };
            foreach (Envelope envelope in track.Envelopes)
            {
                var points = new Dictionary<long, Tuple<double, int>>();
                foreach (EnvelopePoint point in envelope.Points) points.Add(point.X.Nanos, Tuple.Create(point.Y, (int)point.Curve));
                item.Envelopes.Add(points);
            }
            VideoTrack video = track as VideoTrack;
            if (video != null)
                InUndoBlock(delegate
                {
                    foreach (TrackMotionKeyframe key in video.TrackMotion.MotionKeyframes) item.MotionKeys.Add(key.Position.Nanos);
                    return true;
                });
            return item;
        }

        // ---- Protected ranges (Protection.cs, docs/safety-model.md) ------------------------------------------------------------------

        // Found in VEGAS after an edit whose forecast had shown nothing.
        private sealed class ProtectedRangeException : InvalidOperationException
        {
            internal readonly ProtectionViolation Violation;
            internal ProtectedRangeException(ProtectionViolation violation) : base(violation.Message + " The forecast had not shown it.") { Violation = violation; }
        }

        // One edit of a project with protected ranges: the rules an exception lets it touch, and the content that was bound before it.
        private sealed class EditGuard
        {
            internal ProtectionBinding Binding; internal Dictionary<string, HashSet<string>> Bound;
            internal readonly HashSet<string> Allowed = new HashSet<string>(); internal HashSet<string> Foreseen; internal string Exception, Warning;
            internal Dictionary<string, object> Told()
            {
                Dictionary<string, object> told = new Dictionary<string, object> { { "state", Binding.State }, { "generation", Binding.Generation } };
                if (Allowed.Count > 0) told["exception_used"] = Exception;
                if (Warning != null) told["warning"] = Warning;
                return told;
            }
        }
        private EditGuard guard;

        // The open project's protection, compared with the timeline as it is now.
        private ProtectionBinding Checked()
        {
            if (session.ProtectionStale) session.LoadProtection(project.FilePath);
            ProtectionBinding binding = session.Protection;
            if (binding.State != ProtectionBinding.Enforced && binding.State != ProtectionBinding.Violated) return binding;
            FollowProject();
            binding.Check(binding.See(ReadScene()));
            return binding;
        }

        // Before an edit: nothing runs when the timeline is no longer what was bound, when the forecast is blocked, or when a step reaches a
        // protected axis without a matching exception. The rules are read again here, so a forecast made under older ones allows nothing.
        private EditGuard Protect(string action, Dictionary<string, object> p, string exception, bool named)
        {
            string kind = ProtectionActions.Class(action);
            object media = null;
            // Facts of files VEGAS has not opened, sent beside the edits that may bring one in; another action refuses the field as unknown.
            if ((action == "batch" || action == "add_clips" || action == "replace_media") && p.TryGetValue("media", out media)) p.Remove("media");
            if (exception != null && action != "batch" && action != "preview_batch")
                throw new ArgumentException("protection_exception goes with a batch: send this change as a vegas_batch of one step. Nothing was changed.");
            if (kind == null || kind == ProtectionActions.Read) return null;
            ProtectionBinding binding = Checked();
            if (binding.State == ProtectionBinding.None)
            {
                if (exception != null) throw new ArgumentException("This project has no protected range, so exception " + exception + " means nothing here. Nothing was changed.");
                return null;
            }
            string refusal = binding.Refusal(action, p, action == "save_project" && !OutputRules.SamePath(Protocol.AbsolutePath(Protocol.String(p, "path")), project.FilePath), named);
            if (refusal != null) throw Protected(refusal, binding, null);
            if (kind != ProtectionActions.Enforce) return null;
            string sha = action == "batch" && exception != null ? StepsSha(p) : null;
            List<string> actions; List<Dictionary<string, object>> parameters;
            if (action == "batch") ReadSteps(p, out actions, out parameters);
            else { actions = new List<string> { action == "preview_effect" ? "add_effect" : action }; parameters = new List<Dictionary<string, object>> { AsStep(action, p) }; }
            ProtectionReport report = ProtectionPolicy.Evaluate(InUndoBlock<PreviewProject>(ReadPreview), new LiveFacts(this, media as object[]), actions, parameters, binding.Rules, binding.Bound());
            if (report.Blocked)
            {
                Dictionary<string, object> step = report.Forecast["blocked_step"] as Dictionary<string, object>;
                throw Protected("VEGAS would refuse this edit" + (step == null ? "" : ": " + Convert.ToString(step["reason"]).TrimEnd('.', ' ')) + ". This project has protected ranges, so it was not tried. Nothing was changed.", binding, null);
            }
            EditGuard found = new EditGuard { Binding = binding, Bound = binding.Bound() };
            if (report.Count == 0) return found;
            ProtectionViolation first = report.Violations[0];
            string more = report.Count > 1 ? " (" + report.Count + " such changes in all)" : "";
            if (exception == null)
                throw Protected(first.Message + more + " Nothing was changed. " + (report.Unknown ? "Open the file in VEGAS first (vegas_probe_media), or leave that step out."
                    : "Leave the range out, or ask the user for a one-use exception for exactly these steps."), binding, report);
            ProtectionException item = binding.Find(exception);
            string why = item == null ? "exception " + exception + " is not known here" : item.Refusal(report, sha);
            if (why != null) throw Protected(first.Message + more + " It is refused because " + why + ". Nothing was changed.", binding, report);
            // Used from here on, whatever becomes of the batch: an exception never allows a second try.
            item.Used = true;
            string unsaved = SaveBinding(binding);
            if (unsaved != null) throw Protected("The use of exception " + exception + " could not be recorded (" + unsaved + "). Nothing was changed.", binding, report);
            found.Exception = exception; found.Allowed.UnionWith(report.Rules); found.Foreseen = report.Foreseen;
            return found;
        }

        private static string StepsSha(Dictionary<string, object> p)
        {
            List<Dictionary<string, object>> steps = new List<Dictionary<string, object>>();
            foreach (object raw in Protocol.Array(p, "steps", 64)) steps.Add(Protocol.Object(raw, "step"));
            return ProtectionDigest.Steps(steps);
        }

        // A single edit in the form a batch step has: its event by ID.
        private Dictionary<string, object> AsStep(string action, Dictionary<string, object> p)
        {
            Dictionary<string, object> step = new Dictionary<string, object>(p);
            if (step.ContainsKey("event_id") || step.ContainsKey("event_index"))
            {
                step["event_id"] = Id(Event(p));
                step.Remove("track_index"); step.Remove("event_index");
            }
            if (action == "preview_effect") foreach (string name in new[] { "presets", "times", "paths" }) step.Remove(name);
            return step;
        }

        private static ActionFailureException Protected(string message, ProtectionBinding binding, ProtectionReport report)
        {
            Dictionary<string, object> told = report == null || report.Violations.Count == 0 ? new Dictionary<string, object>() : report.Violations[0].ToDictionary();
            told["state"] = binding.State; told["generation"] = binding.Generation;
            if (report != null)
            {
                told["count"] = report.Count; List<object> listed = new List<object>();
                foreach (ProtectionViolation item in report.Violations) if (listed.Count < 10) listed.Add(item.ToDictionary());
                told["violations"] = listed;
            }
            return new ActionFailureException(message, new Dictionary<string, object> { { "protection", told } }, null);
        }

        // After an edit, before it is final: what VEGAS now shows in each protected range is compared with what it showed. Null when all of
        // it is as it was, except where an exception allowed the change; that state is then the accepted one.
        private ProtectionViolation Recheck()
        {
            if (guard == null) return null;
            ProtectionBinding binding = guard.Binding;
            List<SceneTrack> scene = ReadScene();
            if (guard.Allowed.Count > 0) binding.Rebind(scene, guard.Allowed);
            Dictionary<string, List<ViewItem>> views = binding.See(scene);
            foreach (ProtectionRule rule in binding.Rules)
            {
                if (guard.Allowed.Contains(rule.Id))
                {
                    // An exception covers what the forecast showed, not whatever else the edit did to that range.
                    ProtectionViolation beyond = ProtectionBinding.Beyond(rule, binding.Views[rule.Id], views[rule.Id], guard.Foreseen);
                    if (beyond != null) return beyond;
                    continue;
                }
                List<ProtectionViolation> found = ProtectionBinding.Differences(rule, binding.Views[rule.Id], views[rule.Id]);
                if (found.Count > 0) return found[0];
            }
            if (binding.Accept(views, guard.Allowed.Count > 0)) guard.Warning = SaveBinding(binding);
            return null;
        }

        // A single edit that touched a protected range against its forecast is undone at once: Project.Undo() is the last VEGAS call, as in Batch.
        private void CheckAfterEdit()
        {
            ProtectionViolation touched = Recheck();
            if (touched == null) return;
            string rollback = "failed", undoError = null;
            try { vegas.UpdateUI(); } catch (Exception) { }
            try { project.Undo(); rollback = "requested"; } catch (Exception error) { undoError = error.Message; }
            try { vegas.UpdateUI(); } catch (Exception) { }
            guard.Binding.Restore(guard.Bound);
            session.LastJobId = null; session.LastAction = null;
            Dictionary<string, object> details = new Dictionary<string, object> { { "protection", touched.ToDictionary() }, { "rollback", rollback }, { "expected_revision", session.RevisionBefore } };
            if (undoError != null) details["undo_error"] = undoError;
            throw new ActionFailureException(touched.Message + " The forecast had not shown it. " + (undoError == null ? "VEGAS was asked to undo the edit: confirm with get_project that the revision is expected_revision."
                : "Undoing it failed (" + undoError + "): undo it in VEGAS, then read get_project."), details, null) { SkipRevisionRead = true };
        }

        // Null, or why the binding could not be saved. An unsaved project has no path to save it under: its protection lasts as long as the session.
        private string SaveBinding(ProtectionBinding binding)
        {
            if (binding.ProjectPath == null) return null;
            try { ProtectionStore.Save(session.Home, binding, binding.ProjectPath); return null; }
            catch (Exception error) { return error.Message; }
        }

        // The protection goes with the project: under the path VEGAS now gives it, and under a copy save_project just wrote.
        private void FollowProject(string copy = null)
        {
            ProtectionBinding binding = session.Protection;
            if (session.ProtectionStale) return;
            session.FollowSavedProject(project.FilePath);
            if (copy != null && (binding.ProjectPath == null || !OutputRules.SamePath(binding.ProjectPath, copy)))
                try { ProtectionStore.Save(session.Home, binding, copy); } catch (Exception) { }
        }

        // An array that may be empty: no rule releases the protection.
        private static object[] Listed(Dictionary<string, object> p, string name, int max)
        {
            object[] items = p[name] as object[];
            return items != null && items.Length == 0 ? items : Protocol.Array(p, name, max);
        }

        private object BindProtection(Dictionary<string, object> p)
        {
            Protocol.Keys(p, "generation", "workspace", "rules", "exceptions", "digests", "replace", "release");
            List<ProtectionException> exceptions = new List<ProtectionException>();
            if (p.ContainsKey("exceptions")) foreach (object raw in Listed(p, "exceptions", ProtectionException.Max)) exceptions.Add(ProtectionException.Parse(Protocol.Object(raw, "exception")));
            Dictionary<string, string> digests = null;
            if (p.ContainsKey("digests"))
            {
                digests = new Dictionary<string, string>();
                foreach (KeyValuePair<string, object> item in Protocol.Object(p["digests"], "digests")) digests[item.Key] = item.Value as string;
            }
            string generation = Protocol.String(p, "generation"), workspace = Protocol.String(p, "workspace");
            if (workspace.Length > 64) throw new ArgumentException("workspace is longer than 64 characters.");
            ProtectionBinding binding = Checked();
            string path = String.IsNullOrEmpty(project.FilePath) ? null : project.FilePath;
            if (p.ContainsKey("rules"))
            {
                if (p.ContainsKey("release")) throw new ArgumentException("Send rules (the whole new list) or release (rule IDs), not both. Nothing was changed.");
                if (binding.Rules.Count > 0 && !Protocol.Boolean(p, "replace", false))
                    throw new ArgumentException("This project already has " + binding.Rules.Count + " protected range(s); pass replace: true with the whole new list. Nothing was changed.");
                binding.Bind(generation, workspace, path, ProtectionRule.ParseAll(Listed(p, "rules", ProtectionRule.MaxRules)), exceptions, digests, ReadScene());
            }
            else
            {
                // The rules stay as they are: one exception more, or some rules less.
                List<string> released = new List<string>();
                if (p.ContainsKey("release")) foreach (object raw in Protocol.Array(p, "release", ProtectionRule.MaxRules)) released.Add(raw as string);
                binding.Amend(generation, exceptions, released);
            }
            List<ProtectionRule> rules = binding.Rules;
            string unsaved = SaveBinding(binding);
            // undo_last of an earlier edit would change what was just bound.
            if (rules.Count > 0) { session.LastJobId = null; session.LastAction = null; }
            Dictionary<string, object> reply = new Dictionary<string, object>
            {
                { "state", binding.State }, { "generation", binding.Generation }, { "rules", binding.Describe(null) }, { "persisted", path != null && unsaved == null && rules.Count > 0 },
                { "project_token", session.ProjectToken }, { "revision", checkedRevision }
            };
            if (rules.Count > 0 && path == null) reply["warning"] = "The project was never saved: its protection ends with this VEGAS session. Save it to keep the protection.";
            if (unsaved != null) reply["warning"] = "The protection holds in this session but was not saved: " + unsaved;
            return reply;
        }

        private object ProtectionStatus(Dictionary<string, object> p)
        {
            Protocol.Keys(p);
            ProtectionBinding binding = Checked();
            List<object> exceptions = new List<object>();
            foreach (ProtectionException item in binding.Exceptions) exceptions.Add(new Dictionary<string, object> { { "id", item.Id }, { "used", item.Used } });
            return new Dictionary<string, object>
            {
                { "state", binding.State }, { "detail", binding.Detail }, { "generation", binding.Generation }, { "workspace", binding.Workspace },
                { "rules", binding.Describe(binding.Rules.Count == 0 ? null : ReadScene()) }, { "exceptions", exceptions }, { "project_path", String.IsNullOrEmpty(project.FilePath) ? null : project.FilePath },
                { "project_token", session.ProjectToken }, { "revision", session.LastReadRevision = checkedRevision ?? Revision() }
            };
        }

        // The timeline as protection compares it. Texts that take many reads are made only for the events a rule looks at.
        private List<SceneTrack> ReadScene()
        {
            Dictionary<long, long> groups = GroupNumbers();
            bool soloPicture = false, soloSound = false;
            foreach (Track track in project.Tracks) if (track.Solo) { if (track.IsVideo()) soloPicture = true; else soloSound = true; }
            List<SceneTrack> scene = new List<SceneTrack>();
            foreach (Track track in project.Tracks)
            {
                Track live = track; VideoTrack video = track as VideoTrack; AudioTrack audio = track as AudioTrack;
                bool shown = !track.Mute && (track.Solo || !(video != null ? soloPicture : soloSound));
                SceneTrack item = new SceneTrack
                {
                    Name = track.Name, Video = video != null, Adjustment = video != null && video.IsAdjustmentTrack,
                    Look = (shown ? "1" : "0") + "|" + (video != null ? video.CompositeMode + "|" + ProtectedView.R(video.CompositeLevel) : ProtectedView.R(audio.Volume) + (audio.InvertPhase ? "i" : "")),
                    Read = delegate
                    {
                        System.Text.StringBuilder text = new System.Text.StringBuilder("|");
                        AppendEffects(text, live.Effects);
                        if (audio != null) try { text.Append("|bus ").Append(audio.BusTrack == null ? "" : audio.BusTrack.Name).Append('|').Append(ProtectedView.R(audio.PanX)); } catch (Exception) { }
                        return text.ToString();
                    }
                };
                item.Acts = item.Adjustment && track.Effects.Count > 0;
                foreach (Envelope envelope in track.Envelopes)
                {
                    SceneCurve curve = new SceneCurve { Name = envelope.Type.ToString(), Neutral = envelope.Type == EnvelopeType.Volume ? ProtectedView.R(envelope.Neutral) : null };
                    foreach (EnvelopePoint point in envelope.Points) curve.Keys.Add(new SceneKey { X = point.X.Nanos, Value = ProtectedView.R(point.Y), Curve = ((int)point.Curve).ToString(System.Globalization.CultureInfo.InvariantCulture) });
                    item.Curves.Add(curve);
                }
                if (video != null)
                {
                    SceneCurve motion = new SceneCurve { Name = "motion" };
                    try
                    {
                        InUndoBlock(delegate
                        {
                            foreach (TrackMotionKeyframe key in video.TrackMotion.MotionKeyframes)
                                motion.Keys.Add(new SceneKey { X = key.Position.Nanos, Curve = key.Type.ToString(),
                                    Value = ProtectedView.R(key.PositionX) + "," + ProtectedView.R(key.PositionY) + "," + ProtectedView.R(key.Width) + "," + ProtectedView.R(key.Height) + "," + ProtectedView.R(key.RotationZ) });
                            return true;
                        });
                    }
                    catch (Exception) { motion.Keys.Clear(); item.Look += "|motion?"; }
                    item.Curves.Add(motion);
                }
                foreach (TrackEvent ev in track.Events)
                {
                    TrackEvent now = ev; Take take = ev.ActiveTake; long group, start = ev.Start.Nanos;
                    item.Events.Add(new SceneEvent
                    {
                        Key = Id(ev), Video = video != null, Mute = ev.Mute, Start = start, End = start + ev.Length.Nanos, Anchor = start - (take == null ? 0 : take.Offset.Nanos), Rate = ev.PlaybackRate,
                        Group = groups.TryGetValue(ev.EventID, out group) ? group : 0, FadeIn = ev.FadeIn.Length.Nanos, FadeOut = ev.FadeOut.Length.Nanos, Read = delegate { return MoreOf(now); }
                    });
                }
                scene.Add(item);
            }
            return scene;
        }

        private SceneMore MoreOf(TrackEvent ev)
        {
            SceneMore more = new SceneMore();
            System.Text.StringBuilder content = new System.Text.StringBuilder(), look = new System.Text.StringBuilder();
            Take take = ev.ActiveTake; VideoEvent video = ev as VideoEvent; AudioEvent audio = ev as AudioEvent;
            if (take != null)
            {
                bool generated = take.IsGenerator;
                content.Append(generated ? "generated" : OutputRules.TakePath(session.TakePaths, ev.EventID, OutputRules.TakeSignature(take.Name, take.StreamIndex, false), delegate { return take.MediaPath; })[1]);
                content.Append('|').Append(take.StreamIndex).Append(ev.Loop ? "l" : "");
                Media media = generated ? take.Media : null;
                if (media != null && media.Generator != null) AppendEffect(content, media.Generator);
            }
            if (video != null)
            {
                Envelope velocity = null;
                try { velocity = Velocity(video); } catch (Exception) { content.Append("W?"); }
                if (velocity != null) foreach (EnvelopePoint point in velocity.Points) content.Append('W').Append(point.X.Nanos).Append(':').Append(ProtectedView.R(point.Y)).Append(point.Curve);
                foreach (VideoMotionKeyframe key in video.VideoMotion.Keyframes)
                    look.Append(OutputRules.MotionKey(key.Position.Nanos, key.TopLeft.X, key.TopLeft.Y, key.BottomRight.X, key.BottomRight.Y, key.Rotation, key.Type.ToString(), key.Smoothness));
                look.Append(video.ResampleMode).Append(video.MaintainAspectRatio ? "a" : "");
                AppendEffects(look, video.Effects);
                more.Anchored = velocity != null || video.VideoMotion.Keyframes.Count > 1 || video.Effects.Count > 0;
            }
            else if (audio != null)
            {
                look.Append(ProtectedView.R(ev.FadeIn.Gain)).Append(audio.Normalize ? "n" + ProtectedView.R(audio.NormalizeGain) : "").Append(audio.InvertPhase ? "i" : "").Append('p').Append(ProtectedView.R(audio.PitchSemis));
                AppendEffects(look, audio.Effects);
                more.Anchored = audio.Effects.Count > 0;
            }
            Effect before = ev.FadeIn.Transition as Effect, after = ev.FadeOut.Transition as Effect;
            System.Text.StringBuilder fade = new System.Text.StringBuilder(ev.FadeIn.Curve.ToString());
            if (before != null) AppendEffect(fade, before);
            more.FadeIn = fade.ToString();
            fade = new System.Text.StringBuilder(ev.FadeOut.Curve.ToString());
            if (after != null) AppendEffect(fade, after);
            more.FadeOut = fade.ToString(); more.Content = content.ToString(); more.Look = look.ToString();
            return more;
        }

        private object UndoLast(Dictionary<string, object> p)
        {
            Protocol.Keys(p, "job_id");
            string job = Protocol.String(p, "job_id");
            string current = session.RevisionBefore;
            string refusal = OutputRules.UndoRefusal(job, session.LastJobId, current, session.LastRevisionAfter, session.UndoRevoked);
            if (refusal != null) throw new ArgumentException(refusal);
            string undone = session.LastAction, expectedAfter = session.LastRevisionBefore;
            project.Undo();
            vegas.UpdateUI();
            // Nothing is read or awaited after Project.Undo() (measured 2026-10-17 with a Video FX window open): VEGAS applies the
            // undo once this job returns to its message loop, and until then reading effect parameters (the revision) never
            // returned, nor did vegas.WaitForIdle(); both hung VEGAS. The outcome is checked by the next get_project. The job stays
            // undoable: once the undo lands the revision differs, so a repeated undo_last is refused, never doubled.
            return new Dictionary<string, object>
            {
                { "undone_job_id", job }, { "undone_action", undone }, { "revision", null },
                { "restored", null }, { "expected_revision", expectedAfter },
                { "verify", OutputRules.UndoNotVisibleMessage },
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
            Media pooled = null, media = null;
            Step("opening " + path, delegate { pooled = project.MediaPool.Find(path); media = pooled ?? Media.CreateInstance(project, path); });
            bool valid = media.IsValid(), offline = valid && media.IsOffline();
            string refusal = OutputRules.MediaRefusal(path, pooled != null, valid, offline, offline ? CloseMediaOnFocusLoss(vegas) : null);
            if (refusal != null) throw new ArgumentException(refusal);
            return media;
        }

        // "Close media files when not the active application" (Options > Preferences > General). VEGAS object: UI thread only.
        internal static bool? CloseMediaOnFocusLoss(Vegas host)
        {
            try { return host == null ? (bool?)null : host.GetPreference(TPreferenceBOOLType.TPT_fCloseMediaOnLossOfFocus); }
            catch (Exception) { return null; }
        }

        internal static bool SetCloseMediaOnFocusLoss(Vegas host, bool value)
        {
            host.SetPreference(TPreferenceBOOLType.TPT_fCloseMediaOnLossOfFocus, value);
            return CloseMediaOnFocusLoss(host) == value;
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
            Protocol.Keys(p, "width", "height", "fps", "render_quality");
            if (p.Count == 0) throw new ArgumentException("Supply at least one project property.");
            VideoRenderQuality quality = project.Video.RenderQuality;
            if (p.ContainsKey("render_quality") && !RenderQualities.TryGetValue(Protocol.String(p, "render_quality"), out quality))
                throw new ArgumentException("render_quality must be draft, preview, good or best.");
            int width = Protocol.Integer(p, "width", 16, 16384, project.Video.Width);
            int height = Protocol.Integer(p, "height", 16, 16384, project.Video.Height);
            double fps = p.ContainsKey("fps") ? Protocol.Number(p, "fps", 1, 240) : project.Video.FrameRate;
            Protocol.EnsureFresh(expires);
            using (UndoGuard undo = new UndoGuard(this, "CutBridge project settings"))
            {
                if (p.ContainsKey("width")) project.Video.Width = width;
                if (p.ContainsKey("height")) project.Video.Height = height;
                if (p.ContainsKey("fps")) project.Video.FrameRate = fps;
                if (p.ContainsKey("render_quality")) project.Video.RenderQuality = quality;
                undo.Commit();
            }
            vegas.UpdateUI();
            return new Dictionary<string, object> { { "width", project.Video.Width }, { "height", project.Video.Height }, { "fps", project.Video.FrameRate },
                { "render_quality", project.Video.RenderQuality.ToString().ToLowerInvariant() } };
        }

        // Best is VEGAS's full-quality scaler: footage resized for the project (1440p in a 4K project) is resampled best there.
        private static readonly Dictionary<string, VideoRenderQuality> RenderQualities = new Dictionary<string, VideoRenderQuality>
        {
            { "draft", VideoRenderQuality.Draft }, { "preview", VideoRenderQuality.Preview }, { "good", VideoRenderQuality.Good }, { "best", VideoRenderQuality.Best }
        };

        private sealed class ClipPlan : ClipStep
        {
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
            Protocol.Keys(p, "clips", "insert_video_track");
            int? insertVideoTrack = StepRules.OptionalIndex(p, "insert_video_track");
            if (insertVideoTrack.HasValue)
            {
                string insertProblem = OutputRules.TrackInsertProblem(insertVideoTrack.Value, project.Tracks.Count);
                if (insertProblem != null) throw new ArgumentException(insertProblem);
            }
            List<ClipPlan> plans = new List<ClipPlan>();
            foreach (object raw in Protocol.Array(p, "clips", 256))
            {
                ClipPlan plan = new ClipPlan(); plan.Read(raw, insertVideoTrack.HasValue);
                plan.Path = InputPath(plan.Path); plans.Add(plan);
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
            if (insertVideoTrack.HasValue && !plans.Exists(delegate (ClipPlan item) { return item.Video != null; }))
                throw new ArgumentException("insert_video_track needs at least one clip with a video stream. Nothing was changed.");
            List<string> warnings = new List<string>();
            double projectFps = project.Video.FrameRate;
            int offGrid = 0;
            for (int i = 0; i < plans.Count; i++)
            {
                if (plans[i].Video == null) continue;
                string warning = OutputRules.OffGridStartWarning(plans[i].Start, projectFps, i, plans[i].Name ?? Path.GetFileName(plans[i].Path));
                if (warning != null && ++offGrid <= OutputRules.OffGridWarningsListed) warnings.Add(warning);
            }
            string moreOffGrid = OutputRules.MoreOffGridWarning(offGrid);
            if (moreOffGrid != null) warnings.Add(moreOffGrid);
            Protocol.EnsureFresh(expires);
            List<object> added = new List<object>();
            VideoTrack insertedVideo = null;
            using (UndoGuard undo = new UndoGuard(this, "CutBridge add clips"))
            {
                try
                {
                    if (insertVideoTrack.HasValue)
                    {
                        int videoCount = TypedTracks(true).Count;
                        Step("inserting the video track", delegate
                        {
                            insertedVideo = new VideoTrack(project, insertVideoTrack.Value, "CutBridge Video " + (videoCount + 1));
                            project.Tracks.Add(insertedVideo);
                        });
                    }
                    foreach (ClipPlan plan in plans)
                    {
                        TrackEvent video = null, audio = null;
                        // A media-level property: every event using this file shares it.
                        if (plan.Alpha != null) Step("setting the media alpha mode", delegate { ((VideoStream)plan.Video).AlphaChannel = AlphaModes[plan.Alpha]; });
                        if (plan.Video != null)
                        {
                            video = AddEvent(insertedVideo ?? GetTrack(true, plan.VideoTrack), plan, plan.Video);
                            Produce(video);
                            added.Add(new { track_index = video.Track.Index, event_index = video.Index, event_id = Id(video), type = "video",
                                alpha = ((VideoStream)plan.Video).AlphaChannel.ToString() });
                        }
                        if (plan.Audio != null)
                        {
                            audio = AddEvent(GetTrack(false, plan.AudioTrack), plan, plan.Audio);
                            Produce(audio);
                            added.Add(new { track_index = audio.Track.Index, event_index = audio.Index, event_id = Id(audio), type = "audio" });
                        }
                        if (video != null && audio != null)
                        {
                            TrackEventGroup group = new TrackEventGroup(project);
                            project.TrackEventGroups.Add(group); group.Add(video); group.Add(audio);
                        }
                    }
                }
                catch (Exception error)
                {
                    if (added.Count == 0 && insertedVideo != null)
                        try { project.Tracks.RemoveAt(insertedVideo.Index); } catch (Exception) { }
                    if (added.Count > 0)
                        throw new ActionFailureException(
                            OutputRules.PartialProgressMessage(error.Message, added.Count, "event was already added", "events were already added", "added_events"),
                            new Dictionary<string, object> { { "added_events", added } }, error);
                    throw;
                }
                undo.Commit();
            }
            Refresh();
            Dictionary<string, object> receipt = new Dictionary<string, object> { { "added_clips", plans.Count }, { "added_events", added } };
            if (insertedVideo != null)
            {
                receipt["created_track"] = true;
                receipt["inserted_track_index"] = insertedVideo.Index;
                receipt["note"] = "Inserted video track at index " + insertedVideo.Index + ": tracks below it moved down by one.";
            }
            if (warnings.Count > 0) receipt["warnings"] = warnings;
            return receipt;
        }

        // merge_project: the events of another .veg rebuilt after the end of the open project, video track n of the source
        // onto video track n here (audio likewise), keeping the source's gaps. Measured on 2026-10-18: TrackEvent.Copy and
        // moving an event between projects both fail with E_UNEXPECTED, with or without the source as the active background
        // project, so each event is rebuilt from the source's description: takes, timing, fades and transitions, rate,
        // pan/crop, event effects with their OFX parameters and keyframes, generated media (titles), groups. The source is
        // read in the background (Vegas.ReadProject: no dialog, even for missing media), never saved, closed at the end.
        // What cannot be rebuilt is counted in the warnings. A failure removes every event and track the job added.
        private object MergeProject(Dictionary<string, object> p, DateTime expires)
        {
            Protocol.Keys(p, "path");
            string path = Protocol.AbsolutePath(Protocol.String(p, "path"));
            if (!Path.GetExtension(path).Equals(".veg", StringComparison.OrdinalIgnoreCase)) throw new ArgumentException("The source must be a .veg project.");
            if (!File.Exists(path)) throw new ArgumentException("Project file not found: " + path);
            if (OutputRules.SamePath(path, project.FilePath)) throw new ArgumentException("The source is the open project itself. Nothing was changed.");
            Protocol.EnsureFresh(expires);
            Project source = null;
            Step("reading " + path, delegate { source = vegas.ReadProject(path); });
            if (source == null) throw new ArgumentException("VEGAS could not read the project: " + path);
            using (source)
            {
                // Preflight: nothing is added to the timeline until the whole source is known to be rebuildable.
                List<Track> videoTracks = new List<Track>(), audioTracks = new List<Track>();
                Dictionary<string, int> lost = new Dictionary<string, int>();
                int events = 0;
                List<string> unreadable = new List<string>();
                foreach (Track track in source.Tracks)
                {
                    VideoTrack video = track as VideoTrack;
                    if (video != null && video.IsAdjustmentTrack) { Lose(lost, "adjustment tracks", 1); continue; }
                    (track.IsVideo() ? videoTracks : audioTracks).Add(track);
                    LoseCount(lost, "track envelopes", delegate { return track.Envelopes.Count; });
                    if (video != null) LoseCount(lost, "track compositing settings", delegate { return video.CompositeMode != CompositeMode.SrcAlpha || video.IsCompositingParent ? 1 : 0; });
                    events += track.Events.Count;
                }
                List<Track> kept = new List<Track>(videoTracks); kept.AddRange(audioTracks);
                unreadable.AddRange(UnreadableMedia(kept));
                string limit = OutputRules.MergeLimitProblem(videoTracks.Count, audioTracks.Count, events);
                if (limit != null) throw new ArgumentException(limit);
                if (unreadable.Count > 0)
                    throw new ArgumentException("Media of the source is missing or unreadable; relink it in VEGAS, save the source, then merge again. Nothing was changed: "
                        + string.Join(" | ", unreadable.GetRange(0, Math.Min(10, unreadable.Count)).ToArray()) + (unreadable.Count > 10 ? " | ..." : ""));
                LoseCount(lost, "track groups", delegate { return source.TrackGroups.Count; }); LoseCount(lost, "markers", delegate { return source.Markers.Count; });
                LoseCount(lost, "regions", delegate { return source.Regions.Count; }); LoseCount(lost, "command markers", delegate { return source.CommandMarkers.Count; });
                int sourceWidth = 0, sourceHeight = 0; double sourceFps = 0;
                Step("reading the source's video settings", delegate { sourceWidth = source.Video.Width; sourceHeight = source.Video.Height; sourceFps = source.Video.FrameRate; });

                // Both originals are protected from save_project before anything is changed.
                if (!session.MergedSources.Contains(path)) session.MergedSources.Add(path);
                if (!string.IsNullOrEmpty(project.FilePath) && !session.MergedSources.Contains(project.FilePath)) session.MergedSources.Add(project.FilePath);
                // Like add_clips, every source file is opened in the media pool before the timeline is touched.
                Dictionary<string, Media> pool = new Dictionary<string, Media>();
                foreach (Track track in source.Tracks)
                    foreach (TrackEvent ev in track.Events)
                        foreach (Take take in ev.Takes)
                        {
                            string key = MediaKey(take.Media);
                            if (!pool.ContainsKey(key)) pool[key] = RebuildMedia(take.Media, lost);
                        }
                Protocol.EnsureFresh(expires);

                Timecode offset = Time(0);
                foreach (Track track in project.Tracks) foreach (TrackEvent ev in track.Events) if (ev.End > offset) offset = ev.End;
                int tracksBefore = project.Tracks.Count;
                List<object> added = new List<object>();
                List<TrackEvent> created = new List<TrackEvent>();
                List<TrackEventGroup> groups = new List<TrackEventGroup>();
                Dictionary<string, TrackEvent> rebuilt = new Dictionary<string, TrackEvent>();
                using (UndoGuard undo = new UndoGuard(this, "CutBridge merge project"))
                {
                    try
                    {
                        RebuildTracks(videoTracks, true, offset, pool, rebuilt, created, added, lost);
                        RebuildTracks(audioTracks, false, offset, pool, rebuilt, created, added, lost);
                        // A clip's video and audio stay linked, as in the source.
                        List<List<TrackEvent>> sourceGroups = new List<List<TrackEvent>>();
                        Step("reading the source's groups", delegate
                        {
                            foreach (TrackEventGroup group in source.TrackEventGroups)
                            {
                                List<TrackEvent> members = new List<TrackEvent>();
                                foreach (TrackEvent ev in group) { TrackEvent copy; if (rebuilt.TryGetValue(EventKey(ev), out copy)) members.Add(copy); }
                                sourceGroups.Add(members);
                            }
                        });
                        foreach (List<TrackEvent> members in sourceGroups)
                        {
                            if (members.Count < 2) continue;
                            TrackEventGroup linked = new TrackEventGroup(project);
                            Step("grouping '" + members[0].Name + "'", delegate { project.TrackEventGroups.Add(linked); foreach (TrackEvent copy in members) linked.Add(copy); });
                            groups.Add(linked);
                        }
                    }
                    catch (Exception)
                    {
                        // Leave no half-merged timeline: remove what this job added, newest first, then report the failure.
                        foreach (TrackEventGroup group in groups) try { project.TrackEventGroups.Remove(group); } catch (Exception) { }
                        for (int i = created.Count - 1; i >= 0; i--) try { created[i].Track.Events.Remove(created[i]); } catch (Exception) { }
                        for (int i = project.Tracks.Count - 1; i >= tracksBefore; i--) try { project.Tracks.RemoveAt(i); } catch (Exception) { }
                        throw;
                    }
                    undo.Commit();
                }
                // Track settings stay behind: say so where a source track's effect chain differs from its target's.
                for (int i = 0; i < videoTracks.Count + audioTracks.Count; i++)
                {
                    bool video = i < videoTracks.Count; int typed = video ? i : i - videoTracks.Count;
                    Track from = video ? videoTracks[typed] : audioTracks[typed];
                    LoseCount(lost, "track effect chains", delegate { return Chain(from.Effects) != Chain(GetTrack(video, typed).Effects) ? 1 : 0; });
                }
                vegas.UpdateUI();
                return new Dictionary<string, object>
                {
                    { "source", path }, { "offset", Seconds(offset) }, { "created_tracks", project.Tracks.Count - tracksBefore },
                    { "added_events", added },
                    { "warnings", OutputRules.MergeWarnings(project.Video.Width, project.Video.Height, project.Video.FrameRate,
                        sourceWidth, sourceHeight, sourceFps, lost) },
                    { "source_video", new { width = sourceWidth, height = sourceHeight, fps = sourceFps } }
                };
            }
        }

        // Media a project refers to that VEGAS cannot read (missing, offline, an unknown generator): opening such a project shows
        // VEGAS's modal missing-media dialog, and a merge cannot rebuild it.
        private static List<string> UnreadableMedia(System.Collections.IEnumerable tracks)
        {
            List<string> unreadable = new List<string>();
            foreach (Track track in tracks)
                foreach (TrackEvent ev in track.Events)
                    foreach (Take take in ev.Takes)
                    {
                        Media media = take.Media;
                        bool generated = media != null && media.Generator != null;
                        if (media == null || (generated ? media.Generator.PlugIn == null : !media.IsValid() || media.IsOffline()))
                        {
                            string name = media == null ? "(no media) in event '" + ev.Name + "'" : generated ? "generator in event '" + ev.Name + "'" : media.FilePath;
                            if (!unreadable.Contains(name)) unreadable.Add(name);
                        }
                    }
            return unreadable;
        }

        private static void Lose(Dictionary<string, int> lost, string what, int count)
        {
            if (count <= 0) return;
            int known; lost.TryGetValue(what, out known); lost[what] = known + count;
        }

        // A count VEGAS may refuse to read (E_FAIL on a background project): reported as unreadable, never fatal.
        private static void LoseCount(Dictionary<string, int> lost, string what, Func<int> read)
        {
            int count;
            try { count = read(); } catch (Exception) { Lose(lost, "unreadable " + what, 1); return; }
            Lose(lost, what, count);
        }

        // Writes a setting only when it differs, and only a difference that could not be written is counted. Measured on
        // 2026-10-18: VEGAS refuses some setters even for the value already there (a stream's alpha mode), and refuses to
        // read settings that do not apply (FormantLock and FormantShift of an Elastique "Efficient" audio event, in the
        // source and in a new event alike): a source setting VEGAS cannot read has no value to carry, so it is skipped.
        private static void Carry<T>(Dictionary<string, int> lost, string what, Func<T> from, Func<T> read, Action<T> write)
        {
            T value;
            try { value = from(); } catch (Exception) { return; }
            try { if (!EqualityComparer<T>.Default.Equals(read(), value)) write(value); }
            catch (Exception) { Lose(lost, what, 1); }
        }

        // Runs an optional copy step; a failure is counted, not thrown (the event itself is still rebuilt).
        private static void Attempt(Dictionary<string, int> lost, string what, Action action)
        {
            try { action(); } catch (Exception) { Lose(lost, what, 1); }
        }

        private static string EventKey(TrackEvent ev) { return ev.Track.Index + ":" + ev.Index; }
        private static string MediaKey(Media media) { return media.Generator != null ? "generated:" + media.MediaID : media.FilePath; }

        private static string Chain(Effects effects)
        {
            System.Text.StringBuilder text = new System.Text.StringBuilder();
            foreach (Effect fx in effects) text.Append(fx.PlugIn == null ? "?" : fx.PlugIn.UniqueID).Append(fx.Bypass ? "b;" : ";");
            return text.ToString();
        }

        // The source's media in this project: a file is found or opened (as add_clips does); a generated medium (a title,
        // a solid colour) is created again from its generator with the same settings and length.
        private Media RebuildMedia(Media from, Dictionary<string, int> lost)
        {
            if (from.Generator != null)
            {
                Media generated = null;
                Step("creating " + from.Generator.PlugIn.Name, delegate { generated = Media.CreateInstance(project, from.Generator.PlugIn); });
                Step("copying the settings of " + from.Generator.PlugIn.Name, delegate { CopyEffect(from.Generator, generated.Generator, lost); });
                Attempt(lost, "generated media lengths", delegate { generated.Length = from.Length; });
                return generated;
            }
            bool known = false;
            Step("looking up " + from.FilePath, delegate { known = project.MediaPool.Find(from.FilePath) != null; });
            Media media = OpenMedia(from.FilePath);
            if (known) { LoseCount(lost, "media effects of files already in this project", delegate { return from.Effects.Count; }); return media; }
            // Media-level settings, shared by every event of the file: copied only for a file this job brought in.
            Attempt(lost, "media alpha settings", delegate
            {
                foreach (MediaStream stream in from.Streams)
                {
                    VideoStream video = stream as VideoStream;
                    VideoStream target = video == null ? null : media.Streams.GetItemByMediaType(MediaType.Video, TypedIndex(from, stream)) as VideoStream;
                    if (target != null) Carry(lost, "media alpha settings", () => video.AlphaChannel, () => target.AlphaChannel, v => target.AlphaChannel = v);
                }
            });
            Attempt(lost, "media effects", delegate { if (from.Effects.Count > 0) CopyEffects(from.Effects, media.Effects, lost); });
            return media;
        }

        private static int TypedIndex(Media media, MediaStream stream)
        {
            int typed = 0;
            foreach (MediaStream candidate in media.Streams)
            {
                if (candidate.Index == stream.Index) return typed;
                if (candidate.MediaType == stream.MediaType) typed++;
            }
            return 0;
        }

        private void RebuildTracks(List<Track> tracks, bool video, Timecode offset, Dictionary<string, Media> pool, Dictionary<string, TrackEvent> rebuilt,
            List<TrackEvent> created, List<object> added, Dictionary<string, int> lost)
        {
            for (int i = 0; i < tracks.Count; i++)
            {
                Track target = GetTrack(video, i);
                foreach (TrackEvent ev in tracks[i].Events)
                {
                    TrackEvent copy = RebuildEvent(ev, target, offset, pool, created, lost);
                    rebuilt[EventKey(ev)] = copy;
                    added.Add(new { track_index = copy.Track.Index, event_index = copy.Index, event_id = Id(copy), type = video ? "video" : "audio" });
                }
            }
        }

        private TrackEvent RebuildEvent(TrackEvent ev, Track target, Timecode offset, Dictionary<string, Media> pool, List<TrackEvent> created, Dictionary<string, int> lost)
        {
            string name = ev.Name;
            TrackEvent copy = null;
            Step("adding event '" + name + "'", delegate
            {
                copy = ev.IsVideo() ? (TrackEvent)new VideoEvent(project, offset + ev.Start, ev.Length, name) : new AudioEvent(project, offset + ev.Start, ev.Length, name);
                target.Events.Add(copy);
            });
            created.Add(copy);
            // The rate first: VEGAS stores take offsets in event time (see SourceOffset).
            Step("setting the rate of '" + name + "'", delegate { copy.PlaybackRate = ev.PlaybackRate; });
            Take active = null;
            foreach (Take take in ev.Takes)
            {
                Step("rebuilding a take of '" + name + "'", delegate
                {
                    Media media = pool[MediaKey(take.Media)];
                    MediaStream stream = media.Streams.GetItemByMediaType(take.MediaStream.MediaType, TypedIndex(take.Media, take.MediaStream));
                    if (stream == null) throw new InvalidOperationException("the rebuilt media has no matching stream");
                    Take rebuilt = Take.CreateInstance(project, stream);
                    copy.Takes.Add(rebuilt); rebuilt.Offset = take.Offset; rebuilt.Name = take.Name;
                    if (take.IsActive) active = rebuilt;
                });
            }
            if (active != null) Step("choosing the active take of '" + name + "'", delegate { copy.ActiveTake = active; });
            Step("placing '" + name + "'", delegate { copy.Start = offset + ev.Start; copy.Length = ev.Length; });
            Step("setting mute and loop of '" + name + "'", delegate { copy.Mute = ev.Mute; copy.Loop = ev.Loop; });
            Attempt(lost, "snap offsets", delegate { copy.SnapOffset = ev.SnapOffset; });
            Step("rebuilding the fades of '" + name + "'", delegate { CopyFade(ev.FadeIn, copy.FadeIn, lost); CopyFade(ev.FadeOut, copy.FadeOut, lost); });
            VideoEvent video = ev as VideoEvent;
            if (video != null)
            {
                VideoEvent to = (VideoEvent)copy;
                Carry(lost, "video event settings", () => video.MaintainAspectRatio, () => to.MaintainAspectRatio, v => to.MaintainAspectRatio = v);
                Carry(lost, "video event settings", () => video.ReduceInterlace, () => to.ReduceInterlace, v => to.ReduceInterlace = v);
                Carry(lost, "video event settings", () => video.ResampleMode, () => to.ResampleMode, v => to.ResampleMode = v);
                Carry(lost, "video event settings", () => video.UnderSampleRate, () => to.UnderSampleRate, v => to.UnderSampleRate = v);
                Step("rebuilding the pan/crop of '" + name + "'", delegate { CopyMotion(video, to, lost); });
                Step("rebuilding the effects of '" + name + "'", delegate { CopyEffects(video.Effects, to.Effects, lost); });
                LoseCount(lost, "event envelopes", delegate { return video.Envelopes.Count; });
            }
            AudioEvent audio = ev as AudioEvent;
            if (audio != null)
            {
                AudioEvent to = (AudioEvent)copy;
                Carry(lost, "audio event settings", () => audio.Normalize, () => to.Normalize, v => to.Normalize = v);
                Carry(lost, "audio event settings", () => audio.NormalizeGain, () => to.NormalizeGain, v => to.NormalizeGain = v);
                Carry(lost, "audio event settings", () => audio.InvertPhase, () => to.InvertPhase, v => to.InvertPhase = v);
                Carry(lost, "audio event settings", () => audio.Channels, () => to.Channels, v => to.Channels = v);
                // The method first: the other stretch settings depend on it.
                Carry(lost, "audio stretch and pitch settings", () => audio.Method, () => to.Method, v => to.Method = v);
                Carry(lost, "audio stretch and pitch settings", () => audio.PitchLock, () => to.PitchLock, v => to.PitchLock = v);
                Carry(lost, "audio stretch and pitch settings", () => audio.PitchSemis, () => to.PitchSemis, v => to.PitchSemis = v);
                // Each method has its own settings; the other method's are not read (VEGAS may refuse them).
                TimeStretchPitchShift method = TimeStretchPitchShift.None;
                Attempt(lost, "audio stretch and pitch settings", delegate { method = audio.Method; });
                if (method == TimeStretchPitchShift.Classic)
                    Carry(lost, "audio stretch and pitch settings", () => audio.ClassicAttribute, () => to.ClassicAttribute, v => to.ClassicAttribute = v);
                if (method == TimeStretchPitchShift.Elastique)
                {
                    Carry(lost, "audio stretch and pitch settings", () => audio.ElastiqueAttribute, () => to.ElastiqueAttribute, v => to.ElastiqueAttribute = v);
                    Carry(lost, "audio stretch and pitch settings", () => audio.FormantLock, () => to.FormantLock, v => to.FormantLock = v);
                    Carry(lost, "audio stretch and pitch settings", () => audio.FormantShift, () => to.FormantShift, v => to.FormantShift = v);
                }
                Step("rebuilding the effects of '" + name + "'", delegate { CopyEffects(audio.Effects, to.Effects, lost); });
            }
            Attempt(lost, "locks", delegate { copy.Locked = ev.Locked; });
            return copy;
        }

        private static void CopyFade(Fade from, Fade to, Dictionary<string, int> lost)
        {
            to.Length = from.Length;
            Carry(lost, "fade curves", () => from.Curve, () => to.Curve, v => to.Curve = v);
            Carry(lost, "fade curves", () => from.ReciprocalCurve, () => to.ReciprocalCurve, v => to.ReciprocalCurve = v);
            Carry(lost, "fade curves", () => from.Gain, () => to.Gain, v => to.Gain = v);
            // Fade.Envelopes is not read: measured on 2026-10-18, VEGAS 23 refuses it (E_FAIL) on every fade.
            Effect transition = from.Transition as Effect;
            if (transition == null) return;
            if (transition.PlugIn == null) { Lose(lost, "transitions whose plug-in is missing", 1); return; }
            Step("attaching " + transition.PlugIn.Name, delegate { to.Transition = new Effect(transition.PlugIn); });
            CopyEffect(transition, (Effect)to.Transition, lost);
        }

        // Pan/crop keyframes are written through the keyframes VEGAS stored, matched by position (as set_event_motion does).
        private static void CopyMotion(VideoEvent from, VideoEvent to, Dictionary<string, int> lost)
        {
            Attempt(lost, "pan/crop options", delegate { to.VideoMotion.ScaleToFill = from.VideoMotion.ScaleToFill; });
            VideoMotionKeyframes keys = to.VideoMotion.Keyframes;
            foreach (VideoMotionKeyframe key in from.VideoMotion.Keyframes)
                if (key.Position.Nanos != 0) { Timecode at = key.Position; Step("adding a pan/crop keyframe", delegate { keys.Add(new VideoMotionKeyframe(at)); }); }
            foreach (VideoMotionKeyframe key in from.VideoMotion.Keyframes)
            {
                VideoMotionKeyframe stored = null;
                foreach (VideoMotionKeyframe candidate in keys) if (candidate.Position.Nanos == key.Position.Nanos) stored = candidate;
                if (stored == null) { Lose(lost, "pan/crop keyframes", 1); continue; }
                Step("setting a pan/crop keyframe", delegate
                {
                    stored.Bounds = new VideoMotionBounds(key.TopLeft, key.TopRight, key.BottomRight, key.BottomLeft);
                    stored.Center = key.Center; stored.Type = key.Type; stored.Smoothness = key.Smoothness;
                    if (Math.Abs(stored.Rotation - key.Rotation) > 0.000001) stored.Rotation = key.Rotation;
                });
                // Read back: a rotation VEGAS applied on top of the copied corners would move them.
                if (Math.Abs(stored.TopLeft.X - key.TopLeft.X) > 0.5 || Math.Abs(stored.TopLeft.Y - key.TopLeft.Y) > 0.5
                    || Math.Abs(stored.BottomRight.X - key.BottomRight.X) > 0.5 || Math.Abs(stored.BottomRight.Y - key.BottomRight.Y) > 0.5)
                    Lose(lost, "pan/crop keyframes that differ after copying", 1);
            }
        }

        private static void CopyEffects(Effects from, Effects to, Dictionary<string, int> lost)
        {
            foreach (Effect fx in from)
            {
                if (fx.PlugIn == null) { Lose(lost, "effects whose plug-in is missing", 1); continue; }
                int before = to.Count;
                Step("adding " + fx.PlugIn.Name, delegate { to.AddEffect(fx.PlugIn); });
                // As add_effect: work through the effect VEGAS stored at the end of the chain.
                if (to.Count != before + 1) throw new InvalidOperationException("VEGAS did not add " + fx.PlugIn.Name + ".");
                CopyEffect(fx, to[before], lost);
            }
        }

        // Bypass, the named preset, then every OFX parameter value or keyframe (Secret parameters are plug-in state).
        private static void CopyEffect(Effect from, Effect to, Dictionary<string, int> lost)
        {
            Attempt(lost, "effect settings", delegate { to.Bypass = from.Bypass; });
            string preset = PresetOf(from);
            if (preset != null) Attempt(lost, "effect presets", delegate { to.Preset = preset; });
            if (!from.IsOFX || !to.IsOFX)
            {
                if (preset == null) Lose(lost, "settings of non-OFX effects", 1);
                if (from.Keyframes.Count > 1) Lose(lost, "keyframes of non-OFX effects", from.Keyframes.Count - 1);
                return;
            }
            foreach (OFXParameter parameter in from.OFXEffect.Parameters)
            {
                OFXParameterType type = parameter.ParameterType;
                if (type == OFXParameterType.Page || type == OFXParameterType.Group || type == OFXParameterType.PushButton || type == OFXParameterType.Unknown || parameter.Secret) continue;
                OFXParameter target = to.OFXEffect.FindParameterByName(parameter.Name);
                if (target == null || target.ParameterType != type) { Lose(lost, "effect parameters", 1); continue; }
                try { CopyParameter(parameter, target); target.ParameterChanged(); }
                catch (Exception) { Lose(lost, "effect parameters", 1); }
            }
        }

        private static OFXChoice Choice(OFXChoiceParameter parameter, OFXChoice wanted)
        {
            foreach (OFXChoice choice in parameter.Choices) if (choice.Name == wanted.Name) return choice;
            throw new ArgumentException("No choice " + wanted.Name);
        }

        // One OFX parameter: its keyframes when animated (times are event-relative, so they carry over), else its value.
        private static void CopyParameter(OFXParameter from, OFXParameter to)
        {
            bool keys = from.IsAnimated && to.CanAnimate;
            OFXDoubleParameter d = from as OFXDoubleParameter;
            if (d != null) { OFXDoubleParameter t = (OFXDoubleParameter)to; if (!keys) t.Value = d.Value; else foreach (OFXDoubleKeyframe k in d.Keyframes) t.SetValueAtTime(k.Time, k.Value, k.Interpolation); return; }
            OFXDouble2DParameter d2 = from as OFXDouble2DParameter;
            if (d2 != null) { OFXDouble2DParameter t = (OFXDouble2DParameter)to; if (!keys) t.Value = d2.Value; else foreach (OFXDouble2DKeyframe k in d2.Keyframes) t.SetValueAtTime(k.Time, k.Value, k.Interpolation); return; }
            OFXDouble3DParameter d3 = from as OFXDouble3DParameter;
            if (d3 != null) { OFXDouble3DParameter t = (OFXDouble3DParameter)to; if (!keys) t.Value = d3.Value; else foreach (OFXDouble3DKeyframe k in d3.Keyframes) t.SetValueAtTime(k.Time, k.Value, k.Interpolation); return; }
            OFXIntegerParameter i1 = from as OFXIntegerParameter;
            if (i1 != null) { OFXIntegerParameter t = (OFXIntegerParameter)to; if (!keys) t.Value = i1.Value; else foreach (OFXIntegerKeyframe k in i1.Keyframes) t.SetValueAtTime(k.Time, k.Value); return; }
            OFXInteger2DParameter i2 = from as OFXInteger2DParameter;
            if (i2 != null) { OFXInteger2DParameter t = (OFXInteger2DParameter)to; if (!keys) t.Value = i2.Value; else foreach (OFXInteger2DKeyframe k in i2.Keyframes) t.SetValueAtTime(k.Time, k.Value); return; }
            OFXInteger3DParameter i3 = from as OFXInteger3DParameter;
            if (i3 != null) { OFXInteger3DParameter t = (OFXInteger3DParameter)to; if (!keys) t.Value = i3.Value; else foreach (OFXInteger3DKeyframe k in i3.Keyframes) t.SetValueAtTime(k.Time, k.Value); return; }
            OFXBooleanParameter b = from as OFXBooleanParameter;
            if (b != null) { OFXBooleanParameter t = (OFXBooleanParameter)to; if (!keys) t.Value = b.Value; else foreach (OFXBooleanKeyframe k in b.Keyframes) t.SetValueAtTime(k.Time, k.Value); return; }
            OFXChoiceParameter c = from as OFXChoiceParameter;
            if (c != null) { OFXChoiceParameter t = (OFXChoiceParameter)to; if (!keys) t.Value = Choice(t, c.Value); else foreach (OFXChoiceKeyframe k in c.Keyframes) t.SetValueAtTime(k.Time, Choice(t, k.Value)); return; }
            OFXRGBAParameter rgba = from as OFXRGBAParameter;
            if (rgba != null) { OFXRGBAParameter t = (OFXRGBAParameter)to; if (!keys) t.Value = rgba.Value; else foreach (OFXRGBAKeyframe k in rgba.Keyframes) t.SetValueAtTime(k.Time, k.Value); return; }
            OFXRGBParameter rgb = from as OFXRGBParameter;
            if (rgb != null) { OFXRGBParameter t = (OFXRGBParameter)to; if (!keys) t.Value = rgb.Value; else foreach (OFXRGBKeyframe k in rgb.Keyframes) t.SetValueAtTime(k.Time, k.Value); return; }
            OFXStringParameter s = from as OFXStringParameter;
            if (s != null) { OFXStringParameter t = (OFXStringParameter)to; if (!keys) t.Value = s.Value; else foreach (OFXStringKeyframe k in s.Keyframes) t.SetValueAtTime(k.Time, k.Value); return; }
            OFXCustomParameter custom = from as OFXCustomParameter;
            if (custom != null) { OFXCustomParameter t = (OFXCustomParameter)to; if (!keys) t.Value = custom.Value; else foreach (OFXCustomKeyframe k in custom.Keyframes) t.SetValueAtTime(k.Time, k.Value, k.Interpolation); return; }
            throw new NotSupportedException(from.ParameterType.ToString());
        }

        private List<Track> TypedTracks(bool video)
        {
            List<Track> tracks = new List<Track>();
            foreach (Track track in project.Tracks)
                if ((video && track.IsVideo() && !((VideoTrack)track).IsAdjustmentTrack) || (!video && track.IsAudio())) tracks.Add(track);
            return tracks;
        }

        private Track GetTrack(bool video, int typedIndex)
        {
            List<Track> tracks = TypedTracks(video);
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
            try
            {
                Take take = Take.CreateInstance(project, stream); ev.Takes.Add(take); take.Offset = Time(plan.Offset);
                ev.Loop = false; ev.FadeIn.Length = Time(plan.FadeIn); ev.FadeOut.Length = Time(plan.FadeOut);
            }
            catch (Exception)
            {
                try { track.Events.Remove(ev); } catch (Exception) { }
                throw;
            }
            return ev;
        }

        private static void ValidateSource(Media media, MediaStream stream, double offset, double duration, double rate)
        {
            string problem = StepRules.SourceProblem(IsImage(media), stream is VideoStream, Seconds(stream.Length), media.FilePath, offset, duration, rate);
            if (problem != null) throw new ArgumentException(problem);
        }

        // event_id is stable across insertions and deletions; indices are accepted for older clients.
        // When both are supplied they must designate the same event.
        private TrackEvent Event(Dictionary<string, object> p)
        {
            TrackEvent byId = null;
            if (p.ContainsKey("event_id"))
            {
                long id = Protocol.EventId(p, "event_id");
                if (known != null && known.TryGetValue(id, out byId) && !(byId.IsValid() && byId.EventID == id)) byId = null;
                if (byId == null)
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
            TrackEvent ev = Event(p);
            if (ev.Locked) throw new ArgumentException("Selected event is locked.");
            VideoEvent videoEvent = ev as VideoEvent; AudioEvent audioEvent = ev as AudioEvent;
            EditStep step = EditStep.Parse(p, videoEvent != null, audioEvent != null, Seconds(ev.Start), Seconds(ev.Length), SourceOffset(ev),
                Seconds(ev.FadeIn.Length), Seconds(ev.FadeOut.Length), ev.Mute, audioEvent != null && audioEvent.Normalize);
            double offset = step.Offset, duration = step.Duration;
            if (p.ContainsKey("offset") || p.ContainsKey("duration"))
            {
                if (ev.ActiveTake == null) throw new ArgumentException("Event has no active source take to edit.");
                if (ev.PlaybackRate <= 0) throw new ArgumentException("Unsupported nonpositive event playback rate.");
                ValidateSource(ev.ActiveTake.Media, ev.ActiveTake.MediaStream, offset, duration, ev.PlaybackRate);
            }
            Protocol.EnsureFresh(expires);
            using (UndoGuard undo = new UndoGuard(this, "CutBridge edit event"))
            {
                if (step.Has("start")) ev.Start = Time(step.Start);
                if (step.Has("duration")) ev.Length = Time(duration);
                if (step.Has("offset")) ev.ActiveTake.Offset = TakeOffset(offset, ev.PlaybackRate);
                if (step.Has("mute")) ev.Mute = step.Mute;
                if (step.Has("fade_in")) ev.FadeIn.Length = Time(step.FadeIn);
                if (step.Has("fade_out")) ev.FadeOut.Length = Time(step.FadeOut);
                if (step.CurveIn != null) Step("setting the fade-in curve", delegate { ev.FadeIn.Curve = Curves[step.CurveIn]; });
                if (step.CurveOut != null) Step("setting the fade-out curve", delegate { ev.FadeOut.Curve = Curves[step.CurveOut]; });
                if (step.Resample != null) Step("setting the resample mode", delegate { videoEvent.ResampleMode = ResampleModes[step.Resample]; });
                // Measured: an audio event's FadeIn.Gain and FadeOut.Gain are one value, the event's gain.
                if (step.Has("gain_db")) Step("setting the event gain", delegate { ev.FadeIn.Gain = (float)Linear(step.GainDb); });
                if (step.Has("normalize")) Step("setting normalize", delegate { audioEvent.Normalize = step.Normalize; });
                undo.Commit();
            }
            Refresh();
            Dictionary<string, object> receipt = EventReceipt(ev);
            receipt["fade_in_curve"] = ev.FadeIn.Curve.ToString().ToLowerInvariant(); receipt["fade_out_curve"] = ev.FadeOut.Curve.ToString().ToLowerInvariant();
            if (videoEvent != null) receipt["resample_mode"] = ResampleName(videoEvent.ResampleMode);
            if (audioEvent != null)
            {
                receipt["gain_db"] = Db(ev.FadeIn.Gain); receipt["normalize"] = audioEvent.Normalize;
                if (audioEvent.Normalize) receipt["normalize_gain_db"] = Db(audioEvent.NormalizeGain);
            }
            return receipt;
        }

        private static readonly Dictionary<string, CurveType> Curves = new Dictionary<string, CurveType>
        {
            { "linear", CurveType.Linear }, { "fast", CurveType.Fast }, { "slow", CurveType.Slow }, { "smooth", CurveType.Smooth }, { "sharp", CurveType.Sharp }
        };

        // Disable shows each source frame as is (no blended ghost frames when the rate or frame rate differs); optical_flow
        // interpolates new frames for slow motion (accepted by VEGAS 23 in the probe; its render cost is not measured).
        private static readonly Dictionary<string, VideoResampleMode> ResampleModes = new Dictionary<string, VideoResampleMode>
        {
            { "project", VideoResampleMode.ProjectLevel }, { "smart", VideoResampleMode.Smart }, { "force", VideoResampleMode.Force },
            { "disable", VideoResampleMode.Disable }, { "optical_flow", VideoResampleMode.OpticalFlow }
        };

        private static string ResampleName(VideoResampleMode mode)
        {
            foreach (KeyValuePair<string, VideoResampleMode> item in ResampleModes) if (item.Value == mode) return item.Key;
            return mode.ToString().ToLowerInvariant();
        }

        // Markers and regions on the timeline, and the ruler tempo: the plan's beats and sequences become visible in VEGAS.
        private object SetMarkers(Dictionary<string, object> p, DateTime expires)
        {
            MarkerStep step = MarkerStep.Parse(p);
            List<double[]> spans = step.Regions;
            Protocol.EnsureFresh(expires);
            using (UndoGuard undo = new UndoGuard(this, "CutBridge markers"))
            {
                if (step.Replace) { Step("clearing the markers", delegate { project.Markers.Clear(); }); Step("clearing the regions", delegate { project.Regions.Clear(); }); }
                foreach (KeyValuePair<double, string> m in step.Markers) Step("adding a marker at " + N(m.Key) + " s", delegate { project.Markers.Add(new Marker(Time(m.Key), m.Value)); });
                for (int i = 0; i < spans.Count; i++)
                {
                    double[] span = spans[i]; string label = step.RegionLabels[i];
                    Step("adding a region at " + N(span[0]) + " s", delegate { project.Regions.Add(new Region(Time(span[0]), Time(span[1]), label)); });
                }
                if (step.Bpm.HasValue) Step("setting the tempo", delegate { project.Ruler.BeatsPerMinute = step.Bpm.Value; });
                if (step.BeatsPerMeasure.HasValue) Step("setting the beats per measure", delegate { project.Ruler.BeatsPerMeasure = (uint)step.BeatsPerMeasure.Value; });
                undo.Commit();
            }
            Refresh();
            return MarkersInfo(true);
        }

        // A title (Titles & Text) or a solid colour, made by VEGAS's own generators, on a video track counted like add_clips.
        // The text is written as RTF (plain text renders nothing); preset and OFX parameters style it.
        private object AddGenerated(Dictionary<string, object> p, DateTime expires)
        {
            RefuseWhileMediaCloses("add_generated");
            GeneratedStep step = GeneratedStep.Parse(p);
            int? insertAt = step.InsertAt;
            if (insertAt.HasValue)
            {
                string insertProblem = OutputRules.TrackInsertProblem(insertAt.Value, project.Tracks.Count);
                if (insertProblem != null) throw new ArgumentException(insertProblem);
            }
            List<ParsedParameter> parsed;
            string preset = step.Preset;
            PlugInNode generator = PlannedGenerated(step.Generator, preset, step.Parameters, step.Duration, out parsed);
            Protocol.EnsureFresh(expires);
            Media media = null; List<VideoEvent> added = new List<VideoEvent>(); List<Media> createdMedia = new List<Media>();
            int tracksBefore = project.Tracks.Count;
            VideoTrack insertedTrack = null;
            using (UndoGuard undo = new UndoGuard(this, "CutBridge generated media"))
            {
                try
                {
                    Track target;
                    if (insertAt.HasValue)
                    {
                        int videoCount = TypedTracks(true).Count;
                        Step("inserting the video track", delegate
                        {
                            insertedTrack = new VideoTrack(project, insertAt.Value, "CutBridge Video " + (videoCount + 1));
                            project.Tracks.Add(insertedTrack);
                        });
                        target = insertedTrack;
                    }
                    else target = GetTrack(true, step.Track);
                    media = AddGeneratedEvent(generator, preset, target, step.Start, step.Duration, step.Name, step.Rtf, parsed, added, createdMedia);
                }
                catch (Exception)
                {
                    // As in merge_project: remove the event, then the generated media from the pool, then any tracks created.
                    RemoveEvents(added);
                    RemoveGeneratedMedia(createdMedia);
                    if (insertedTrack != null) try { project.Tracks.RemoveAt(insertedTrack.Index); } catch (Exception) { }
                    else for (int i = project.Tracks.Count - 1; i >= tracksBefore; i--) try { project.Tracks.RemoveAt(i); } catch (Exception) { }
                    throw;
                }
                undo.Commit();
            }
            Refresh();
            Dictionary<string, object> receipt = EventReceipt(added[0]);
            receipt["generator"] = generator.Name; receipt["preset"] = preset;
            if (insertedTrack != null)
            {
                receipt["created_track"] = true;
                receipt["note"] = "Inserted video track at index " + insertedTrack.Index + ": tracks below it moved down by one.";
            }
            try { receipt["parameters"] = ParametersInfo(media.Generator); }
            catch (Exception error) { receipt["parameters_error"] = error.Message; }
            return receipt;
        }

        // What can be checked of a generated media before it exists.
        private PlugInNode PlannedGenerated(string name, string preset, object[] parameters, double duration, out List<ParsedParameter> parsed)
        {
            PlugInNode generator = FindGenerator(name);
            if (preset != null && !PresetNames(generator.Presets).Contains(preset))
                throw new ArgumentException("Generator '" + generator.Name + "' has no preset '" + preset + "'.");
            parsed = ParseParameters(parameters, duration);
            return generator;
        }

        // One generated media and its event on track. Both are recorded before later steps so the caller's catch can clean up.
        private Media AddGeneratedEvent(PlugInNode generator, string preset, Track track, double start, double duration, string name, string rtf,
            IList<ParsedParameter> parsed, List<VideoEvent> added, List<Media> createdMedia)
        {
            Media media = null;
            Step("creating " + generator.Name, delegate { media = preset == null ? Media.CreateInstance(project, generator) : Media.CreateInstance(project, generator, preset); });
            createdMedia.Add(media);
            List<ParsedParameter> toApply = new List<ParsedParameter>();
            if (rtf != null) toApply.Add(TextParameter(rtf));
            if (parsed != null) toApply.AddRange(parsed);
            ValidateParametersFor(media.Generator, toApply, duration);
            Step("setting the generated length", delegate { media.Length = Time(duration); });
            VideoEvent ev = new VideoEvent(project, Time(start), Time(duration), name);
            added.Add(ev);
            Step("adding the event", delegate { track.Events.Add(ev); });
            Produce(ev);   // its EventID is read once it is on the track
            Step("adding the take", delegate { ev.Takes.Add(Take.CreateInstance(project, media.GetVideoStreamByIndex(0))); });
            ApplyParameters(media.Generator, toApply);
            return media;
        }

        private static void RemoveEvents(List<VideoEvent> added)
        {
            for (int i = added.Count - 1; i >= 0; i--) try { added[i].Track.Events.Remove(added[i]); } catch (Exception) { }
        }

        // Removes generated Media entries created by a failed add_generated/add_subtitles after their events are removed.
        private void RemoveGeneratedMedia(List<Media> createdMedia)
        {
            for (int i = createdMedia.Count - 1; i >= 0; i--)
            {
                try
                {
                    Media media = createdMedia[i];
                    if (media == null || !media.IsValid()) continue;
                    foreach (string key in OutputRules.GeneratedMediaKeys(media.KeyString, media.FilePath))
                    {
                        Media found = null;
                        try { found = project.MediaPool[key] as Media; } catch (Exception) { }
                        if (OutputRules.CanRemovePooledMedia(true, key, found == null ? (uint?)null : found.MediaID, media.MediaID))
                        {
                            project.MediaPool.Remove(key);
                            break;
                        }
                    }
                }
                catch (Exception) { }
            }
        }

        // Burned-in subtitles: one Titles & Text event per cue, in one undo block. By default on a new video track inserted at
        // index 0, so they draw over the footage (new typed tracks go below the others); video_track uses an existing one, refused
        // when one of its events overlaps a cue (two titles overlapping on one track crossfade). Cues must not overlap.
        // Pixels a Titles & Text line takes per point of size and per line of frame height, for a font drawn by GDI at 1 px: Arial 16
        // at 1080 lines drew a 1393 px line that GDI measures 1666 px at 100 px (VEGAS 23, 2026-11-12; a shorter line gave 0.76 of
        // that ratio, so the wider one is kept and lines are fitted a little early rather than late).
        private const double TitlePixelsPerPoint = 1393.0 / 1666.0 * 100.0 / 16.0 / 1080.0;

        // The cue's parameters, with Location's y moved when the block would otherwise leave the frame (OutputRules.KeepInside).
        private static object[] Placed(object[] parameters, double halfHeight, ref int moved)
        {
            for (int i = 0; i < parameters.Length; i++)
            {
                Dictionary<string, object> spec = parameters[i] as Dictionary<string, object>;
                if (spec == null || !spec.ContainsKey("point") || !"Location".Equals(spec.ContainsKey("name") ? spec["name"] as string : null)) continue;
                double[] point = Numbers(spec, "point", 2, 2);
                double y = OutputRules.KeepInside(point[1], halfHeight, 0.02);
                if (y == point[1]) return parameters;
                object[] copy = (object[])parameters.Clone();
                copy[i] = new Dictionary<string, object> { { "name", "Location" }, { "point", new object[] { point[0], y } } };
                moved++;
                return copy;
            }
            return parameters;
        }

        private object AddSubtitles(Dictionary<string, object> p, DateTime expires)
        {
            RefuseWhileMediaCloses("add_subtitles");
            SubtitleStep step = SubtitleStep.Parse(p);
            int? insertAt = step.InsertAt;
            if (insertAt.HasValue)
            {
                string insertProblem = OutputRules.TrackInsertProblem(insertAt.Value, project.Tracks.Count);
                if (insertProblem != null) throw new ArgumentException(insertProblem);
            }
            PlugInNode generator = FindGenerator("Titles & Text");
            string font = step.Font, name = step.Name;
            double size = step.Size;
            object[] parameters = step.Parameters;
            List<double[]> spans = step.Spans; List<string> rtfs = new List<string>();
            int refitted = 0, moved = 0;
            List<object[]> cueParameters = new List<object[]>();
            // A title's size follows the frame's height, so on a portrait frame the same size drew lines wider than the frame (measured:
            // cut at both edges in 1080x1920). Subtitle sizes count against the frame's short side instead: unchanged in landscape, the
            // pixel size of a landscape frame of the same width in portrait. Lines are then fitted to 90 % of the frame's width, since
            // the server wraps by characters without knowing the frame.
            int frameWidth = project.Video.Width, frameHeight = project.Video.Height;
            double drawn = size * Math.Min(frameWidth, frameHeight) / frameHeight;
            double scale = drawn * frameHeight * TitlePixelsPerPoint / 100.0, maxWidth = 0.9 * frameWidth;
            using (System.Drawing.Font measure = new System.Drawing.Font(String.IsNullOrEmpty(font) ? "Verdana" : font, 100f, System.Drawing.GraphicsUnit.Pixel))
            {
                Func<string, double> width = delegate(string line)
                {
                    return System.Windows.Forms.TextRenderer.MeasureText(line, measure, System.Drawing.Size.Empty,
                        System.Windows.Forms.TextFormatFlags.NoPadding | System.Windows.Forms.TextFormatFlags.SingleLine).Width * scale;
                };
                // GDI's line spacing overestimates VEGAS's (2 lines: 192 px estimated, 179 px of ink at 1080): a block moves a little early.
                Func<string, double> halfHeight = delegate(string block)
                {
                    return System.Windows.Forms.TextRenderer.MeasureText(block, measure, System.Drawing.Size.Empty,
                        System.Windows.Forms.TextFormatFlags.NoPadding).Height * scale / frameHeight / 2.0;
                };
                foreach (string text in step.Texts)
                {
                    string fitted = OutputRules.FitLines(text, width, maxWidth);
                    if (fitted != text) refitted++;
                    rtfs.Add(OutputRules.TitleRtf(fitted, font, drawn));
                    cueParameters.Add(Placed(parameters, halfHeight(fitted), ref moved));
                }
            }
            Track existing = null;
            List<double[]> occupied = new List<double[]>();
            if (step.Track.HasValue)
            {
                int typed = step.Track.Value;
                List<Track> tracks = TypedTracks(true);
                if (typed >= tracks.Count) throw new ArgumentException("video_track " + typed + " does not exist; omit it for a new track at the top.");
                existing = tracks[typed];
                foreach (TrackEvent ev in existing.Events) occupied.Add(new double[] { Seconds(ev.Start), Seconds(ev.End) });
            }
            string conflict = OutputRules.SubtitleConflict(spans, occupied);
            if (conflict != null) throw new ArgumentException(conflict);
            List<List<ParsedParameter>> parsedCues = new List<List<ParsedParameter>>(spans.Count);
            for (int i = 0; i < spans.Count; i++) parsedCues.Add(ParseParameters(cueParameters[i], spans[i][1] - spans[i][0]));
            Protocol.EnsureFresh(expires);
            Track track = existing; Media first = null; List<VideoEvent> added = new List<VideoEvent>(); List<Media> createdMedia = new List<Media>();
            using (UndoGuard undo = new UndoGuard(this, "CutBridge subtitles"))
            {
                try
                {
                    if (existing == null)
                    {
                        // AddVideoTrack inserts at the top (probe 2026-10-21); insert_at places the new track at an explicit index.
                        VideoTrack created = null;
                        if (insertAt.HasValue)
                            Step("inserting the subtitle track", delegate { created = new VideoTrack(project, insertAt.Value, "CutBridge Subtitles"); project.Tracks.Add(created); });
                        else
                        {
                            Step("adding the subtitle track", delegate { created = project.AddVideoTrack(); });
                            Step("naming it", delegate { created.Name = "CutBridge Subtitles"; });
                        }
                        track = created;
                    }
                    for (int i = 0; i < spans.Count; i++)
                    {
                        Protocol.EnsureFresh(expires);
                        Media media = AddGeneratedEvent(generator, null, track, spans[i][0], spans[i][1] - spans[i][0], name, rtfs[i], parsedCues[i], added, createdMedia);
                        if (first == null) first = media;
                    }
                }
                catch (Exception)
                {
                    RemoveEvents(added);
                    RemoveGeneratedMedia(createdMedia);
                    if (existing == null && track != null) try { project.Tracks.RemoveAt(track.Index); } catch (Exception) { }
                    throw;
                }
                undo.Commit();
            }
            Refresh();
            List<object> events = new List<object>();
            foreach (VideoEvent ev in added) events.Add(new Dictionary<string, object> { { "event_id", Id(ev) }, { "start", Seconds(ev.Start) }, { "duration", Seconds(ev.Length) } });
            Dictionary<string, object> receipt = new Dictionary<string, object>
            {
                { "track_index", track.Index }, { "created_track", existing == null }, { "added", added.Count }, { "events", events }
            };
            if (existing == null) receipt["note"] = track.Index == 0
                ? "The subtitle track went to index 0: every other track index moved down by one."
                : "The subtitle track went to index " + track.Index + ": tracks below it moved down by one.";
            if (refitted > 0) receipt["refitted"] = refitted;   // cues whose lines were broken further to fit the frame's width
            if (drawn != size) receipt["size_drawn"] = drawn;   // a portrait frame: the size counted against its width
            if (moved > 0) receipt["moved"] = moved;   // cues whose Location y moved so that the block stays inside the frame
            try { receipt["parameters"] = ParametersInfo(first.Generator); }
            catch (Exception error) { receipt["parameters_error"] = error.Message; }
            return receipt;
        }

        private PlugInNode FindGenerator(string name)
        {
            Dictionary<string, PlugInNode> found = new Dictionary<string, PlugInNode>();
            Collect(vegas.Generators, name, found);
            if (found.Count == 0) throw new ArgumentException("VEGAS has no generator named '" + name + "'.");
            foreach (PlugInNode node in found.Values) return node;
            return null;
        }

        // Timeline frames as PNG files, without a render (SaveSnapshot, at the project size). Measured 2026-10-21: frames came
        // out entirely black unless vegas.UpdateUI() ran after the timeline changed, so it runs first, and a uniform image is
        // retaken once. The play cursor moves to each time; it is put back. Nothing in the project changes.
        private object Snapshot(Dictionary<string, object> p, DateTime expires)
        {
            Protocol.Keys(p, "shots");
            RefuseWhileMediaCloses("snapshot");
            object[] raw = Protocol.Array(p, "shots", 16);
            if (raw.Length == 0) throw new ArgumentException("shots needs at least one {time, path}.");
            HashSet<string> paths = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            List<KeyValuePair<double, string>> shots = new List<KeyValuePair<double, string>>();
            foreach (object item in raw)
            {
                Dictionary<string, object> shot = Protocol.Object(item, "shot"); Protocol.Keys(shot, "time", "path");
                shots.Add(new KeyValuePair<double, string>(ShotTime(Protocol.Number(shot, "time", 0, 2592000), 0, Seconds(project.Length), "the project"),
                    ShotPath(Protocol.String(shot, "path"), paths)));
            }
            Timecode cursor = vegas.Transport.CursorPosition;
            string currentRevision = checkedRevision ?? Revision();
            Dictionary<string, double> previousBatch = new Dictionary<string, double>(session.LastSnapshotFrames, StringComparer.Ordinal);
            string previousRevision = session.LastSnapshotRevision;
            Dictionary<string, double> batchFrames = new Dictionary<string, double>(StringComparer.Ordinal);
            List<object> results = new List<object>();
            try
            {
                vegas.UpdateUI();
                foreach (KeyValuePair<double, string> shot in shots)
                {
                    Protocol.EnsureFresh(expires);
                    results.Add(Shoot(shot.Key, shot.Value, previousBatch, previousRevision, currentRevision, batchFrames));
                    if (!File.Exists(shot.Value)) break;
                }
            }
            finally { try { vegas.Transport.CursorPosition = cursor; } catch (Exception) { } }
            if (batchFrames.Count > 0)
            {
                session.LastSnapshotRevision = currentRevision;
                session.LastSnapshotFrames.Clear();
                foreach (KeyValuePair<string, double> item in batchFrames) session.LastSnapshotFrames[item.Key] = item.Value;
            }
            Dictionary<string, object> reply = new Dictionary<string, object>
            {
                { "shots", results }, { "width", project.Video.Width }, { "height", project.Video.Height },
                { "project_token", session.ProjectToken }, { "note", "A uniform image (one flat colour) can be a real black frame or a frame VEGAS did not draw; compare with a render when it matters." }
            };
            if (results.Count > 0 && !File.Exists(shots[results.Count - 1].Value)) { reply["skipped"] = shots.Count - results.Count; reply["hint"] = SnapshotHint(); }
            return reply;
        }

        private static double ShotTime(double time, double from, double to, string where)
        {
            if (time < from || time >= to) throw new ArgumentException("Snapshot time " + N(time) + " s is not inside " + where + " (" + N(from) + " s to " + N(to) + " s).");
            return time;
        }

        private static string ShotPath(string raw, HashSet<string> taken)
        {
            string path = Protocol.AbsolutePath(raw);
            if (!path.EndsWith(".png", StringComparison.OrdinalIgnoreCase) || !Directory.Exists(Path.GetDirectoryName(path)) || File.Exists(path) || !taken.Add(path))
                throw new ArgumentException("Snapshot paths must be new, distinct .png files in an existing folder: " + path);
            return path;
        }

        // One SaveSnapshot, retaken once when the image is one flat colour or repeats a frame from the previous
        // snapshot batch after a change or at another timestamp. The caller calls UpdateUI first and restores the cursor.
        private Dictionary<string, object> Shoot(double time, string path,
            IDictionary<string, double> previousBatch = null, string previousRevision = null,
            string currentRevision = null, IDictionary<string, double> recordedBatch = null)
        {
            object status = null; double? spread = null; string gridHash = null; bool retried = false;
            Step("taking a snapshot at " + N(time) + " s", delegate { status = vegas.SaveSnapshot(path, ImageFileFormat.PNG, Time(time)); });
            if (File.Exists(path)) spread = SampleFrame(path, out gridHash);
            if (OutputRules.ShouldRetakeSnapshot(spread, gridHash, previousBatch, previousRevision, currentRevision, time))
            {
                retried = true;
                try { vegas.Transport.CursorPosition = Time(time); } catch (Exception) { }
                vegas.UpdateUI(); Protocol.DeleteQuietly(path);
                Step("retaking the snapshot at " + N(time) + " s", delegate { status = vegas.SaveSnapshot(path, ImageFileFormat.PNG, Time(time)); });
                gridHash = null;
                spread = File.Exists(path) ? SampleFrame(path, out gridHash) : null;
            }
            if (recordedBatch != null && !String.IsNullOrEmpty(gridHash) && !recordedBatch.ContainsKey(gridHash))
                recordedBatch[gridHash] = time;
            // Measured 2026-10-22: with "Close media files when not the active application" on and VEGAS in the background,
            // every shot blocked the UI for about 20 s and returned Failed, even with no media on screen: callers stop at the first.
            return new Dictionary<string, object>
            {
                { "time", time }, { "path", path }, { "status", status == null ? null : status.ToString() },
                { "exists", File.Exists(path) }, { "bytes", File.Exists(path) ? (object)new FileInfo(path).Length : null },
                { "uniform", spread != null && spread.Value < 1.0 }, { "retried", retried }
            };
        }

        // Read at the call, not from the heartbeat cache: the user may have just clicked Keep media open.
        private void RefuseWhileMediaCloses(string action)
        {
            string refusal = OutputRules.CloseMediaRefusal(action, CloseMediaOnFocusLoss(vegas));
            if (refusal != null) throw new ArgumentException(refusal);
        }

        private string SnapshotHint()
        {
            return CloseMediaOnFocusLoss(vegas) == true
                ? "VEGAS's preference 'Close media files when not the active application' is on: snapshots fail while VEGAS is in the background. Ask the user to turn on Keep media open in the CutBridge panel, then retry."
                : "VEGAS wrote no image. The remaining times were not tried.";
        }

        // An effect shown without keeping it (plan 3.3): reference snapshots of the event, then for each preset the effect is
        // added at the end of the event's chain (after its existing effects), the same times are snapshotted and the effect is
        // removed. Nothing is committed: once the timeline is back to its revision the undo block is cancelled, so neither the
        // project nor the undo history keeps it. Python compares the images. Heavy plug-ins are refused: one 4K frame of Motion
        // Blur never came in 6 min (measured), and SaveSnapshot would hold the UI thread.
        private object PreviewEffect(Dictionary<string, object> p, DateTime expires)
        {
            Protocol.Keys(p, "event_id", "track_index", "event_index", "plugin", "presets", "parameters", "times", "paths");
            RefuseWhileMediaCloses("preview_effect");
            if (!p.ContainsKey("event_id") && !p.ContainsKey("event_index")) throw new ArgumentException("preview_effect needs an event: event_id or track_index with event_index.");
            TrackEvent target = Event(p);
            double duration; Dictionary<string, object> receipt; string kind;
            Effects effects = EffectTarget(p, out duration, out receipt, out kind);
            if (kind != "video") throw new ArgumentException("preview_effect compares pictures: target a video event.");
            PlugInNode plugIn = FindPlugIn("video", Protocol.String(p, "plugin"));
            if (OutputRules.HeavyEffect(plugIn.Name, project.Video.Height) != null)
                throw new ArgumentException("preview_effect refuses '" + plugIn.Name + "' above 1080p: one frame can take minutes or never come, and VEGAS would stay frozen. Nothing was changed.");
            List<string> presets = new List<string>();
            foreach (object raw in p.ContainsKey("presets") ? Protocol.Array(p, "presets", 6) : new object[0])
            {
                string preset = raw as string;
                if (preset == null || !PresetNames(plugIn.Presets).Contains(preset))
                    throw new ArgumentException("Plug-in '" + plugIn.Name + "' has no preset '" + raw + "'. Call list_effects with its name.");
                presets.Add(preset);
            }
            if (presets.Count == 0) presets.Add(null); // the plug-in's default settings
            object[] parameters = p.ContainsKey("parameters") ? Protocol.Array(p, "parameters", 32) : new object[0];
            RefuseParametersOn(plugIn, parameters.Length);
            List<ParsedParameter> parsed = ParseParameters(parameters, duration);
            object[] rawTimes = Protocol.Array(p, "times", 3), rawPaths = Protocol.Array(p, "paths", 21);
            if (rawTimes.Length == 0 || rawPaths.Length != rawTimes.Length * (presets.Count + 1))
                throw new ArgumentException("preview_effect needs 1 to 3 times and one path per time for the reference and for each preset.");
            List<double> times = new List<double>();
            foreach (object raw in rawTimes)
                times.Add(ShotTime(Protocol.Number(new Dictionary<string, object> { { "time", raw } }, "time", 0, 2592000), Seconds(target.Start), Seconds(target.End), "the event"));
            HashSet<string> taken = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            Queue<string> paths = new Queue<string>();
            foreach (object raw in rawPaths) paths.Enqueue(ShotPath(raw as string, taken));
            Protocol.EnsureFresh(expires);
            string revision = Revision();
            Timecode cursor = vegas.Transport.CursorPosition;
            List<object> reference = new List<object>(), variants = new List<object>();
            string hint = null;
            try
            {
                vegas.UpdateUI();
                foreach (double time in times)
                {
                    Dictionary<string, object> shot = Shoot(time, paths.Dequeue()); reference.Add(shot);
                    if (!(bool)shot["exists"]) { hint = SnapshotHint(); break; }
                }
                if (hint == null)
                    using (new UndoGuard(this, "CutBridge preview effect"))
                    {
                        int before = effects.Count;
                        string leftover = "it is still at index " + before + " of the chain. Remove it with remove_effect (index " + before + ", plugin '" + plugIn.Name + "').";
                        foreach (string preset in presets)
                        {
                            List<object> shots = new List<object>();
                            try
                            {
                            try
                            {
                                Effect fx = null;
                                Step("adding " + plugIn.Name, delegate { effects.AddEffect(plugIn); });
                                if (effects.Count != before + 1)
                                    throw new InvalidOperationException("VEGAS did not add " + plugIn.Name + " (the chain went from " + before + " to " + effects.Count + " effects).");
                                Step("reading the added effect", delegate { fx = effects[before]; });
                                if (fx.PlugIn == null || fx.PlugIn.UniqueID != plugIn.UniqueID)
                                    throw new InvalidOperationException("VEGAS did not store " + plugIn.Name + " at the end of the chain.");
                                ValidateParametersFor(fx, parsed, duration);
                                if (preset != null) Step("applying preset " + preset, delegate { fx.Preset = preset; });
                                ApplyParameters(fx, parsed);
                                vegas.UpdateUI();
                                foreach (double time in times)
                                {
                                    Dictionary<string, object> shot = Shoot(time, paths.Dequeue()); shots.Add(shot);
                                    if (!(bool)shot["exists"]) { hint = SnapshotHint(); break; }
                                }
                            }
                            finally { if (effects.Count == before + 1) try { effects.Remove(effects[before]); } catch (Exception) { } }
                            }
                            catch (Exception error)
                            {
                                // The failure is reported either way; it must also say when the effect could not be taken off.
                                if (effects.Count != before) throw new InvalidOperationException(error.Message + " The previewed " + plugIn.Name + " was not removed: " + leftover, error);
                                throw;
                            }
                            variants.Add(new Dictionary<string, object> { { "preset", preset }, { "shots", shots } });
                            if (hint != null) break;
                        }
                        if (effects.Count != before)
                            throw new InvalidOperationException("VEGAS did not remove the previewed " + plugIn.Name + ": " + leftover);
                    }
            }
            finally { try { vegas.Transport.CursorPosition = cursor; } catch (Exception) { } vegas.UpdateUI(); }
            receipt["plugin"] = plugIn.Name; receipt["reference"] = reference; receipt["variants"] = variants;
            receipt["timeline_unchanged"] = Revision() == revision;
            receipt["project_token"] = session.ProjectToken;
            if (hint != null) receipt["hint"] = hint;
            return receipt;
        }

        // Read-only checks before a render (plan 3.1). Problems are defects the render would show; warnings may be intended.
        // The rules are in OutputRules; this only reads what VEGAS reports. Findings are capped, the counts are not.
        private object Preflight(Dictionary<string, object> p)
        {
            Protocol.Keys(p, "renderer", "template");
            if (p.ContainsKey("renderer") != p.ContainsKey("template"))
                throw new ArgumentException("Supply both renderer and template together, or neither.");
            int templateWidth = 0, templateHeight = 0;
            if (p.ContainsKey("renderer"))
            {
                Renderer selectedRenderer;
                RenderTemplate selected = FindTemplate(Protocol.String(p, "renderer"), Protocol.String(p, "template"), out selectedRenderer);
                templateWidth = Convert.ToInt32(Read(() => selected.VideoWidth) ?? 0);
                templateHeight = Convert.ToInt32(Read(() => selected.VideoHeight) ?? 0);
            }
            Dictionary<string, object> result = PreflightCore(templateWidth, templateHeight);
            result["action"] = "preflight"; result["project_fps"] = project.Video.FrameRate;
            result["renderer"] = p.ContainsKey("renderer") ? p["renderer"] : null; result["template"] = p.ContainsKey("template") ? p["template"] : null;
            return result;
        }

        private Dictionary<string, object> PreflightCore(int templateWidth, int templateHeight)
        {
            double end = Seconds(project.Length), fps = project.Video.FrameRate, frame = fps > 0 ? 1 / fps : 0.04;
            int projectWidth = project.Video.Width, projectHeight = project.Video.Height;
            bool checkTemplateSize = templateWidth > 0 && templateHeight > 0 && (templateWidth != projectWidth || templateHeight != projectHeight);
            List<Dictionary<string, object>> found = new List<Dictionary<string, object>>();
            List<double[]> covered = new List<double[]>();
            List<KeyValuePair<int, double[]>> coveringByTrack = new List<KeyValuePair<int, double[]>>();
            List<KeyValuePair<int, List<double[]>>> multiplyTracks = new List<KeyValuePair<int, List<double[]>>>();
            bool trackMotionProblem = false;
            foreach (Track track in project.Tracks)
            {
                VideoTrack videoTrack = track as VideoTrack;
                bool visible = videoTrack != null && !videoTrack.IsAdjustmentTrack && !track.Mute && Convert.ToDouble(videoTrack.CompositeLevel) > 0;
                bool covers = visible && OutputRules.CoversBackdrop(videoTrack.CompositeMode.ToString());
                bool isMultiply = visible && videoTrack.CompositeMode == CompositeMode.Multiply;
                List<double[]> multiplySpans = isMultiply ? new List<double[]>() : null;
                bool hasVisibleEvent = false;
                foreach (TrackEvent ev in track.Events)
                {
                    Take take = ev.ActiveTake;
                    if (visible && !ev.Mute && take != null)
                    {
                        hasVisibleEvent = true;
                        double[] span = new double[] { Seconds(ev.Start), Seconds(ev.End) };
                        if (covers) { covered.Add(span); coveringByTrack.Add(new KeyValuePair<int, double[]>(track.Index, span)); }
                        if (isMultiply) multiplySpans.Add(span);
                    }
                    if (take == null || take.Media == null) continue;
                    Media media = take.Media;
                    bool generated = media.Generator != null, image = !generated && IsImage(media);
                    if (!generated && (!media.IsValid() || media.IsOffline()))
                    {
                        found.Add(Finding("problem", "media_offline", "Media offline: " + media.FilePath + ". The render shows nothing (or VEGAS's offline frame) for this event."
                            + (CloseMediaOnFocusLoss(vegas) == true ? " The preference 'Close media files when not the active application' is on: ask the user to turn on Keep media open." : ""), ev));
                        continue;
                    }
                    VideoEvent video = ev as VideoEvent;
                    if (!generated && !image && take.MediaStream != null)
                    {
                        Envelope ramp = null; string velocityError = null;
                        if (video != null) try { ramp = Velocity(video); } catch (Exception error) { velocityError = error.Message; }
                        if (velocityError != null)
                            found.Add(Finding("warning", "unreadable_velocity", OutputRules.UnreadableVelocityWarning(velocityError), ev));
                        else
                        {
                            string overrun = null;
                            if (ramp == null)
                                overrun = OutputRules.SourceOverrun(SourceOffset(ev), Seconds(ev.Length), ev.PlaybackRate, Seconds(take.MediaStream.Length), frame);
                            else
                            {
                                try
                                {
                                    double[] reach = RampReach(video, ramp);
                                    overrun = OutputRules.VelocityProblem(SourceOffset(ev), reach[0], reach[1], Seconds(take.MediaStream.Length), frame);
                                }
                                catch (Exception error)
                                {
                                    found.Add(Finding("warning", "unreadable_velocity", OutputRules.UnreadableVelocityWarning(error.Message), ev));
                                }
                            }
                            if (overrun != null) found.Add(Finding("problem", "source_overrun", overrun, ev));
                        }
                    }
                    if (video == null) continue;
                    List<double[]> neighbours = null; // only for an event with a fade transition: preflight runs for every export card
                    foreach (string side in new string[] { "in", "out" })
                    {
                        Fade fade = side == "in" ? ev.FadeIn : ev.FadeOut;
                        if (fade.Transition == null || fade.Length.Nanos <= 0) continue;
                        if (neighbours == null)
                        {
                            neighbours = new List<double[]>();
                            foreach (TrackEvent other in track.Events) if (other.EventID != ev.EventID) neighbours.Add(new double[] { Seconds(other.Start), Seconds(other.End) });
                        }
                        string overlap = OutputRules.TransitionOverlapWarning(side, Seconds(ev.Start), Seconds(ev.End), Seconds(fade.Length), neighbours);
                        if (overlap != null) found.Add(Finding("warning", "transition_without_overlap", overlap, ev));
                    }
                    VideoStream stream = take.MediaStream as VideoStream;
                    if (generated || image || stream == null) continue;
                    string blend = OutputRules.BlendedFramesWarning(ResampleName(video.ResampleMode), stream.FrameRate, fps, ev.PlaybackRate,
                        visible, ev.Mute);
                    if (blend != null) found.Add(Finding("warning", "blended_frames", blend, ev));
                    foreach (VideoMotionKeyframe key in video.VideoMotion.Keyframes)
                    {
                        if (Math.Abs(key.Rotation) > 0.0001) continue;
                        string box = OutputRules.ForeignSizeBox(key.TopLeft.X, key.TopLeft.Y, key.BottomRight.X - key.TopLeft.X, key.BottomRight.Y - key.TopLeft.Y,
                            stream.Width, stream.Height);
                        if (box == null) continue;
                        found.Add(Finding("warning", "foreign_size_box", box + " (keyframe at " + N(Seconds(key.Position)) + " s)", ev));
                        break;
                    }
                }
                if (isMultiply) multiplyTracks.Add(new KeyValuePair<int, List<double[]>>(track.Index, multiplySpans));
                if (checkTemplateSize && visible && hasVisibleEvent)
                {
                    bool hasMotionData = false;
                    List<double[]> motionKeys = new List<double[]>();
                    string motionError = null;
                    try
                    {
                        InUndoBlock(delegate
                        {
                            TrackMotion motion = videoTrack.TrackMotion;
                            hasMotionData = motion.HasMotionData;
                            foreach (TrackMotionKeyframe key in motion.MotionKeyframes)
                                motionKeys.Add(new double[] { key.PositionX, key.PositionY, key.Width, key.Height, key.RotationZ });
                            return true;
                        });
                    }
                    catch (Exception error) { motionError = error.Message; }
                    if (motionError != null)
                    {
                        Dictionary<string, object> item = Finding("warning", "unreadable_track_motion",
                            OutputRules.UnreadableTrackMotionWarning(projectWidth, projectHeight, templateWidth, templateHeight, motionError), null);
                        item["track_index"] = track.Index;
                        found.Add(item);
                    }
                    else if (OutputRules.HasCustomTrackMotion(hasMotionData, motionKeys, projectWidth, projectHeight))
                    {
                        string code, severity;
                        string message = OutputRules.TemplateSizeFinding(projectWidth, projectHeight, templateWidth, templateHeight, true, out code, out severity);
                        if (message != null)
                        {
                            Dictionary<string, object> item = Finding(severity, code, message, null);
                            item["track_index"] = track.Index;
                            found.Add(item);
                            trackMotionProblem = true;
                        }
                    }
                }
            }
            if (checkTemplateSize && !trackMotionProblem)
            {
                string code, severity;
                string message = OutputRules.TemplateSizeFinding(projectWidth, projectHeight, templateWidth, templateHeight, false, out code, out severity);
                if (message != null) found.Add(Finding(severity, code, message, null));
            }
            foreach (double[] gap in OutputRules.Gaps(covered, end, frame / 2))
            {
                Dictionary<string, object> item = Finding("problem", "gap", "No visible video from " + N(gap[0]) + " s to " + N(gap[1])
                    + " s: the render is black there. Close it with edit_event or add a clip.", null);
                item["start"] = gap[0]; item["end"] = gap[1]; found.Add(item);
            }
            foreach (KeyValuePair<int, List<double[]>> multiply in multiplyTracks)
            {
                List<double[]> lower = new List<double[]>();
                foreach (KeyValuePair<int, double[]> entry in coveringByTrack)
                    if (entry.Key > multiply.Key) lower.Add(entry.Value);
                foreach (double[] gap in OutputRules.MultiplyGaps(multiply.Value, lower, end, frame / 2))
                {
                    Dictionary<string, object> item = Finding("problem", "multiply_gap",
                        "Multiply track " + multiply.Key + " has no event from " + N(gap[0]) + " s to " + N(gap[1])
                        + " s over visible video below: VEGAS renders black there. Fill gaps on a Multiply track with white solids or mute it.", null);
                    item["track_index"] = multiply.Key; item["start"] = gap[0]; item["end"] = gap[1]; found.Add(item);
                }
            }
            foreach (string name in HeavyEffectsInProject())
                found.Add(Finding("warning", "heavy_effect", "'" + name + "' was measured far too slow above 1080p: the render may take hours or stall.", null));
            if (CloseMediaOnFocusLoss(vegas) == true)
                found.Add(Finding("warning", "close_media_preference", "VEGAS closes media files when it is not the active application: media can go offline and snapshots fail. Ask the user to turn on Keep media open.", null));
            int problems = 0;
            foreach (Dictionary<string, object> item in found) if ((string)item["severity"] == "problem") problems++;
            return new Dictionary<string, object>
            {
                { "ok", problems == 0 }, { "problems", problems }, { "warnings", found.Count - problems },
                { "findings", found.Count > 200 ? found.GetRange(0, 200) : found }, { "truncated", found.Count > 200 },
                { "duration", end }, { "project_token", session.ProjectToken }, { "revision", Revision() },
                { "limits", "Speed ramps are checked by sampling their velocity every 1/120 s (at most 20000 samples); audio is not checked." }
            };
        }

        private static Dictionary<string, object> Finding(string severity, string code, string message, TrackEvent ev)
        {
            Dictionary<string, object> item = new Dictionary<string, object> { { "severity", severity }, { "code", code }, { "message", message } };
            if (ev != null) { item["track_index"] = ev.Track.Index; item["event_id"] = Id(ev); item["start"] = Seconds(ev.Start); item["end"] = Seconds(ev.End); }
            return item;
        }

        // A summary of preflight for the approval card: counts and the first problem. A getter that throws must not block the card,
        // and reports honest null counts with the error so the card warns instead of looking clean.
        internal Dictionary<string, object> PreflightSummary(int templateWidth = 0, int templateHeight = 0)
        {
            Dictionary<string, object> result;
            try { result = PreflightCore(templateWidth, templateHeight); }
            catch (Exception error) { return OutputRules.PreflightSummaryError(error.Message); }
            string first = null;
            foreach (Dictionary<string, object> item in (List<Dictionary<string, object>>)result["findings"])
                if ((string)item["severity"] == "problem") { first = (string)item["message"]; break; }
            return new Dictionary<string, object> { { "problems", result["problems"] }, { "warnings", result["warnings"] }, { "first_problem", first } };
        }

        // Spread (max - min) of luma and an RGB fingerprint over a 32x18 grid of samples:
        // spread < 1 means one flat colour; the fingerprint detects non-flat frames repeated from an earlier batch.
        private static double? SampleFrame(string path, out string gridHash)
        {
            gridHash = null;
            try
            {
                using (System.Drawing.Bitmap image = new System.Drawing.Bitmap(path))
                {
                    double low = 255, high = 0;
                    System.Text.StringBuilder sample = new System.Text.StringBuilder(32 * 18 * 8);
                    sample.Append(image.Width).Append('x').Append(image.Height).Append('|');
                    for (int y = 0; y < 18; y++)
                        for (int x = 0; x < 32; x++)
                        {
                            System.Drawing.Color c = image.GetPixel((int)((x + 0.5) * image.Width / 32), (int)((y + 0.5) * image.Height / 18));
                            double luma = 0.2126 * c.R + 0.7152 * c.G + 0.0722 * c.B;
                            low = Math.Min(low, luma); high = Math.Max(high, luma);
                            sample.Append(c.R.ToString("x2")).Append(c.G.ToString("x2")).Append(c.B.ToString("x2"));
                        }
                    gridHash = Protocol.Fingerprint(sample.ToString());
                    return high - low;
                }
            }
            catch (Exception) { return null; }
        }

        // Opens a saved project instead of the open one. Probe 2026-10-22: ReadProject read a .veg in 267 ms without opening it,
        // and OpenProject opened it in 315 ms with no dialog from an unmodified project. Its media is checked first, because a
        // missing file makes VEGAS show its modal missing-media dialog. Unsaved changes are refused unless discard_changes, which
        // only the user can ask for (they are dropped by NewProject(false, false), measured without a prompt).
        private object OpenProject(Dictionary<string, object> p, DateTime expires)
        {
            Protocol.Keys(p, "path", "discard_changes");
            string path = Protocol.AbsolutePath(Protocol.String(p, "path"));
            if (!Path.GetExtension(path).Equals(".veg", StringComparison.OrdinalIgnoreCase)) throw new ArgumentException("open_project takes a .veg project.");
            if (!File.Exists(path)) throw new ArgumentException("Project file not found: " + path);
            if (OutputRules.SamePath(path, project.FilePath)) throw new ArgumentException("That project is already open. Nothing was changed.");
            bool discard = Protocol.Boolean(p, "discard_changes", false), modified = project.IsModified;
            if (modified && !discard)
                throw new ArgumentException("The open project has unsaved changes. Save it with save_project first, or pass discard_changes=true only if the user asked to throw them away. Nothing was changed.");
            Project source = null;
            Step("reading " + path, delegate { source = vegas.ReadProject(path); });
            if (source == null) throw new ArgumentException("VEGAS could not read the project: " + path);
            using (source)
            {
                List<string> unreadable = UnreadableMedia(source.Tracks);
                if (unreadable.Count > 0)
                    throw new ArgumentException("Media of that project is missing or unreadable; VEGAS would stop on its missing-media dialog. Relink it in VEGAS first. Nothing was changed: "
                        + string.Join(" | ", unreadable.GetRange(0, Math.Min(10, unreadable.Count)).ToArray()) + (unreadable.Count > 10 ? " | ..." : ""));
            }
            string previous = project.FilePath, token = session.ProjectToken;
            Protocol.EnsureFresh(expires);
            if (modified)
            {
                Step("dropping the unsaved changes", delegate { vegas.NewProject(false, false); });
                // From here the old project is gone: a command prepared for it must be refused even if opening fails.
                if (session.ProjectToken == token) session.ProjectChanged();
            }
            bool opened = false;
            string dropped = modified ? " The unsaved changes were already dropped: an empty project is open." : "";
            try { opened = vegas.OpenProject(path); }
            catch (Exception error) { throw new InvalidOperationException("VEGAS failed while opening " + path + ": " + error.Message + dropped, error); }
            if (!opened) throw new InvalidOperationException("VEGAS did not open " + path + " (OpenProject returned false)." + dropped);
            if (session.ProjectToken == token) session.ProjectChanged();
            Project fresh = vegas.Project;
            vegas.UpdateUI();
            int events = 0;
            foreach (Track track in fresh.Tracks) events += track.Events.Count;
            return new Dictionary<string, object>
            {
                { "opened", true }, { "previous_path", previous }, { "discarded_changes", modified }, { "path", fresh.FilePath },
                { "video", new Dictionary<string, object> { { "width", fresh.Video.Width }, { "height", fresh.Video.Height }, { "fps", fresh.Video.FrameRate } } },
                { "duration", Seconds(fresh.Length) }, { "track_count", fresh.Tracks.Count }, { "event_count", events },
                { "project_token", session.ProjectToken }, { "revision", new Actions(vegas, session).Revision() }
            };
        }

        // Puts another file under events, as a new take (Media.ReplaceWith failed with E_UNEXPECTED on a shared media). Probe
        // 2026-10-22: the added take became active and VEGAS rescaled the pan/crop box to the new source size (640,360-1920,1080
        // on 2560x1440 became 960,540-2880,1620 on 3840x2160), so the framing is kept; the take's offset started at 0, so it is
        // set; the old take was removed, and another event on the old media was left alone. All items are checked before any
        // change, and a failure takes every event back to its old take.
        private object ReplaceMedia(Dictionary<string, object> p, DateTime expires)
        {
            Protocol.Keys(p, "items");
            object[] raw = Protocol.Array(p, "items", 256);
            if (raw.Length == 0) throw new ArgumentException("items needs at least one {event_id, path}.");
            List<TrackEvent> events = new List<TrackEvent>(); List<MediaStream> streams = new List<MediaStream>(); List<double> offsets = new List<double>();
            foreach (object item in raw)
            {
                Dictionary<string, object> spec = Protocol.Object(item, "item"); Protocol.Keys(spec, "event_id", "path", "offset");
                TrackEvent ev = Event(new Dictionary<string, object> { { "event_id", Protocol.Required(spec, "event_id") } });
                if (ev.Locked) throw new ArgumentException("Event " + Id(ev) + " is locked. Nothing was changed.");
                if (events.Exists(delegate (TrackEvent seen) { return seen.EventID == ev.EventID; })) throw new ArgumentException("Event " + Id(ev) + " is listed twice. Nothing was changed.");
                string path = InputPath(Protocol.String(spec, "path"));
                Media media = OpenMedia(path);
                bool video = ev is VideoEvent;
                MediaStream stream = video ? (MediaStream)media.GetVideoStreamByIndex(0) : media.GetAudioStreamByIndex(0);
                if (stream == null) throw new ArgumentException(path + " has no " + (video ? "video" : "audio") + " stream for event " + Id(ev) + ". Nothing was changed.");
                double offset = spec.ContainsKey("offset") ? Protocol.Number(spec, "offset", 0, 2592000) : IsImage(media) ? 0 : SourceOffset(ev);
                ValidateSource(media, stream, offset, Seconds(ev.Length), ev.PlaybackRate);
                events.Add(ev); streams.Add(stream); offsets.Add(offset);
            }
            Protocol.EnsureFresh(expires);
            List<Take> olds = new List<Take>(), added = new List<Take>();
            List<int> takesBefore = new List<int>();
            List<List<VideoMotionBounds>> boxes = new List<List<VideoMotionBounds>>();
            List<object> results = new List<object>();
            List<string> kept = new List<string>();
            using (UndoGuard undo = new UndoGuard(this, "CutBridge replace media"))
            {
                try
                {
                    for (int i = 0; i < events.Count; i++)
                    {
                        TrackEvent ev = events[i]; Take old = ev.ActiveTake, take = null;
                        string boxBefore = ev is VideoEvent ? BoxText((VideoEvent)ev) : null;
                        olds.Add(old); takesBefore.Add(ev.Takes.Count); boxes.Add(Boxes(ev as VideoEvent));
                        Step("adding a take of " + streams[i].Parent.FilePath, delegate { take = ev.AddTake(streams[i]); });
                        added.Add(take);
                        if (!take.IsActive) Step("activating the new take", delegate { ev.ActiveTake = take; });
                        Step("setting the source offset", delegate { take.Offset = TakeOffset(offsets[i], ev.PlaybackRate); });
                        results.Add(new Dictionary<string, object>
                        {
                            { "event_id", Id(ev) }, { "old_path", old == null ? null : old.MediaPath }, { "path", take.MediaPath }, { "offset", SourceOffset(ev) },
                            { "box_before", boxBefore }, { "box_after", ev is VideoEvent ? BoxText((VideoEvent)ev) : null }
                        });
                    }
                }
                catch (Exception error)
                {
                    // Back to the old takes, newest first (including an event whose AddTake threw after adding a take).
                    List<string> rollbackErrors = new List<string>();
                    for (int i = olds.Count - 1; i >= 0; i--)
                    {
                        try { if (olds[i] != null) events[i].ActiveTake = olds[i]; }
                        catch (Exception rollbackError) { rollbackErrors.Add("event " + Id(events[i]) + " active take: " + rollbackError.Message); }
                        try
                        {
                            if (i < added.Count && added[i] != null) events[i].Takes.Remove(added[i]);
                            foreach (int extra in OutputRules.ExtraTakeIndices(takesBefore[i], events[i].Takes.Count))
                                events[i].Takes.RemoveAt(extra);
                        }
                        catch (Exception rollbackError) { rollbackErrors.Add("event " + Id(events[i]) + " remove take: " + rollbackError.Message); }
                        try { RestoreBoxes(events[i] as VideoEvent, boxes[i]); }
                        catch (Exception rollbackError) { rollbackErrors.Add("event " + Id(events[i]) + " pan/crop: " + rollbackError.Message); }
                    }
                    if (rollbackErrors.Count > 0)
                        throw new InvalidOperationException(OutputRules.RollbackFailureMessage(error.Message, rollbackErrors), error);
                    throw;
                }
                // Every event now plays its new take. An old take that cannot be removed stays as an inactive take: reported, not undone.
                for (int i = 0; i < events.Count; i++)
                    if (olds[i] != null)
                        try { events[i].Takes.Remove(olds[i]); }
                        catch (Exception error) { kept.Add(Id(events[i]) + ": " + error.Message); }
                undo.Commit();
            }
            Refresh();
            return new Dictionary<string, object>
            {
                { "replaced", results }, { "old_takes_kept", kept },
                { "note", "Pan/crop boxes are in source pixels: VEGAS rescaled them to the new size (box_before, box_after)." }
            };
        }

        private static List<VideoMotionBounds> Boxes(VideoEvent ev)
        {
            List<VideoMotionBounds> list = new List<VideoMotionBounds>();
            if (ev != null) foreach (VideoMotionKeyframe key in ev.VideoMotion.Keyframes) list.Add(key.Bounds);
            return list;
        }

        private static void RestoreBoxes(VideoEvent ev, List<VideoMotionBounds> saved)
        {
            if (ev == null || saved.Count != ev.VideoMotion.Keyframes.Count) return;
            for (int k = 0; k < saved.Count; k++) ev.VideoMotion.Keyframes[k].Bounds = saved[k];
        }

        private static Envelope Velocity(VideoEvent ev) { return ev.Envelopes.FindByType(EnvelopeType.Velocity); }

        private static List<object> VelocityInfo(VideoEvent ev)
        {
            Envelope velocity = null;
            try { velocity = Velocity(ev); } catch (Exception) { return null; }
            if (velocity == null) return null;
            List<object> points = new List<object>();
            foreach (EnvelopePoint point in velocity.Points)
                points.Add(new Dictionary<string, object> { { "time", Seconds(point.X) }, { "speed", point.Y }, { "curve", point.Curve.ToString().ToLowerInvariant() } });
            return points;
        }

        // Source seconds a ramp reaches, relative to the event's source offset (VelocityReach on samples of VEGAS's own curve).
        private static double[] RampReach(VideoEvent ev, Envelope velocity)
        {
            // Every 1/120 s, at most 20000 samples (a long event is sampled more coarsely), always ending exactly at the event end.
            double length = Seconds(ev.Length);
            if (length <= 0) return new double[] { 0, 0, 0 };
            int count = (int)Math.Min(20000, Math.Ceiling(length * 120));
            double step = length / count;
            List<double> samples = new List<double>();
            for (int i = 0; i <= count; i++) samples.Add(velocity.ValueAt(Time(i * step)));
            return OutputRules.VelocityReach(samples, step);
        }

        // A speed ramp on a video event: velocity points {time, speed, curve?} (speed 1 = normal, 0.25 = slow, 2 = fast, -1 = reverse;
        // VEGAS's range -1..10). Probe 2026-10-22: a new envelope holds one point (0 s, 1, smooth), points are added and read back,
        // and the source position follows the integral of the speed. The event keeps its length; the ramp must stay inside the
        // source, checked on VEGAS's own curve after it is set, and undone otherwise. Events with a playback rate other than 1 are
        // refused: how VEGAS combines the two was not measured.
        private object SetEventVelocity(Dictionary<string, object> p, DateTime expires)
        {
            Protocol.Keys(p, "event_id", "track_index", "event_index", "points", "replace");
            VideoEvent ev = Event(p) as VideoEvent;
            if (ev == null) throw new ArgumentException("Selected event is not a video event.");
            if (ev.Locked) throw new ArgumentException("Selected event is locked.");
            string rateProblem = VelocityStep.RateProblem(ev.PlaybackRate);
            if (rateProblem != null) throw new ArgumentException(rateProblem);
            Take take = ev.ActiveTake;
            if (take == null || take.MediaStream == null || IsImage(take.Media)) throw new ArgumentException(VelocityStep.NeedsVideoFile);
            VelocityStep step = VelocityStep.Parse(p, Seconds(ev.Length));
            List<double[]> points = step.Points;
            List<CurveType> curves = step.Curves.ConvertAll(delegate (string name) { return Curves[name]; });
            Envelope existing = Velocity(ev);
            if (existing != null && !step.Replace) throw new ArgumentException(VelocityStep.NeedsReplace);
            List<double[]> saved = new List<double[]>(); List<CurveType> savedCurves = new List<CurveType>();
            if (existing != null) foreach (EnvelopePoint point in existing.Points) { saved.Add(new double[] { Seconds(point.X), point.Y }); savedCurves.Add(point.Curve); }
            Protocol.EnsureFresh(expires);
            double[] reach;
            using (UndoGuard undo = new UndoGuard(this, "CutBridge speed ramp"))
            {
                Envelope velocity = existing;
                try
                {
                    if (velocity == null) { velocity = new Envelope(EnvelopeType.Velocity); Step("adding the velocity envelope", delegate { ev.Envelopes.Add(velocity); }); }
                    WritePoints(velocity, points, curves);
                    reach = RampReach(ev, velocity);
                    string problem = OutputRules.VelocityProblem(SourceOffset(ev), reach[0], reach[1], Seconds(take.MediaStream.Length), 0.5 / project.Video.FrameRate);
                    if (problem != null) throw new ArgumentException(problem + " Nothing was changed.");
                }
                catch (Exception)
                {
                    try { if (existing == null) ev.Envelopes.Remove(velocity); else WritePoints(existing, saved, savedCurves); } catch (Exception) { }
                    throw;
                }
                undo.Commit();
            }
            Refresh();
            Dictionary<string, object> receipt = EventReceipt(ev);
            receipt["velocity"] = VelocityInfo(ev);
            receipt["source_start"] = SourceOffset(ev); receipt["source_end"] = Math.Round(SourceOffset(ev) + reach[2], 4);
            receipt["source_seconds_used"] = Math.Round(reach[2], 4);
            if (ev.IsGrouped) receipt["warnings"] = new List<string> { "The ramp changes the picture only: grouped audio keeps its own speed and drifts out of sync. Mute it or replace it with music." };
            return receipt;
        }

        // Replaces every point of a velocity envelope: VEGAS keeps the point at 0 s, so it is rewritten, and the others are added.
        private static void WritePoints(Envelope velocity, IList<double[]> points, IList<CurveType> curves)
        {
            for (int i = velocity.Points.Count - 1; i > 0; i--) velocity.Points.RemoveAt(i);
            velocity.Points[0].Y = points[0][1]; velocity.Points[0].Curve = curves[0];
            for (int i = 1; i < points.Count; i++) velocity.Points.Add(new EnvelopePoint(Time(points[i][0]), points[i][1], curves[i]));
        }

        private static readonly Dictionary<string, CompositeMode> CompositeModes = new Dictionary<string, CompositeMode>
        {
            { "normal", CompositeMode.SrcAlpha }, { "add", CompositeMode.Add }, { "subtract", CompositeMode.Subtract }, { "multiply", CompositeMode.Multiply },
            { "screen", CompositeMode.Screen }, { "overlay", CompositeMode.Overlay }, { "hard_light", CompositeMode.HardLight }, { "dodge", CompositeMode.Dodge },
            { "burn", CompositeMode.Burn }, { "darken", CompositeMode.Darken }, { "lighten", CompositeMode.Lighten }, { "difference", CompositeMode.Difference },
            { "cut", CompositeMode.Cut }
        };

        private List<object> TrackMotionInfo(VideoTrack track)
        {
            List<object> keys = new List<object>();
            try
            {
                InUndoBlock(delegate
                {
                    foreach (TrackMotionKeyframe key in track.TrackMotion.MotionKeyframes)
                        keys.Add(new Dictionary<string, object>
                        {
                            { "time", Seconds(key.Position) }, { "x", key.PositionX }, { "y", key.PositionY }, { "width", key.Width }, { "height", key.Height },
                            { "type", key.Type.ToString().ToLowerInvariant() }
                        });
                    return true;
                });
            }
            catch (Exception) { return null; }
            return keys;
        }

        // Track motion (picture in picture) and compositing of a video track. Probe 2026-10-22: the default keyframe is the full
        // project frame (x 0, y 0, 1920x1080 in a 1920x1080 project); x and y are project pixels from the centre, y up; a third of the
        // size at x 500, y 250 drew a picture in the top right. Composite mode and level were set and read back.
        private object SetTrackMotion(Dictionary<string, object> p, DateTime expires)
        {
            Protocol.Keys(p, "track_index", "keyframes", "replace", "composite_mode", "composite_level");
            int index = Protocol.Integer(p, "track_index", 0, 100000, -1);
            VideoTrack track = index >= 0 && index < project.Tracks.Count ? project.Tracks[index] as VideoTrack : null;
            if (track == null) throw new ArgumentException("track_index must be a video track (absolute index from get_project).");
            if (track.IsAdjustmentTrack && p.ContainsKey("keyframes")) throw new ArgumentException("An adjustment track has no picture to move.");
            string modeName = StepRules.Choice(p, "composite_mode", OutputRules.CompositeNames, null, "composite_mode must be one of: " + String.Join(", ", OutputRules.CompositeNames) + ".");
            CompositeMode mode = modeName == null ? track.CompositeMode : CompositeModes[modeName];
            double level = p.ContainsKey("composite_level") ? Protocol.Number(p, "composite_level", 0, 1) : track.CompositeLevel;
            BoxStep step = BoxStep.Parse(p, 64, Seconds(project.Length));
            List<double[]> keys = step.Keys;
            List<VideoKeyframeType> types = step.Interpolations.ConvertAll(delegate (string name) { return Interpolations[name]; });
            if (keys.Count == 0 && !p.ContainsKey("composite_mode") && !p.ContainsKey("composite_level"))
                throw new ArgumentException("Supply keyframes, composite_mode and/or composite_level.");
            Protocol.EnsureFresh(expires);
            using (UndoGuard undo = new UndoGuard(this, "CutBridge track motion"))
            {
                // Inside the guard: TrackMotion needs an open undo block (see InUndoBlock). A refusal here changes nothing.
                TrackMotion motion = null; TrackMotionKeyframeList existing = null; bool hasMotion = false;
                Step("reading the track motion", delegate { motion = track.TrackMotion; existing = motion.MotionKeyframes; hasMotion = existing.Count > 1 || motion.HasMotionData; });
                if (keys.Count > 0 && hasMotion && !step.Replace)
                    throw new ArgumentException("The track already has track motion; pass replace=true to replace it.");
                if (keys.Count > 0)
                {
                    Step("removing earlier keyframes", delegate { for (int i = existing.Count - 1; i > 0; i--) existing.RemoveAt(i); });
                    for (int i = 0; i < keys.Count; i++)
                    {
                        int at = i; TrackMotionKeyframe key = null;
                        Step("placing keyframe " + i, delegate { key = at == 0 ? existing[0] : motion.InsertMotionKeyframe(Time(keys[at][0])); });
                        Step("setting keyframe " + i, delegate
                        {
                            key.PositionX = keys[at][1]; key.PositionY = keys[at][2]; key.Width = keys[at][3]; key.Height = keys[at][4]; key.Type = types[at];
                        });
                    }
                }
                if (p.ContainsKey("composite_mode")) Step("setting the composite mode", delegate { track.CompositeMode = mode; });
                if (p.ContainsKey("composite_level")) Step("setting the composite level", delegate { track.CompositeLevel = (float)level; });
                undo.Commit();
            }
            Refresh();
            return new Dictionary<string, object>
            {
                { "track_index", index }, { "track_motion", TrackMotionInfo(track) }, { "composite_mode", track.CompositeMode.ToString() },
                { "composite_level", track.CompositeLevel }, { "project_size", new int[] { project.Video.Width, project.Video.Height } },
                { "units", "x and y in project pixels from the centre, y up; width and height in project pixels (the full frame is the project size)" }
            };
        }

        // An adjustment track: its effects (add_effect with track_index) apply to every track below it. Probe 2026-10-22: VEGAS put
        // it at index 0, and Brightness and Contrast "Very Bright" on it raised the picture below from luma 80 to 143.
        private object AddAdjustmentTrack(Dictionary<string, object> p, DateTime expires)
        {
            Protocol.Keys(p, "name", "index");
            string name = p.ContainsKey("name") ? Protocol.String(p, "name") : "CutBridge Adjustment";
            int? insertAt = p.ContainsKey("index") ? (int?)Protocol.Integer(p, "index", 0, 100000, 0) : null;
            if (insertAt.HasValue)
            {
                string insertProblem = OutputRules.TrackInsertProblem(insertAt.Value, project.Tracks.Count);
                if (insertProblem != null) throw new ArgumentException(insertProblem);
            }
            Protocol.EnsureFresh(expires);
            VideoTrack track = null;
            using (UndoGuard undo = new UndoGuard(this, "CutBridge adjustment track"))
            {
                if (insertAt.HasValue)
                    Step("inserting the adjustment track", delegate { track = new VideoAdjustmentTrack(project, insertAt.Value, name); project.Tracks.Add(track); });
                else
                {
                    Step("adding the adjustment track", delegate { track = project.AddVideoAdjustmentTrack(); });
                    Step("naming it", delegate { track.Name = name; });
                }
                undo.Commit();
            }
            Refresh();
            return new Dictionary<string, object>
            {
                { "track_index", track.Index }, { "adjustment", track.IsAdjustmentTrack }, { "name", track.Name },
                { "note", "Track indices below it moved down by one: read get_project again before targeting tracks by index." }
            };
        }

        private static readonly Dictionary<string, MarkerCommandType> CaptionKinds = new Dictionary<string, MarkerCommandType>
        {
            { "cea608", MarkerCommandType.CEA608CC1 }, { "windows_media", MarkerCommandType.WMClosedCaption }, { "text", MarkerCommandType.Text }
        };

        private static string CaptionKind(MarkerCommandType type)
        {
            foreach (KeyValuePair<string, MarkerCommandType> item in CaptionKinds) if (item.Value.ToString() == type.ToString()) return item.Key;
            return type.ToString();
        }

        // Closed captions as VEGAS command markers (probe 2026-10-22: CEA-608 CC1 and Windows Media caption markers were added and
        // read back). They travel in formats that carry captions; they are not drawn into the picture (use add_generated for that).
        private object SetCaptions(Dictionary<string, object> p, DateTime expires)
        {
            CaptionStep step = CaptionStep.Parse(p);
            // A marker not yet in the project throws "Invalid marker." on any read (measured), so its time is kept beside it.
            List<CommandMarker> markers = new List<CommandMarker>(); List<double> times = step.Times;
            for (int i = 0; i < times.Count; i++) markers.Add(new CommandMarker(Time(times[i]), CaptionKinds[step.Kinds[i]], step.Texts[i]));
            Protocol.EnsureFresh(expires);
            using (UndoGuard undo = new UndoGuard(this, "CutBridge captions"))
            {
                if (step.Replace) Step("clearing the command markers", delegate { project.CommandMarkers.Clear(); });
                for (int i = 0; i < markers.Count; i++) { CommandMarker added = markers[i]; Step("adding a caption at " + N(times[i]) + " s", delegate { project.CommandMarkers.Add(added); }); }
                undo.Commit();
            }
            Refresh();
            return MarkersInfo(true);
        }

        // Proxies for smoother preview, built by VEGAS in the background next to each source (probe 2026-10-22: GenerateVideoProxy
        // returned in 19 ms and <file>.sfvp0 grew to 3.9 MB afterwards). Renders still read the original files. The timeline is not
        // changed; only media already in the project are accepted.
        private object GenerateProxies(Dictionary<string, object> p, DateTime expires)
        {
            Protocol.Keys(p, "paths");
            List<Media> medias = new List<Media>();
            foreach (object raw in Protocol.Array(p, "paths", 64))
            {
                string path = Protocol.AbsolutePath(raw as string);
                Media media = project.MediaPool.Find(path);
                if (media == null) throw new ArgumentException("Not in the project's media: " + path + ". Nothing was started.");
                if (!media.HasVideo() || IsImage(media)) throw new ArgumentException("Proxies are for video files: " + path + ". Nothing was started.");
                medias.Add(media);
            }
            if (medias.Count == 0) throw new ArgumentException("paths needs at least one video file of the project.");
            Protocol.EnsureFresh(expires);
            List<object> started = new List<object>();
            try
            {
                foreach (Media media in medias)
                {
                    Media target = media;
                    Step("starting the proxy of " + target.FilePath, delegate { target.GenerateVideoProxy(); });
                    string proxy = target.FilePath + ".sfvp0";
                    started.Add(new Dictionary<string, object> { { "path", target.FilePath }, { "proxy", proxy }, { "exists", File.Exists(proxy) } });
                }
            }
            catch (Exception error)
            {
                if (started.Count > 0)
                    throw new ActionFailureException(
                        OutputRules.PartialProgressMessage(error.Message, started.Count, "proxy was already started", "proxies were already started", "started"),
                        new Dictionary<string, object> { { "started", started } }, error);
                throw;
            }
            return new Dictionary<string, object>
            {
                { "started", started }, { "project_token", session.ProjectToken },
                { "note", "VEGAS builds proxies in the background next to each file (.sfvp0); preview uses them, renders do not." }
            };
        }

        private static string BoxText(VideoEvent ev)
        {
            if (ev.VideoMotion.Keyframes.Count == 0) return null;
            VideoMotionKeyframe key = ev.VideoMotion.Keyframes[0];
            return OutputRules.N(key.TopLeft.X) + "," + OutputRules.N(key.TopLeft.Y) + " to " + OutputRules.N(key.BottomRight.X) + "," + OutputRules.N(key.BottomRight.Y);
        }

        // A new empty project without a dialog (measured: NewProject(false, false) opened none and took 107 ms). Unsaved changes
        // are refused unless the caller passes discard_changes, which only the user can ask for. The new project has VEGAS's
        // defaults (1920x1080 at 29.97 in the probe): set_project afterwards.
        private object NewProject(Dictionary<string, object> p, DateTime expires)
        {
            Protocol.Keys(p, "discard_changes");
            bool discard = Protocol.Boolean(p, "discard_changes", false);
            bool modified = project.IsModified;
            if (modified && !discard)
                throw new ArgumentException("The open project has unsaved changes. Save it with save_project first, or pass discard_changes=true only if the user asked to throw them away. Nothing was changed.");
            string previous = project.FilePath, token = session.ProjectToken;
            Protocol.EnsureFresh(expires);
            object created = null;
            Step("creating a new project", delegate { created = vegas.NewProject(false, false); });
            // The ProjectClosed/ProjectOpened handlers renew the token; if VEGAS raised neither, renew it here so a command
            // prepared for the old project is refused.
            if (session.ProjectToken == token) session.ProjectChanged();
            Project fresh = vegas.Project;
            vegas.UpdateUI();
            return new Dictionary<string, object>
            {
                { "created", created }, { "previous_path", previous }, { "discarded_changes", modified },
                { "path", fresh.FilePath }, { "video", new Dictionary<string, object> { { "width", fresh.Video.Width }, { "height", fresh.Video.Height }, { "fps", fresh.Video.FrameRate } } },
                { "track_count", fresh.Tracks.Count }, { "project_token", session.ProjectToken }, { "revision", new Actions(vegas, session).Revision() }
            };
        }

        private object SplitEvent(Dictionary<string, object> p, DateTime expires)
        {
            Protocol.Keys(p, "event_id", "track_index", "event_index", "position");
            TrackEvent ev = Event(p);
            if (ev.Locked) throw new ArgumentException("Selected event is locked.");
            double position = Protocol.Number(p, "position", 0, 2592000);
            string problem = StepRules.SplitProblem(position, Seconds(ev.Start), Seconds(ev.Length));
            if (problem != null) throw new ArgumentException(problem);
            double offset = position - Seconds(ev.Start);
            Protocol.EnsureFresh(expires);
            TrackEvent right;
            using (UndoGuard undo = new UndoGuard(this, "CutBridge split event")) { right = ev.Split(Time(offset)); Produce(right); undo.Commit(); }
            Refresh();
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
            Refresh(); receipt["deleted"] = true; return receipt;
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
                    foreach (string source in session.MergedSources)
                        if (OutputRules.SamePath(source, candidate)) return true;
                    return false;
                }, project.FilePath) ?? OutputRules.ReadOnlyProblem(path);
            if (problem != null) throw new ArgumentException(problem);
            return path;
        }

        private object SaveProject(Dictionary<string, object> p, DateTime expires)
        {
            Protocol.Keys(p, "path", "overwrite"); Protocol.Boolean(p, "overwrite", false);
            string path = OutputPath(p, true); Protocol.EnsureFresh(expires);
            // Another project's file with protected ranges: overwriting it removes what the person asked to keep, whatever this project holds.
            if (File.Exists(path) && (String.IsNullOrEmpty(project.FilePath) || !OutputRules.SamePath(project.FilePath, path)))
            {
                ProtectionBinding there = ProtectionStore.Load(session.Home, path);
                if (there.State != ProtectionBinding.None)
                    throw new ArgumentException("The project saved at " + path + " has protected ranges (" + there.Detail + "): it is not overwritten. Save under another name, or open that project and release its protection with the user's agreement. Nothing was changed.");
            }
            if (!project.SaveProject(path) || !File.Exists(path)) throw new IOException("VEGAS did not save the project.");
            return new { path = path };
        }

        private RenderTemplate FindTemplate(string rendererName, string templateName, out Renderer selectedRenderer)
        {
            selectedRenderer = null;
            foreach (Renderer renderer in vegas.Renderers)
            {
                if (renderer.Name != rendererName) continue;
                foreach (RenderTemplate template in renderer.Templates)
                    if (template.Name == templateName && template.IsValid()) { selectedRenderer = renderer; return template; }
            }
            throw new ArgumentException("Exact installed renderer/template not found; call list_renderers.");
        }

        // What the approval card shows before a render starts (Bridge holds the request until the user answers). It
        // validates like Execute and Render (guards, template, region, extension), so a request that would be refused is
        // refused before anyone is asked. Nothing is written; the request's own dictionary is left as it is.
        internal Dictionary<string, object> RenderSummary(Dictionary<string, object> request)
        {
            Dictionary<string, object> p = new Dictionary<string, object>(request);
            string token = Protocol.TakeOptional(p, "project_token"), expected = Protocol.TakeOptional(p, "expected_revision");
            if (token != null && token != session.ProjectToken)
                throw new ArgumentException("The open project changed since this command was prepared (project_token mismatch). Nothing was changed; inspect get_project again.");
            if (expected != null && expected != Revision())
                throw new ArgumentException("The timeline changed since expected_revision. Nothing was changed; inspect get_project again.");
            Protocol.Keys(p, "path", "renderer", "template", "start", "duration", "overwrite");
            string path = OutputPath(p, false);
            string templateName = Protocol.String(p, "template");
            Renderer renderer;
            RenderTemplate template = FindTemplate(Protocol.String(p, "renderer"), templateName, out renderer);
            bool extensionMatches = false;
            foreach (string allowed in template.FileExtensions ?? renderer.FileExtensions)
                if (String.Equals(Path.GetExtension(path), "." + allowed.TrimStart('*', '.'), StringComparison.OrdinalIgnoreCase)) extensionMatches = true;
            if (!extensionMatches) throw new ArgumentException("Output extension does not match the selected render template.");
            double start = Protocol.Seconds(p, "start", 0), projectDuration = Seconds(project.Length);
            double duration = Protocol.Seconds(p, "duration", projectDuration - start);
            if (duration <= 0 || start + duration > projectDuration + 0.000001)
                throw new ArgumentException("Render region must be positive and inside the project duration.");
            // The requested region is kept for Bridge to pin (Render snaps it again the same way); the card shows the snapped one.
            double requestedStart = start, requestedDuration = duration;
            double[] region = OutputRules.FrameRegion(start, duration, project.Video.FrameRate, projectDuration);
            start = region[0]; duration = region[1];
            int width = Convert.ToInt32(Read(() => template.VideoWidth) ?? 0), height = Convert.ToInt32(Read(() => template.VideoHeight) ?? 0);
            double fps = Convert.ToDouble(Read(() => template.VideoFrameRate) ?? 0.0);
            long total = Convert.ToInt64(Read(() => template.TotalBitrate) ?? 0L);
            if (total <= 0) total = Convert.ToInt64(Read(() => template.VideoBitrate) ?? 0L) + Convert.ToInt64(Read(() => template.AudioBitrate) ?? 0L);
            long? free = null;
            try { free = new DriveInfo(Path.GetPathRoot(path)).AvailableFreeSpace; } catch (Exception) { }
            string encoder = OutputRules.UsesGpu(templateName) ? "gpu" : "cpu";
            return new Dictionary<string, object>
            {
                { "path", path }, { "file_name", Path.GetFileName(path) }, { "renderer", renderer.Name }, { "template", templateName },
                { "width", width }, { "height", height }, { "fps", Math.Round(fps, 3) }, { "resolution", OutputRules.ResolutionLabel(width, height) },
                { "encoder", encoder }, { "encoder_preference", session.EncoderPreference }, { "matches_preference", encoder == session.EncoderPreference },
                { "bitrate_bps", total > 0 ? (object)total : null }, { "bitrate_level", OutputRules.BitrateLevel(total, width, height, fps) },
                { "start", Math.Round(start, 6) }, { "duration", Math.Round(duration, 6) },
                { "requested_start", requestedStart }, { "requested_duration", requestedDuration },
                { "estimated_bytes", OutputRules.EstimateRenderBytes(total, duration, encoder == "gpu") }, { "free_bytes", free },
                { "heavy_effects", HeavyEffectsInProject() }, { "preflight", PreflightSummary(width, height) },
                { "replaces_existing", File.Exists(path) }
            };
        }

        // Plug-ins in the project that were measured far too slow at this size, for the approval card.
        private List<string> HeavyEffectsInProject()
        {
            HashSet<string> found = new HashSet<string>();
            int height = project.Video.Height;
            foreach (Track track in project.Tracks)
            {
                if (!track.IsVideo()) continue;
                foreach (Effect fx in track.Effects) if (fx.PlugIn != null && OutputRules.HeavyEffect(fx.PlugIn.Name, height) != null) found.Add(fx.PlugIn.Name);
                foreach (TrackEvent ev in track.Events)
                {
                    VideoEvent video = ev as VideoEvent;
                    if (video == null) continue;
                    foreach (Effect fx in video.Effects) if (fx.PlugIn != null && OutputRules.HeavyEffect(fx.PlugIn.Name, height) != null) found.Add(fx.PlugIn.Name);
                }
            }
            List<string> names = new List<string>(found); names.Sort(StringComparer.Ordinal);
            return names;
        }

        private object Render(Dictionary<string, object> p, DateTime expires)
        {
            Protocol.Keys(p, "path", "renderer", "template", "start", "duration", "overwrite");
            bool overwrite = Protocol.Boolean(p, "overwrite", false);
            string path = OutputPath(p, false);
            string rendererName = Protocol.String(p, "renderer"), templateName = Protocol.String(p, "template");
            Renderer selectedRenderer;
            RenderTemplate selected = FindTemplate(rendererName, templateName, out selectedRenderer);
            double start = Protocol.Seconds(p, "start", 0), projectDuration = Seconds(project.Length);
            double duration = Protocol.Seconds(p, "duration", projectDuration - start);
            if (duration <= 0 || start + duration > projectDuration + 0.000001)
                throw new ArgumentException("Render region must be positive and inside the project duration.");
            bool extensionMatches = false;
            string extension = Path.GetExtension(path);
            foreach (string allowed in selected.FileExtensions ?? selectedRenderer.FileExtensions)
                if (String.Equals(extension, "." + allowed.TrimStart('*', '.'), StringComparison.OrdinalIgnoreCase)) extensionMatches = true;
            if (!extensionMatches) throw new ArgumentException("Output extension does not match the selected render template.");
            double[] region = OutputRules.FrameRegion(start, duration, project.Video.FrameRate, projectDuration);
            // Only a moved start is worth a warning: most durations are not a whole number of frames at 29.97 fps.
            bool snapped = Math.Abs(region[0] - start) > 0.000001;
            string requested = OutputRules.N(start) + " s for " + OutputRules.N(duration) + " s";
            start = region[0]; duration = region[1];
            List<string> warnings = RenderWarnings(selected, start, duration);
            if (snapped) warnings.Add("Region snapped to the project frame grid: " + OutputRules.N(start) + " s for " + OutputRules.N(duration)
                + " s (requested " + requested + "); an off-grid start renders an extra leading frame.");
            string gpuNote = OutputRules.GpuNote(rendererName, templateName);
            if (gpuNote != null) warnings.Add(gpuNote);
            string preferenceNote = OutputRules.PreferenceNote(session.EncoderPreference, templateName);
            if (preferenceNote != null) warnings.Add(preferenceNote);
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
            session.RenderRunning = true;
            Stopwatch renderClock = Stopwatch.StartNew();
            try { status = project.Render(args); }
            catch (Exception)
            {
                if (File.Exists(temp)) Protocol.DeleteQuietly(temp); // only temporary files; the final path was never touched
                foreach (string sidecar in OutputRules.RenderSidecars(temp)) Protocol.DeleteQuietly(sidecar);
                throw;
            }
            finally { session.RenderRunning = false; renderClock.Stop(); }
            double elapsed = renderClock.Elapsed.TotalSeconds;
            bool tempExists = File.Exists(temp);
            // Measured 2026-10-22: MAGIX HEVC reported Complete after 1 s with a 0-byte file; an empty output is a failure.
            bool empty = tempExists && new FileInfo(temp).Length == 0;
            // Measured 2026-10-23: the "Default Template" of AVC (H.264) reported Complete with an mp4 that has no moov atom.
            string unreadable = tempExists && !empty && status == RenderStatus.Complete ? OutputRules.ContainerProblem(temp, extension) : null;
            if (status != RenderStatus.Complete || !tempExists || empty || unreadable != null)
            {
                bool removed = !tempExists || Protocol.DeleteQuietly(temp);
                foreach (string sidecar in OutputRules.RenderSidecars(temp)) Protocol.DeleteQuietly(sidecar);
                string message = OutputRules.RenderFailureMessage(empty ? "Complete with an empty (0-byte) file" : unreadable != null ? "Complete with an unreadable file (" + unreadable + ")" : status.ToString(),
                    status == RenderStatus.Canceled, tempExists, removed, path, temp, existed);
                throw new IOException(message);
            }
            // The validated overwrite policy reaches the final write: a file created during the render is never replaced without it.
            bool replaced;
            string moveError = OutputRules.Promote(temp, path, 41, overwrite, out replaced);
            if (moveError != null)
                throw new IOException("VEGAS finished the render but it could not be moved onto " + path + " (" + moveError + "). The finished render is kept at " + temp
                    + (File.Exists(path) ? "; the file at " + path + " was not replaced." : "."));
            foreach (string sidecar in OutputRules.RenderSidecars(temp))
            {
                string target = OutputRules.SidecarFinalPath(sidecar, temp, path);
                bool sideReplaced;      // replaced in one step: a file that was there is never deleted before the new one has its name
                string sideError = OutputRules.Promote(sidecar, target, 5, overwrite, out sideReplaced);
                if (sideError != null) warnings.Add("The template's side file " + sidecar + " could not be renamed to " + target + ": " + sideError);
            }
            return new Dictionary<string, object>
            {
                { "action", "render" }, { "renderer", rendererName }, { "project_fps", project.Video.FrameRate }, { "file", FileIdentity(path) },
                { "path", path }, { "status", status.ToString() }, { "start", Math.Round(start, 6) }, { "duration", Math.Round(duration, 6) },
                { "template", TemplateInfo(selected) }, { "warnings", warnings }, { "replaced_existing", replaced },
                { "elapsed_seconds", Math.Round(elapsed, 2) }, { "realtime_factor", OutputRules.RealtimeFactor(duration, elapsed) }
            };
        }

        // Size and date of the finished file, as Python's os.stat gives them (nanoseconds since 1970, a decimal string): a later audit
        // can tell this export from another one that took its name.
        private static object FileIdentity(string path)
        {
            try
            {
                FileInfo file = new FileInfo(path);
                return new Dictionary<string, object> { { "bytes", file.Length },
                    { "modified_ns", ((file.LastWriteTimeUtc.Ticks - 621355968000000000L) * 100L).ToString(System.Globalization.CultureInfo.InvariantCulture) } };
            }
            catch (IOException) { return null; }
            catch (UnauthorizedAccessException) { return null; }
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
                { "fps", Read(() => template.VideoFrameRate) }, { "video_codec", Read(() => template.VideoCodec) },
                { "total_bitrate", Read(() => template.TotalBitrate) }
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
                    // Generated media (Titles & Text, Solid Color) report 1000 fps (measured 2026-10-22): not a source rate.
                    if (stream == null || ev.PlaybackRate <= 0 || IsImage(ev.ActiveTake.Media) || ev.ActiveTake.Media.Generator != null) continue;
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
