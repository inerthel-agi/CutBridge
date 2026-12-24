using System;
using System.Collections.Generic;
using System.Globalization;

namespace CutBridge.VegasConnector
{
    // The forecast of a vegas_batch (action preview_batch): the steps are run on a copy of the timeline held in plain values, by the
    // same parameter checks (StepRules) and planners (RipplePlanner, OutputRules) as the edit. No VEGAS type appears in this file: what
    // must be read from VEGAS comes through PreviewFacts, which only reads. Nothing here can change a project.
    //
    // Native behaviour the forecast reproduces, measured in VEGAS 23 build 302 on 2026-12-23 (docs/vegas-api-notes.md):
    // - Project.Length is the latest of the events' ends, the markers, the regions' ends and the caption markers.
    // - With automatic crossfades on, an event's fade-in reads as its overlap with the event before it on the track, whatever was
    //   written; its own fade-in comes back when they part. An event that lies inside another gets none.
    // - A split keeps the left part's fade-in and the right part's fade-out; the new edges have no fade, or VEGAS's quick fade (10 ms by
    //   default) on audio. Both parts keep the group, the effects, both transitions, the mute and the name.
    // - When the source position of a sound changes, its fades shorter than the quick fade grow to it.
    // - A new volume point takes VEGAS's default curve; the point at 0 s survives a rewrite with its level.
    internal sealed class PreviewSource
    {
        internal bool Image, Video;
        internal double Seconds;
        internal int Width, Height;
        internal string Path;
    }

    internal sealed class PreviewMedia
    {
        internal bool Pooled;                    // VEGAS has it open in the project: its own stream lengths
        internal bool Read = true;               // false: neither VEGAS nor ffprobe said anything about it
        internal PreviewSource Video, Audio;     // null: no such stream
    }

    internal sealed class PreviewEffect
    {
        internal string Name;
        internal int Live = -1;                  // its index in the chain VEGAS has now; -1 for one a step would add
    }

    internal sealed class PreviewEvent
    {
        internal long Id, Group, Start, Length, Offset, FadeOut;     // ticks; Offset in event time, as VEGAS stores it; Group 0: none
        internal long Origin;                    // the event VEGAS has now that this one is, or was split from; 0 for a new one
        internal long FadeIn; internal bool FadeInHidden;            // its own fade-in; hidden while an overlap shows instead
        internal long Shown; internal bool ShownKnown = true;        // the fade-in VEGAS shows: the overlap, else its own
        internal string Label, Name;
        internal PreviewTrack Track;
        internal bool Video, Locked, Mute, HasTake = true, TransitionIn, TransitionOut, OffsetKnown = true, Deleted;
        internal bool? Ramp, PanCrop;
        internal double Rate = 1;
        internal PreviewSource Source; internal bool SourceRead;
        internal List<PreviewEffect> Chain;      // null until a step needs it
        // Where the event stood against its group when the forecast began (or when a step made it): a drift from there is reported.
        internal long BaseStart, BaseLength, BaseAnchor; internal double BaseRate = 1; internal bool SyncKnown = true;
        internal List<int> Steps = new List<int>();
        internal PreviewEvent Before;            // the event as it was, for one that a step changed; null for one a step made
        internal int MadeBy = -1;

        internal long End { get { return Start + Length; } }
        internal long Anchor { get { return Start - Offset; } }
        internal PreviewEvent Copy() { return (PreviewEvent)MemberwiseClone(); }
        internal void Rebase() { BaseStart = Start; BaseLength = Length; BaseAnchor = Anchor; BaseRate = Rate; }
    }

    internal sealed class PreviewPoint
    {
        internal long X; internal double Y; internal int Curve;
    }

    internal sealed class PreviewEnvelope
    {
        internal bool Volume;
        internal double Neutral = 1, Min = 0, Max = 2;     // measured in VEGAS 23 for a volume envelope
        internal List<PreviewPoint> Points = new List<PreviewPoint>();
    }

    internal sealed class PreviewTrack
    {
        internal int Live = -1;                  // its index in VEGAS now; -1 for one a step would add
        internal int MadeBy = -1, PointsBefore;
        internal string Name;
        internal bool Video, Adjustment, Mute, Blends, MotionReadable = true, HasMotion, EnvelopeChanged;
        internal double Volume = 1, Level = 1;   // Level: a video track's composite level
        // Its events hide the black below them (OutputRules.CoversBackdrop: any blend mode but normal lets it through).
        internal bool Covers { get { return Video && !Adjustment && !Mute && !Blends && Level > 0; } }
        internal List<PreviewEvent> Events = new List<PreviewEvent>();
        internal List<PreviewEnvelope> Envelopes = new List<PreviewEnvelope>();
        internal List<long> MotionKeys = new List<long>();
        internal List<PreviewEffect> Chain;
        internal PreviewEnvelope VolumeEnvelope { get { return Envelopes.Find(delegate (PreviewEnvelope item) { return item.Volume; }); } }
    }

    internal sealed class PreviewProject
    {
        internal double Fps = 30;
        internal int Width = 1920, Height = 1080;
        internal long Length;                    // Project.Length as VEGAS reports it
        internal bool AutoCrossfade = true;
        internal long QuickFade;                 // ticks of the fade VEGAS puts at a cut of an audio event; 0 when that preference is off
        internal int NewPointCurve = 4;          // CurveType.Smooth
        internal List<PreviewTrack> Tracks = new List<PreviewTrack>();
        internal List<long> Markers = new List<long>(), Captions = new List<long>();
        internal List<long[]> Regions = new List<long[]>();      // {start, length}
    }

    // What a forecast asks VEGAS for while it runs. Every member only reads; a refusal is the text the edit would fail with, or null.
    internal abstract class PreviewFacts
    {
        internal abstract PreviewSource Source(long eventId);
        internal abstract PreviewMedia Media(string path);
        internal abstract string ClosingMedia(string action);
        internal abstract string PlugIn(string kind, string name, string preset, object[] parameters, double duration, bool allowHeavy);
        internal abstract string Generator(string name, string preset, object[] parameters, double duration);
        internal abstract List<string> EventChain(long eventId);
        internal abstract List<string> TrackChain(int liveIndex);
        internal abstract string SetEffect(Dictionary<string, object> p, long eventId, int liveTrack, int liveIndex);
        internal abstract string SetGenerator(Dictionary<string, object> p, long eventId);
        internal abstract bool PanCropSet(long eventId);
        internal abstract bool RampSet(long eventId);
    }

    // What the forecast of each batch action covers. A test compares its keys with BatchRules.StepActions: a new action needs an entry.
    internal static class PreviewCoverage
    {
        internal static readonly Dictionary<string, string> Actions = new Dictionary<string, string>
        {
            { "split_event", "both parts, their times, source positions, fades and group; the parts of a speed ramp are partial" },
            { "delete_event", "the event removed, what it uncovers, the project's new length" },
            { "edit_event", "start, length, offset, mute, fades, curves, gain and resample mode; the gain of normalize is partial" },
            { "ripple", "every event, marker, region, caption and envelope point moved, by the planner the edit uses" },
            { "set_audio", "gain and volume points, cut at the project's forecast length" },
            { "add_clips", "tracks, events, groups and references; partial for a file VEGAS has not opened" },
            { "replace_media", "source and offset of each event; partial for a file VEGAS has not opened or of another picture size" },
            { "set_markers", "markers, regions and tempo" },
            { "set_captions", "caption markers" },
            { "add_subtitles", "track and events; always partial: VEGAS lays out the text" },
            { "set_event_speed", "rate, source position and grouped events; the picture between source frames is not forecast" },
            { "set_event_motion", "whether the keyframes are accepted; the picture is not forecast" },
            { "set_event_velocity", "whether the ramp stays in its source; partial when that depends on the shape of a curve" },
            { "set_track_motion", "whether the keyframes are accepted; the picture is not forecast" },
            { "add_effect", "the chain, the plug-in and its preset; always partial: the plug-in decides its parameters and its picture" },
            { "set_effect", "the effect, its preset and its parameters' names and types; always partial, as add_effect" },
            { "remove_effect", "the chain without the effect" },
            { "set_transition", "the fade it sets and what overlaps it; always partial, as add_effect" },
            { "add_generated", "track and event; always partial: the generator draws it" },
            { "add_adjustment_track", "the track and the indices it shifts" }
        };
    }

    internal sealed class PreviewOutcome
    {
        internal int Index;
        internal string Action, Status, Reason, Effect;
        internal List<string> Unverified = new List<string>(), Warnings = new List<string>(), Makes = new List<string>();
        internal void Doubt(string what) { if (!Unverified.Contains(what)) Unverified.Add(what); }
    }

    internal sealed class PreviewIssue
    {
        internal string Key, Code, Severity, Message;
        internal long Start, End;
        internal int Track = -1, Step = -1;
        internal List<string> Ids = new List<string>();
        internal long Extent { get { return End - Start; } }
    }

    internal sealed class Projection
    {
        // An event a step would make has no VEGAS ID yet. It gets a negative one here and is only ever shown as "$step.n".
        private const int PerStep = 100000;
        internal const int EventsListed = 100, IssuesListed = 40, PointsListed = 40;

        private readonly PreviewProject project;
        private readonly PreviewFacts facts;
        private readonly double frame;           // ticks
        private readonly Dictionary<long, PreviewEvent> byId = new Dictionary<long, PreviewEvent>();
        private readonly List<PreviewEvent> made = new List<PreviewEvent>(), deleted = new List<PreviewEvent>();
        private readonly List<List<long>> produced = new List<List<long>>();
        private readonly List<PreviewOutcome> outcomes = new List<PreviewOutcome>();
        private readonly List<Dictionary<string, object>> moves = new List<Dictionary<string, object>>();
        private readonly int eventsBefore, tracksBefore, markersBefore, regionsBefore, captionsBefore;
        private readonly long lengthBefore;
        private readonly bool lengthKnown;
        private int markersMoved, regionsMoved, captionsMoved;
        private int current;
        internal Action<int, PreviewOutcome> StepDone;   // null: none. Called once per step that ran, with its outcome; read-only use
        internal bool TimelineKnown { get { return unknown == null; } }      // false once a step did something nobody can describe
        private long nextGroup = -1;
        private string unknown;                  // why the timeline is no longer fully known, once a step made something nobody can describe
        private PreviewOutcome outcome;

        internal Projection(PreviewProject project, PreviewFacts facts)
        {
            this.project = project; this.facts = facts;
            frame = RipplePlanner.PerSecond / (project.Fps > 0 ? project.Fps : 25);
            foreach (PreviewTrack track in project.Tracks)
            {
                PreviewEnvelope volume = track.VolumeEnvelope;
                track.PointsBefore = volume == null ? 0 : volume.Points.Count;
                foreach (PreviewEvent ev in track.Events)
                {
                    ev.Track = track; ev.Label = ev.Id.ToString(CultureInfo.InvariantCulture); ev.Origin = ev.Id; ev.Rebase(); byId[ev.Id] = ev; eventsBefore++;
                    ev.Shown = ev.FadeIn;
                }
                // The reading gives what VEGAS shows; the event's own fade, hidden by an overlap, is only known once they part.
                if (project.AutoCrossfade) Overlaps(track, delegate (PreviewEvent ev, long overlap, PreviewEvent around) { ev.FadeInHidden = overlap > 0; });
            }
            tracksBefore = project.Tracks.Count; markersBefore = project.Markers.Count; regionsBefore = project.Regions.Count; captionsBefore = project.Captions.Count;
            lengthBefore = End(); lengthKnown = lengthBefore == project.Length;
        }

        // ---- The steps ---------------------------------------------------------------------------------------------------

        internal Dictionary<string, object> Run(IList<string> actions, IList<Dictionary<string, object>> parameters)
        {
            Dictionary<string, PreviewIssue> initial = Scan(), known = new Dictionary<string, PreviewIssue>(initial);
            Dictionary<string, int> since = new Dictionary<string, int>();
            bool blocked = false;
            for (current = 0; current < actions.Count; current++)
            {
                outcome = new PreviewOutcome { Index = current, Action = actions[current] };
                outcomes.Add(outcome); produced.Add(new List<long>());
                if (blocked) { outcome.Status = "not_evaluated"; outcome.Reason = "An earlier step is blocked: the batch would be undone before this one."; continue; }
                if (unknown != null) outcome.Doubt(unknown);
                try { Step(actions[current], parameters[current]); }
                catch (Undescribed) { }
                catch (ArgumentException error)
                {
                    string reason = System.Text.RegularExpressions.Regex.Replace(error.Message ?? "", @"\s*Nothing (was|has been) (changed|written|added)[^.]*\.?", "").Trim();
                    if (unknown != null) outcome.Doubt("on the part of the timeline that is known, VEGAS would refuse it: " + reason);
                    else { outcome.Status = "blocked"; outcome.Reason = reason; blocked = true; continue; }
                }
                foreach (PreviewTrack track in new List<PreviewTrack>(dirty)) Settle(track);
                dirty.Clear();
                outcome.Status = outcome.Unverified.Count > 0 ? "partial" : "ready";
                if (StepDone != null) StepDone(current, outcome);      // Protection.cs: the step's effect, before the next one
                Dictionary<string, PreviewIssue> now = Scan();
                foreach (KeyValuePair<string, PreviewIssue> item in now)
                {
                    PreviewIssue start;
                    bool grew = initial.TryGetValue(item.Key, out start) && item.Value.Extent > start.Extent + frame / 2;
                    if (!known.ContainsKey(item.Key) || grew && !since.ContainsKey(item.Key)) since[item.Key] = current;
                }
                known = now;
            }
            return Result(initial, known, since, blocked);
        }

        private void Step(string action, Dictionary<string, object> p)
        {
            switch (action)
            {
                case "split_event": Split(p); break;
                case "delete_event": Delete(p); break;
                case "edit_event": Edit(p); break;
                case "ripple": Ripple(p); break;
                case "set_audio": SetAudio(p); break;
                case "add_clips": AddClips(p); break;
                case "replace_media": ReplaceMedia(p); break;
                case "set_markers": SetMarkers(p); break;
                case "set_captions": SetCaptions(p); break;
                case "add_subtitles": AddSubtitles(p); break;
                case "set_event_speed": SetSpeed(p); break;
                case "set_event_motion": SetMotion(p); break;
                case "set_event_velocity": SetVelocity(p); break;
                case "set_track_motion": SetTrackMotion(p); break;
                case "add_effect": AddEffect(p); break;
                case "set_effect": SetEffect(p); break;
                case "remove_effect": RemoveEffect(p); break;
                case "set_transition": SetTransition(p); break;
                case "add_generated": AddGenerated(p); break;
                case "add_adjustment_track": AddAdjustmentTrack(p); break;
                default: outcome.Doubt("this connector has no forecast for " + action); unknown = "step " + current + " (" + action + ") has no forecast"; break;
            }
        }

        private void Split(Dictionary<string, object> p)
        {
            Protocol.Keys(p, "event_id", "track_index", "position");
            PreviewEvent ev = Unlocked(p);
            double position = Protocol.Number(p, "position", 0, 2592000);
            string problem = StepRules.SplitProblem(position, S(ev.Start), S(ev.Length));
            if (problem != null) throw new ArgumentException(problem);
            long left = StepRules.Ticks(position - S(ev.Start)), fadeIn = ev.Shown, fadeOut = ev.FadeOut;
            Touch(ev);
            PreviewEvent right = ev.Copy();
            right.Steps = new List<int>(); right.Before = null;
            right.Start = ev.Start + left; right.Length = ev.Length - left; right.Offset = ev.Offset + left;
            right.BaseStart = ev.BaseStart + left; right.BaseLength = ev.BaseLength - left; ev.BaseLength = left;
            ev.Length = left;
            long quick = ev.Video ? 0 : project.QuickFade;
            ev.FadeOut = quick; right.FadeIn = right.Shown = quick; right.FadeInHidden = false; right.ShownKnown = true;
            if (fadeIn > left || fadeOut > right.Length) outcome.Doubt("the fade of a part shorter than the fade it keeps");
            if (HasRamp(ev))
            {
                right.OffsetKnown = false;
                outcome.Doubt("the source position of the right part: VEGAS cuts the speed ramp in two");
            }
            if (ev.Chain != null) right.Chain = CopyChain(ev.Chain);
            Make(right, 0);
            outcome.Effect = "Splits " + Name(ev) + " at " + T(right.Start) + ": the right part is " + right.Label + ".";
        }

        private void Delete(Dictionary<string, object> p)
        {
            Protocol.Keys(p, "event_id", "track_index");
            PreviewEvent ev = Unlocked(p);
            Touch(ev);
            ev.Deleted = true; ev.Track.Events.Remove(ev); byId.Remove(ev.Id); deleted.Add(ev);
            outcome.Effect = "Deletes " + Name(ev) + " (" + T(ev.Start) + " to " + T(ev.End) + "); nothing moves to fill its place.";
        }

        private void Edit(Dictionary<string, object> p)
        {
            PreviewEvent ev = Unlocked(p);
            EditStep step = EditStep.Parse(p, ev.Video, !ev.Video, S(ev.Start), S(ev.Length), SourceOffset(ev), S(ev.Shown), S(ev.FadeOut), ev.Mute, false);
            if (step.Has("offset") || step.Has("duration"))
            {
                if (!ev.HasTake) throw new ArgumentException("Event has no active source take to edit.");
                if (ev.Rate <= 0) throw new ArgumentException("Unsupported nonpositive event playback rate.");
                CheckSource(ev, SourceOf(ev), step.Offset, step.Duration, ev.Rate);
                if (HasRamp(ev)) outcome.Doubt("how much source the speed ramp uses over the new length");
            }
            Touch(ev);
            List<string> what = new List<string>();
            if (step.Has("start")) { ev.Start = StepRules.Ticks(step.Start); what.Add("start " + T(ev.Start)); }
            if (step.Has("duration")) { ev.Length = StepRules.Ticks(step.Duration); what.Add("length " + T(ev.Length)); }
            if (step.Has("offset")) { Slip(ev, StepRules.Ticks(step.Offset / ev.Rate), ev.Offset); ev.OffsetKnown = true; what.Add("source offset " + OutputRules.N(step.Offset) + " s"); }
            if (step.Has("mute")) { ev.Mute = step.Mute; what.Add(step.Mute ? "muted" : "not muted"); }
            if (step.Has("fade_in")) { ev.FadeIn = StepRules.Ticks(step.FadeIn); ev.FadeInHidden = false; what.Add("fade-in " + OutputRules.N(step.FadeIn) + " s"); }
            if (step.Has("fade_out")) { ev.FadeOut = StepRules.Ticks(step.FadeOut); what.Add("fade-out " + OutputRules.N(step.FadeOut) + " s"); }
            foreach (string field in new string[] { "fade_in_curve", "fade_out_curve", "resample_mode", "gain_db" }) if (step.Has(field)) what.Add(field + " " + Convert.ToString(p[field], CultureInfo.InvariantCulture));
            if (step.Has("normalize")) { what.Add("normalize " + (step.Normalize ? "on" : "off")); if (step.Normalize) outcome.Doubt("the gain VEGAS computes for normalize"); }
            outcome.Effect = "Edits " + Name(ev) + ": " + String.Join(", ", what.ToArray()) + ".";
        }

        private void Ripple(Dictionary<string, object> p)
        {
            RippleStep step = RippleStep.Parse(p);
            List<RippleEvent> events = new List<RippleEvent>();
            List<RippleTrack> tracks = new List<RippleTrack>();
            for (int index = 0; index < project.Tracks.Count; index++)
            {
                PreviewTrack track = project.Tracks[index];
                bool inScope = step.Tracks == null || step.Tracks.Contains(index);
                foreach (PreviewEvent ev in track.Events)
                    events.Add(new RippleEvent { Id = ev.Id, Start = ev.Start, End = ev.End, Group = ev.Group, Track = index, Locked = ev.Locked, InScope = inScope, Name = ev.Name,
                        Label = ev.Label });
                if (!inScope) continue;
                if (!track.MotionReadable) outcome.Doubt("the track motion of track " + index + ", which VEGAS did not let CutBridge read");
                RippleTrack item = new RippleTrack { Index = index, MotionKeys = track.MotionKeys };
                foreach (PreviewEnvelope envelope in track.Envelopes)
                {
                    Dictionary<long, Tuple<double, int>> points = new Dictionary<long, Tuple<double, int>>();
                    foreach (PreviewPoint point in envelope.Points) points[point.X] = Tuple.Create(point.Y, point.Curve);
                    item.Envelopes.Add(points);
                }
                tracks.Add(item);
            }
            bool all = step.Tracks == null;
            List<long> none = new List<long>();
            RipplePlan plan = RipplePlanner.Plan(step.Start, step.Delta, step.CloseGap, all, frame, events, tracks, all ? project.Markers : none,
                all ? project.Regions : new List<long[]>(), all ? project.Captions : none);
            if (plan.Refusal != null) throw new ArgumentException(plan.Refusal);
            if (plan.Warning != null) outcome.Warnings.Add(plan.Warning);
            HashSet<int> moved = new HashSet<int>();
            foreach (RippleMove move in plan.Moves)
            {
                PreviewEvent ev = byId[move.Id];
                Touch(ev); ev.Start = move.To; moved.Add(project.Tracks.IndexOf(ev.Track));
            }
            if (all)
            {
                markersMoved += ShiftAll(project.Markers, plan); captionsMoved += ShiftAll(project.Captions, plan);
                foreach (long[] region in project.Regions)
                {
                    long end = region[0] + region[1], start = RipplePlanner.Shifted(region[0], plan.Point, plan.Shift), newEnd = RipplePlanner.ShiftedEnd(end, plan.Point, plan.Shift);
                    if (start != region[0] || newEnd != end) regionsMoved++;
                    region[0] = start; region[1] = newEnd - start;
                }
            }
            for (int index = 0; index < project.Tracks.Count; index++)
                if (all || step.Tracks.Contains(index)) ShiftEnvelopes(project.Tracks[index], plan);
            List<int> movedTracks = new List<int>(moved); movedTracks.Sort();
            moves.Add(new Dictionary<string, object>
            {
                { "step", current }, { "shift_seconds", R(plan.Shift) }, { "events", plan.Moves.Count }, { "tracks", movedTracks }, { "from", R(plan.Point) }
            });
            outcome.Effect = (step.CloseGap ? "Closes the gap from " + T(plan.GapStart) + " to " + T(plan.GapEnd) + ": " : "")
                + plan.Moves.Count + " event(s) from " + T(plan.Point) + " on move by " + T(plan.Shift) + (all ? ", with markers, regions, captions and envelopes." : ", with the envelopes of their tracks.");
        }

        private static int ShiftAll(List<long> times, RipplePlan plan)
        {
            int count = 0;
            for (int i = 0; i < times.Count; i++)
            {
                long to = RipplePlanner.Shifted(times[i], plan.Point, plan.Shift);
                if (to != times[i]) { times[i] = to; count++; }
            }
            return count;
        }

        // As Actions.Ripple writes them: the point at 0 s survives with its level, two points that land on one time become one (they are
        // equal, or the plan was refused).
        private static void ShiftEnvelopes(PreviewTrack track, RipplePlan plan)
        {
            foreach (PreviewEnvelope envelope in track.Envelopes)
            {
                SortedDictionary<long, PreviewPoint> kept = new SortedDictionary<long, PreviewPoint>();
                bool any = false;
                foreach (PreviewPoint point in envelope.Points) if (point.X == 0) kept[0] = point;
                foreach (PreviewPoint point in envelope.Points)
                {
                    long to = RipplePlanner.Shifted(point.X, plan.Point, plan.Shift);
                    if (to != point.X) any = true;
                    kept[to] = new PreviewPoint { X = to, Y = point.Y, Curve = point.Curve };
                }
                if (!any) continue;
                envelope.Points = new List<PreviewPoint>(kept.Values);
                if (envelope.Volume) track.EnvelopeChanged = true;
            }
        }

        private void SetAudio(Dictionary<string, object> p)
        {
            Protocol.Keys(p, "track_index", "volume_db", "envelope", "replace_envelope", "trim_to_project");
            Protocol.Required(p, "track_index");
            int index = Protocol.Integer(p, "track_index", 0, 100000, -1);
            PreviewTrack track = index >= 0 && index < project.Tracks.Count ? project.Tracks[index] : null;
            if (track == null || track.Video)
            {
                List<int> audio = new List<int>();
                for (int i = 0; i < project.Tracks.Count; i++) if (!project.Tracks[i].Video) audio.Add(i);
                throw new ArgumentException(OutputRules.AudioTrackMessage(audio));
            }
            if (!lengthKnown && p.ContainsKey("envelope")) outcome.Doubt("where the project ends, so which points are kept");
            AudioStep step = AudioStep.Parse(p, S(End()));
            PreviewEnvelope envelope = track.VolumeEnvelope;
            List<string> what = new List<string>();
            if (step.Points != null)
            {
                if (envelope != null && envelope.Points.Count > 0 && !step.Replace) throw new ArgumentException(AudioStep.NeedsReplace);
                PreviewEnvelope scale = envelope ?? new PreviewEnvelope { Volume = true };
                string problem = OutputRules.EnvelopeProblem(scale.Neutral, scale.Min, scale.Max, step.Points);
                if (problem != null) throw new ArgumentException("Volume envelope: " + problem + ".");
                if (envelope == null) track.Envelopes.Add(envelope = scale);
                PreviewPoint origin = envelope.Points.Find(delegate (PreviewPoint point) { return point.X == 0; }) ?? new PreviewPoint { Curve = project.NewPointCurve };
                int before = envelope.Points.Count;
                origin = new PreviewPoint { X = 0, Y = OutputRules.Linear(step.Points[0][1]), Curve = origin.Curve };
                envelope.Points = new List<PreviewPoint> { origin };
                foreach (double[] point in step.Points)
                {
                    long at = StepRules.Ticks(point[0]);
                    if (at == 0) continue;
                    envelope.Points.Add(new PreviewPoint { X = at, Y = OutputRules.Linear(point[1]), Curve = project.NewPointCurve });
                }
                track.EnvelopeChanged = true;
                what.Add("volume points " + before + " -> " + envelope.Points.Count + (step.DuckIntervals > 0 ? " (" + step.DuckIntervals + " ducked passages)" : ""));
            }
            if (step.HasGain) { track.Volume = OutputRules.Linear(step.GainDb); what.Add("gain " + OutputRules.N(step.GainDb) + " dB"); }
            outcome.Effect = "Audio track " + index + ": " + String.Join(", ", what.ToArray()) + ".";
        }

        private void AddClips(Dictionary<string, object> p)
        {
            Protocol.Keys(p, "clips", "insert_video_track");
            int? insert = StepRules.OptionalIndex(p, "insert_video_track");
            CheckInsert(insert);
            List<ClipStep> clips = new List<ClipStep>(); List<PreviewMedia> files = new List<PreviewMedia>();
            foreach (object raw in Protocol.Array(p, "clips", 256)) { ClipStep clip = new ClipStep(); clip.Read(raw, insert.HasValue); clips.Add(clip); }
            bool picture = false, unread = false;
            foreach (ClipStep clip in clips)
            {
                PreviewMedia media = facts.Media(clip.Path);
                files.Add(media);
                if (!media.Read) { unread = true; outcome.Doubt("what " + System.IO.Path.GetFileName(clip.Path) + " holds: VEGAS has not opened it and ffprobe could not read it"); continue; }
                PreviewSource audio = clip.IncludeAudio ? media.Audio : null;
                if (media.Video == null && audio == null) throw new ArgumentException("Clip has no selected readable video or audio stream: " + clip.Path);
                if (clip.Alpha != null && media.Video == null) throw new ArgumentException("alpha needs a video stream: " + clip.Path);
                CheckFile(media, media.Video, clip.Offset, clip.Duration, 1); CheckFile(media, audio, clip.Offset, clip.Duration, 1);
                picture |= media.Video != null;
            }
            if (insert.HasValue && !picture && !unread) throw new ArgumentException("insert_video_track needs at least one clip with a video stream.");
            if (unread)
            {
                unknown = "step " + current + " adds clips nobody could describe, so what follows is checked against an incomplete timeline";
                outcome.Effect = "Would add " + clips.Count + " clip(s); at least one file is unread, so none is placed in this forecast.";
                return;
            }
            PreviewTrack inserted = insert.HasValue ? InsertTrack(insert.Value, true, "CutBridge Video " + (Typed(true).Count + 1), false) : null;
            int offGrid = 0;
            for (int i = 0; i < clips.Count; i++)
            {
                ClipStep clip = clips[i]; PreviewSource audio = clip.IncludeAudio ? files[i].Audio : null;
                PreviewEvent video = files[i].Video == null ? null : Place(inserted ?? TypedTrack(true, clip.VideoTrack), clip, files[i].Video);
                PreviewEvent sound = audio == null ? null : Place(TypedTrack(false, clip.AudioTrack), clip, audio);
                if (video != null && sound != null) video.Group = sound.Group = nextGroup--;
                if (video == null) continue;
                string warning = OutputRules.OffGridStartWarning(clip.Start, project.Fps, i, clip.Name ?? System.IO.Path.GetFileName(clip.Path));
                if (warning != null && ++offGrid <= OutputRules.OffGridWarningsListed) outcome.Warnings.Add(warning);
            }
            string more = OutputRules.MoreOffGridWarning(offGrid);
            if (more != null) outcome.Warnings.Add(more);
            outcome.Effect = "Adds " + clips.Count + " clip(s), " + outcome.Makes.Count + " event(s), from " + T(Earliest(produced[current])) + " to " + T(Latest(produced[current])) + ".";
        }

        private PreviewEvent Place(PreviewTrack track, ClipStep clip, PreviewSource source)
        {
            PreviewEvent ev = new PreviewEvent
            {
                Name = clip.Name ?? System.IO.Path.GetFileNameWithoutExtension(clip.Path), Track = track, Video = track.Video, Start = StepRules.Ticks(clip.Start),
                Length = StepRules.Ticks(clip.Duration), Offset = StepRules.Ticks(clip.Offset), FadeIn = StepRules.Ticks(clip.FadeIn), FadeOut = StepRules.Ticks(clip.FadeOut),
                Source = source, SourceRead = true, Ramp = false, PanCrop = false, Chain = new List<PreviewEffect>()
            };
            ev.Rebase();
            return Make(ev, produced[current].Count);
        }

        private void ReplaceMedia(Dictionary<string, object> p)
        {
            Protocol.Keys(p, "items");
            HashSet<long> seen = new HashSet<long>();
            List<Action> changes = new List<Action>();      // every item is checked before any change, as in the edit
            object[] items = Protocol.Array(p, "items", 256);
            foreach (object raw in items)
            {
                Dictionary<string, object> spec = Protocol.Object(raw, "item"); Protocol.Keys(spec, "event_id", "path", "offset");
                PreviewEvent ev = Find(spec);
                if (ev == null) continue;
                if (ev.Locked) throw new ArgumentException("Event " + ev.Label + " is locked.");
                if (!seen.Add(ev.Id)) throw new ArgumentException("Event " + ev.Label + " is listed twice.");
                string path = Protocol.String(spec, "path"), file = System.IO.Path.GetFileName(path);
                PreviewMedia media = facts.Media(path);
                if (!media.Read) { outcome.Doubt("what " + file + " holds: VEGAS has not opened it and ffprobe could not read it"); continue; }
                PreviewSource stream = ev.Video ? media.Video : media.Audio, old = SourceOf(ev);
                if (stream == null) throw new ArgumentException(path + " has no " + (ev.Video ? "video" : "audio") + " stream for event " + ev.Label + ".");
                double offset = spec.ContainsKey("offset") ? Protocol.Number(spec, "offset", 0, 2592000) : stream.Image ? 0 : SourceOffset(ev);
                if (!ev.OffsetKnown && !spec.ContainsKey("offset")) outcome.Doubt("the source offset kept for " + Name(ev));
                CheckFile(media, stream, offset, S(ev.Length), ev.Rate);
                if (ev.Video && (old == null || old.Width != stream.Width || old.Height != stream.Height)) outcome.Doubt("the pan/crop box VEGAS rescales to the size of " + file);
                changes.Add(delegate { Touch(ev); ev.Source = stream; ev.SourceRead = true; Slip(ev, StepRules.Ticks(offset / ev.Rate), 0); ev.OffsetKnown = true; ev.SyncKnown = false; });     // a new take starts at 0
            }
            foreach (Action change in changes) change();
            outcome.Effect = "Puts another file under " + items.Length + " event(s); their times do not change.";
        }

        private void SetMarkers(Dictionary<string, object> p)
        {
            MarkerStep step = MarkerStep.Parse(p);
            if (step.Replace) { project.Markers.Clear(); project.Regions.Clear(); }
            foreach (KeyValuePair<double, string> marker in step.Markers) project.Markers.Add(StepRules.Ticks(marker.Key));
            foreach (double[] region in step.Regions) project.Regions.Add(new long[] { StepRules.Ticks(region[0]), StepRules.Ticks(region[1]) });
            outcome.Effect = (step.Replace ? "Clears every marker and region, then adds " : "Adds ") + step.Markers.Count + " marker(s) and " + step.Regions.Count + " region(s)"
                + (step.Bpm.HasValue ? "; tempo " + OutputRules.N(step.Bpm.Value) + " bpm" : "") + (step.BeatsPerMeasure.HasValue ? "; " + step.BeatsPerMeasure.Value + " beats per measure" : "") + ".";
        }

        private void SetCaptions(Dictionary<string, object> p)
        {
            CaptionStep step = CaptionStep.Parse(p);
            if (step.Replace) project.Captions.Clear();
            foreach (double time in step.Times) project.Captions.Add(StepRules.Ticks(time));
            outcome.Effect = (step.Replace ? "Clears the caption markers, then adds " : "Adds ") + step.Times.Count + " caption marker(s).";
        }

        private void AddGenerated(Dictionary<string, object> p)
        {
            Refuse(facts.ClosingMedia("add_generated"));
            GeneratedStep step = GeneratedStep.Parse(p);
            CheckInsert(step.InsertAt);
            Refuse(facts.Generator(step.Generator, step.Preset, step.Parameters, step.Duration));
            PreviewTrack track = step.InsertAt.HasValue ? InsertTrack(step.InsertAt.Value, true, "CutBridge Video " + (Typed(true).Count + 1), false) : TypedTrack(true, step.Track);
            PreviewEvent ev = Generated(track, step.Start, step.Start + step.Duration, step.Name);
            outcome.Doubt("what " + step.Generator + " draws" + (step.Parameters.Length > 0 ? " and whether it has the parameters named" : ""));
            outcome.Effect = "Adds " + (step.Kind == "text" ? "a title" : "a solid colour") + " from " + T(ev.Start) + " to " + T(ev.End) + " on video track " + project.Tracks.IndexOf(track) + ".";
        }

        private void AddSubtitles(Dictionary<string, object> p)
        {
            Refuse(facts.ClosingMedia("add_subtitles"));
            SubtitleStep step = SubtitleStep.Parse(p);
            CheckInsert(step.InsertAt);
            Refuse(facts.Generator("Titles & Text", null, step.Parameters, step.Spans[0][1] - step.Spans[0][0]));
            PreviewTrack track = null; List<double[]> occupied = new List<double[]>();
            if (step.Track.HasValue)
            {
                List<PreviewTrack> typed = Typed(true);
                if (step.Track.Value >= typed.Count) throw new ArgumentException("video_track " + step.Track.Value + " does not exist; omit it for a new track at the top.");
                track = typed[step.Track.Value];
                foreach (PreviewEvent ev in track.Events) occupied.Add(new double[] { S(ev.Start), S(ev.End) });
            }
            string conflict = OutputRules.SubtitleConflict(step.Spans, occupied);
            if (conflict != null) throw new ArgumentException(conflict);
            if (track == null) track = InsertTrack(step.InsertAt ?? 0, true, "CutBridge Subtitles", false);
            foreach (double[] span in step.Spans) Generated(track, span[0], span[1], step.Name);
            outcome.Doubt("how VEGAS lays out the text: font, size, line breaks and place are only seen in a frame");
            outcome.Effect = "Adds " + step.Spans.Count + " subtitle(s) on video track " + project.Tracks.IndexOf(track) + ".";
        }

        // Its length is end - start as the edit computes it, so that rounding falls the same way.
        private PreviewEvent Generated(PreviewTrack track, double start, double end, string name)
        {
            PreviewEvent ev = new PreviewEvent
            {
                Name = name, Track = track, Video = true, Start = StepRules.Ticks(start), Length = StepRules.Ticks(end - start), Ramp = false, PanCrop = false,
                Chain = new List<PreviewEffect>(), SourceRead = true, SyncKnown = false
            };
            ev.Source = new PreviewSource { Video = true, Seconds = S(ev.Length), Path = name, Width = project.Width, Height = project.Height };   // the edit gives the generated media the event's length
            ev.Rebase();
            return Make(ev, produced[current].Count);
        }

        private void SetSpeed(Dictionary<string, object> p)
        {
            Protocol.Keys(p, "event_id", "track_index", "rate", "include_group");
            PreviewEvent ev = Event(p);
            double rate = Protocol.Number(p, "rate", 0.1, 4);
            List<PreviewEvent> targets = new List<PreviewEvent> { ev };
            if (Protocol.Boolean(p, "include_group", false) && ev.Group != 0)
                foreach (PreviewEvent other in Everything()) if (other.Group == ev.Group && other != ev) targets.Add(other);
            foreach (PreviewEvent target in targets)
            {
                if (target.Locked) throw new ArgumentException("Event " + target.Label + " is locked.");
                if (!target.HasTake) throw new ArgumentException("Event " + target.Label + " has no active source take.");
                CheckSource(target, SourceOf(target), SourceOffset(target), S(target.Length), rate);
                if (HasRamp(target)) outcome.Doubt("how VEGAS combines the new rate with the speed ramp of " + Name(target));
            }
            foreach (PreviewEvent target in targets)
            {
                double source = SourceOffset(target);
                Touch(target); target.Rate = rate; Slip(target, StepRules.Ticks(source / rate), target.Offset);
            }
            outcome.Effect = "Plays " + targets.Count + " event(s) at " + OutputRules.N(rate) + "x; start and length stay, so the source used changes.";
        }

        private void SetMotion(Dictionary<string, object> p)
        {
            Protocol.Keys(p, "event_id", "track_index", "keyframes", "replace");
            PreviewEvent ev = VideoEvent(p);
            if (!ev.HasTake) throw new ArgumentException("Event has no video source take.");
            Protocol.Required(p, "keyframes");
            BoxStep step = BoxStep.Parse(p, 16, S(ev.Length));
            if (ev.PanCrop == null) ev.PanCrop = facts.PanCropSet(ev.Origin);
            if (ev.PanCrop.Value && !step.Replace) throw new ArgumentException("The event already has pan/crop; pass replace=true to replace it.");
            Touch(ev); ev.PanCrop = true;
            outcome.Effect = "Sets " + step.Keys.Count + " pan/crop keyframe(s) on " + Name(ev) + "; look at a frame for the picture.";
        }

        private void SetVelocity(Dictionary<string, object> p)
        {
            Protocol.Keys(p, "event_id", "track_index", "points", "replace");
            PreviewEvent ev = VideoEvent(p);
            Refuse(VelocityStep.RateProblem(ev.Rate));
            PreviewSource source = SourceOf(ev);
            if (!ev.HasTake || source != null && source.Image) throw new ArgumentException(VelocityStep.NeedsVideoFile);
            double duration = S(ev.Length);
            VelocityStep step = VelocityStep.Parse(p, duration);
            if (HasRamp(ev) && !step.Replace) throw new ArgumentException(VelocityStep.NeedsReplace);
            bool uncertain = false;
            if (source == null || !ev.OffsetKnown) outcome.Doubt("whether the ramp stays inside the source, whose position is unknown here");
            else Refuse(step.SourceProblem(SourceOffset(ev), duration, source.Seconds, 0.5 / project.Fps, out uncertain));
            if (uncertain) outcome.Doubt("whether the ramp stays inside the source: it depends on the shape VEGAS gives its curves");
            Touch(ev); ev.Ramp = true; ev.SyncKnown = false;
            if (ev.Group != 0) outcome.Warnings.Add("The ramp changes the picture only: grouped audio keeps its own speed and drifts out of sync. Mute it or replace it with music.");
            outcome.Effect = "Sets a speed ramp of " + step.Points.Count + " point(s) on " + Name(ev) + "; its length stays.";
        }

        private void SetTrackMotion(Dictionary<string, object> p)
        {
            Protocol.Keys(p, "track_index", "keyframes", "replace", "composite_mode", "composite_level");
            int index = Protocol.Integer(p, "track_index", 0, 100000, -1);
            PreviewTrack track = index >= 0 && index < project.Tracks.Count ? project.Tracks[index] : null;
            if (track == null || !track.Video) throw new ArgumentException("track_index must be a video track (absolute index from get_project).");
            if (track.Adjustment && p.ContainsKey("keyframes")) throw new ArgumentException("An adjustment track has no picture to move.");
            string mode = StepRules.Choice(p, "composite_mode", OutputRules.CompositeNames, null, "composite_mode must be one of: " + String.Join(", ", OutputRules.CompositeNames) + ".");
            double level = p.ContainsKey("composite_level") ? Protocol.Number(p, "composite_level", 0, 1) : track.Level;
            BoxStep step = BoxStep.Parse(p, 64, S(End()));
            if (step.Keys.Count == 0 && mode == null && !p.ContainsKey("composite_level")) throw new ArgumentException("Supply keyframes, composite_mode and/or composite_level.");
            if (step.Keys.Count > 0)
            {
                if (!track.MotionReadable) outcome.Doubt("whether the track already has motion, which VEGAS did not let CutBridge read");
                else if (track.HasMotion && !step.Replace) throw new ArgumentException("The track already has track motion; pass replace=true to replace it.");
                track.MotionKeys = step.Keys.ConvertAll(delegate (double[] key) { return StepRules.Ticks(key[0]); });
                track.HasMotion = track.MotionReadable = true;
            }
            if (mode != null) track.Blends = mode != "normal";
            track.Level = level;
            outcome.Effect = "Video track " + index + ": " + (step.Keys.Count > 0 ? step.Keys.Count + " motion keyframe(s)" : "compositing") + "; look at a frame for the picture.";
        }

        private void AddEffect(Dictionary<string, object> p)
        {
            Protocol.Keys(p, "event_id", "track_index", "plugin", "preset", "parameters", "allow_heavy");
            PreviewEvent ev; PreviewTrack track; double duration; string where;
            List<PreviewEffect> chain = Chain(p, out ev, out track, out duration, out where);
            string name = Protocol.String(p, "plugin");
            object[] parameters = StepRules.OptionalArray(p, "parameters", 32);
            Refuse(facts.PlugIn(track.Video ? "video" : "audio", name, p.ContainsKey("preset") ? Protocol.String(p, "preset") : null, parameters, duration, Protocol.Boolean(p, "allow_heavy", false)));
            if (parameters.Length > 0) outcome.Doubt("whether " + name + " has the parameters named: VEGAS lists them only on an attached effect");
            outcome.Doubt("what " + name + " changes in the " + (track.Video ? "picture" : "sound") + " and which parameters it sets itself");
            if (ev != null) Touch(ev);
            if (chain != null) chain.Add(new PreviewEffect { Name = name });
            outcome.Effect = "Adds " + name + " at the end of the chain of " + where + (chain == null ? "" : " (index " + (chain.Count - 1) + ")") + ".";
        }

        private void SetEffect(Dictionary<string, object> p)
        {
            string name = Protocol.String(p, "plugin");
            if (Protocol.Boolean(p, "generator", false))
            {
                PreviewEvent title = VideoEvent(p);
                if (title.Id > 0) Refuse(facts.SetGenerator(p, title.Id));
                else outcome.Doubt("whether " + name + " made in this batch takes these settings");
                outcome.Doubt("what " + name + " draws");
                Touch(title);
                outcome.Effect = "Changes the " + name + " settings of " + Name(title) + ".";
                return;
            }
            PreviewEvent ev; PreviewTrack track; double duration; string where;
            List<PreviewEffect> chain = Chain(p, out ev, out track, out duration, out where);
            PreviewEffect effect = At(chain, p, name);
            if (effect == null || effect.Live < 0 || ev != null && ev.Id < 0) outcome.Doubt("whether " + name + " takes these settings: it does not exist in VEGAS yet");
            else Refuse(facts.SetEffect(p, ev == null ? 0 : ev.Id, track.Live, effect.Live));
            outcome.Doubt("what " + name + " changes in the " + (track.Video ? "picture" : "sound") + " and which parameters it sets itself");
            if (ev != null) Touch(ev);
            outcome.Effect = "Changes " + name + " in the chain of " + where + ".";
        }

        private void RemoveEffect(Dictionary<string, object> p)
        {
            Protocol.Keys(p, "event_id", "track_index", "index", "plugin");
            PreviewEvent ev; PreviewTrack track; double duration; string where, name = Protocol.String(p, "plugin");
            List<PreviewEffect> chain = Chain(p, out ev, out track, out duration, out where);
            PreviewEffect effect = At(chain, p, name);
            if (ev != null) Touch(ev);
            if (effect != null) chain.Remove(effect);
            outcome.Effect = "Removes " + name + " from the chain of " + where + ".";
        }

        private void SetTransition(Dictionary<string, object> p)
        {
            Protocol.Keys(p, "event_id", "track_index", "side", "plugin", "preset", "duration");
            PreviewEvent ev = VideoEvent(p);
            string side = Protocol.String(p, "side"), name = Protocol.String(p, "plugin");
            if (side != "in" && side != "out") throw new ArgumentException("side must be in or out.");
            double length = Protocol.Number(p, "duration", 0.001, 3600);
            if (length > S(ev.Length)) throw new ArgumentException("duration " + OutputRules.N(length) + " s exceeds the event length (" + OutputRules.N(S(ev.Length)) + " s).");
            Refuse(facts.PlugIn("transition", name, p.ContainsKey("preset") ? Protocol.String(p, "preset") : null, new object[0], length, true));
            Touch(ev);
            if (side == "in") { ev.FadeIn = StepRules.Ticks(length); ev.FadeInHidden = false; ev.TransitionIn = true; }
            else { ev.FadeOut = StepRules.Ticks(length); ev.TransitionOut = true; }
            string overlap = TransitionProblem(ev, side, StepRules.Ticks(length));
            if (overlap != null) outcome.Warnings.Add(overlap);
            outcome.Doubt("what " + name + " draws between the two pictures");
            outcome.Effect = "Puts " + name + " on the fade-" + side + " of " + Name(ev) + ", " + OutputRules.N(length) + " s.";
        }

        private void AddAdjustmentTrack(Dictionary<string, object> p)
        {
            Protocol.Keys(p, "name", "index");
            int? index = StepRules.OptionalIndex(p, "index");
            CheckInsert(index);
            InsertTrack(index ?? 0, true, p.ContainsKey("name") ? Protocol.String(p, "name") : "CutBridge Adjustment", true);
            outcome.Effect = "Adds an adjustment track at index " + (index ?? 0) + "; the tracks below move down by one.";
        }

        // ---- The model ---------------------------------------------------------------------------------------------------

        private static double S(long ticks) { return StepRules.Seconds(ticks); }
        private static double R(long ticks) { return Math.Round(ticks / RipplePlanner.PerSecond, 7); }
        private static string T(long ticks) { return OutputRules.N(ticks / RipplePlanner.PerSecond) + " s"; }
        private static string Name(PreviewEvent ev) { return ev.Label + (String.IsNullOrEmpty(ev.Name) ? "" : " (" + ev.Name + ")"); }
        private static void Refuse(string refusal) { if (refusal != null) throw new ArgumentException(refusal); }

        private IEnumerable<PreviewEvent> Everything() { foreach (PreviewTrack track in project.Tracks) foreach (PreviewEvent ev in track.Events) yield return ev; }

        private long End()
        {
            long end = 0;
            foreach (PreviewEvent ev in Everything()) end = Math.Max(end, ev.End);
            foreach (long time in project.Markers) end = Math.Max(end, time);
            foreach (long time in project.Captions) end = Math.Max(end, time);
            foreach (long[] region in project.Regions) end = Math.Max(end, region[0] + region[1]);
            return end;
        }

        // For each event of a track: the longest overlap with an event that starts before (or with) it and ends inside it, which is the
        // crossfade VEGAS draws there, and an event it lies inside, if any. One sweep in time order.
        private static void Overlaps(PreviewTrack track, Action<PreviewEvent, long, PreviewEvent> seen)
        {
            List<PreviewEvent> sorted = new List<PreviewEvent>(track.Events), open = new List<PreviewEvent>();
            sorted.Sort(Compare);
            foreach (PreviewEvent ev in sorted)
            {
                open.RemoveAll(delegate (PreviewEvent other) { return other.End <= ev.Start; });
                long overlap = 0; PreviewEvent around = null;
                foreach (PreviewEvent other in open)
                    if (other.End < ev.End) overlap = Math.Max(overlap, other.End - ev.Start); else around = other;
                seen(ev, overlap, around);
                open.Add(ev);
            }
        }

        // The fade-ins VEGAS shows once a step moved, cut, added or removed events of the track: neighbours it did not touch may change too.
        private void Settle(PreviewTrack track)
        {
            Overlaps(track, delegate (PreviewEvent ev, long overlap, PreviewEvent around)
            {
                bool touched = Now(ev);
                if (!project.AutoCrossfade)
                {
                    if (touched && overlap > 0) outcome.Doubt("the fades of an overlap while automatic crossfades are off in VEGAS");
                    overlap = 0;
                }
                if (around != null && (touched || Now(around))) outcome.Doubt("the fades of " + Name(ev) + ", which lies inside " + Name(around));
                long shown = overlap > 0 ? overlap : ev.FadeIn; bool known = overlap > 0 || !ev.FadeInHidden;
                if (shown == ev.Shown && known == ev.ShownKnown) return;
                Touch(ev);
                ev.Shown = shown; ev.ShownKnown = known;
                if (!known) outcome.Doubt("the fade-in " + Name(ev) + " gets back: the overlap hid it");
            });
        }

        private bool Now(PreviewEvent ev) { return ev.MadeBy == current || ev.Steps.Count > 0 && ev.Steps[ev.Steps.Count - 1] == current; }

        private void Touch(PreviewEvent ev)
        {
            if (ev.Before == null && ev.MadeBy < 0)
            {
                ev.Before = ev.Copy();
                if (ev.Chain != null) ev.Before.Chain = CopyChain(ev.Chain);
                beforeTracks[ev.Id] = project.Tracks.IndexOf(ev.Track);
            }
            if (ev.Steps.Count == 0 || ev.Steps[ev.Steps.Count - 1] != current) ev.Steps.Add(current);
            dirty.Add(ev.Track);
        }
        private readonly Dictionary<long, int> beforeTracks = new Dictionary<long, int>();
        private readonly HashSet<PreviewTrack> dirty = new HashSet<PreviewTrack>();

        // Thrown where a step names an event that no one could describe: the step is told apart, not refused.
        private sealed class Undescribed : Exception { }

        private PreviewEvent Make(PreviewEvent ev, int number)
        {
            ev.Id = -(1 + (long)current * PerStep + number); ev.Label = "$" + current + "." + number; ev.MadeBy = current; ev.Locked = false;
            ev.Track.Events.Add(ev); byId[ev.Id] = ev; made.Add(ev); produced[current].Add(ev.Id); outcome.Makes.Add(ev.Label);
            if (ev.Shown == 0) ev.Shown = ev.FadeIn;
            dirty.Add(ev.Track);
            return ev;
        }

        private long Earliest(List<long> ids) { long at = long.MaxValue; foreach (long id in ids) at = Math.Min(at, byId[id].Start); return at == long.MaxValue ? 0 : at; }
        private long Latest(List<long> ids) { long at = 0; foreach (long id in ids) at = Math.Max(at, byId[id].End); return at; }

        private PreviewEvent Event(Dictionary<string, object> p)
        {
            PreviewEvent ev = Find(p);
            if (ev == null) throw new Undescribed();
            return ev;
        }

        // By event_id (or "$step.n"); null only for a reference into a step whose events are unknown.
        private PreviewEvent Find(Dictionary<string, object> p)
        {
            string text = Protocol.String(p, "event_id"); long id;
            if (p.ContainsKey("track_index")) Protocol.Required(p, "event_index");      // the edit asks for both or neither
            if (text.StartsWith("$", StringComparison.Ordinal))
            {
                string refusal = BatchRules.Resolve(text, current, produced, out id);
                if (refusal != null)
                {
                    if (unknown != null) { outcome.Doubt("which event " + text + " is"); return null; }
                    throw new ArgumentException(refusal);
                }
            }
            else id = Protocol.EventId(p, "event_id");
            PreviewEvent ev;
            if (byId.TryGetValue(id, out ev)) return ev;
            foreach (PreviewEvent gone in deleted)
                if (gone.Id == id) throw new ArgumentException("event_id " + text + " was deleted by step " + gone.Steps[gone.Steps.Count - 1] + ".");
            throw new ArgumentException("event_id " + text + " no longer exists in the open project. Inspect get_project again.");
        }

        private PreviewEvent Unlocked(Dictionary<string, object> p)
        {
            PreviewEvent ev = Event(p);
            if (ev.Locked) throw new ArgumentException("Selected event is locked.");
            return ev;
        }

        private PreviewEvent VideoEvent(Dictionary<string, object> p)
        {
            PreviewEvent ev = Event(p);
            if (!ev.Video) throw new ArgumentException("Selected event is not a video event.");
            if (ev.Locked) throw new ArgumentException("Selected event is locked.");
            return ev;
        }

        private void Slip(PreviewEvent ev, long offset, long from)
        {
            ev.Offset = offset;
            if (ev.Video || offset == from) return;
            ev.FadeIn = Math.Max(ev.FadeIn, project.QuickFade); ev.FadeOut = Math.Max(ev.FadeOut, project.QuickFade);
        }

        private static double SourceOffset(PreviewEvent ev) { return ev.HasTake ? S(ev.Offset) * ev.Rate : 0; }

        private PreviewSource SourceOf(PreviewEvent ev)
        {
            if (!ev.SourceRead) { ev.Source = facts.Source(ev.Origin); ev.SourceRead = true; }
            return ev.Source;
        }

        private bool HasRamp(PreviewEvent ev)
        {
            if (!ev.Video) return false;
            if (ev.Ramp == null) ev.Ramp = facts.RampSet(ev.Origin);
            return ev.Ramp.Value;
        }

        private void CheckSource(PreviewEvent ev, PreviewSource source, double offset, double duration, double rate)
        {
            if (source == null) { outcome.Doubt("whether the source of " + Name(ev) + " is long enough"); return; }
            if (!ev.OffsetKnown) { outcome.Doubt("the source position of " + Name(ev)); return; }
            Refuse(StepRules.SourceProblem(source.Image, source.Video, source.Seconds, source.Path, offset, duration, rate));
        }

        // A file VEGAS has not opened: ffprobe's stream length can differ from VEGAS's by a frame, so a range that ends that close is not decided.
        private void CheckFile(PreviewMedia media, PreviewSource source, double offset, double duration, double rate)
        {
            if (source == null) return;
            if (!media.Pooled) outcome.Doubt("how VEGAS reads " + System.IO.Path.GetFileName(source.Path) + ": it is not in the project's media yet (vegas_probe_media opens it)");
            string problem = StepRules.SourceProblem(source.Image, source.Video, source.Seconds, source.Path, offset, duration, rate);
            if (problem == null) return;
            if (!media.Pooled && !source.Image && offset + duration * rate <= source.Seconds + 1.5 / project.Fps) outcome.Doubt("whether " + System.IO.Path.GetFileName(source.Path) + " is long enough: it ends within a frame of the need");
            else throw new ArgumentException(problem);
        }

        private List<PreviewTrack> Typed(bool video)
        {
            return project.Tracks.FindAll(delegate (PreviewTrack track) { return video ? track.Video && !track.Adjustment : !track.Video; });
        }

        // As Actions.GetTrack: the missing tracks of that type go to the end.
        private PreviewTrack TypedTrack(bool video, int index)
        {
            List<PreviewTrack> tracks = Typed(video);
            while (tracks.Count <= index) tracks.Add(InsertTrack(project.Tracks.Count, video, (video ? "CutBridge Video " : "CutBridge Audio ") + (tracks.Count + 1), false));
            return tracks[index];
        }

        private PreviewTrack InsertTrack(int index, bool video, string name, bool adjustment)
        {
            PreviewTrack track = new PreviewTrack { Name = name, Video = video, Adjustment = adjustment, MadeBy = current };
            project.Tracks.Insert(index, track);
            return track;
        }

        private void CheckInsert(int? index)
        {
            if (index.HasValue) Refuse(OutputRules.TrackInsertProblem(index.Value, project.Tracks.Count));
        }

        // The chain of an event (event_id) or of a track (track_index alone); null for a track made in this batch, whose own effects VEGAS chooses.
        private List<PreviewEffect> Chain(Dictionary<string, object> p, out PreviewEvent ev, out PreviewTrack track, out double duration, out string where)
        {
            ev = null;
            if (p.ContainsKey("event_id"))
            {
                ev = Unlocked(p); track = ev.Track; duration = S(ev.Length); where = Name(ev);
                if (ev.Chain == null) ev.Chain = Live(facts.EventChain(ev.Origin));
                if (ev.Id < 0) ev.Chain = CopyChain(ev.Chain);      // the copy a split makes: VEGAS has no such effect yet
                return ev.Chain;
            }
            int index = Protocol.Integer(p, "track_index", 0, 100000, -1);
            track = index >= 0 && index < project.Tracks.Count ? project.Tracks[index] : null;
            if (track == null) throw new ArgumentException("Target an event (event_id or indices) or a track (track_index alone, absolute index).");
            duration = S(End()); where = "track " + index;
            if (track.Chain == null && track.Live >= 0) track.Chain = Live(facts.TrackChain(track.Live));
            if (track.Chain == null) outcome.Doubt("the effects VEGAS gives a new track");
            return track.Chain;
        }

        private static List<PreviewEffect> Live(List<string> names)
        {
            List<PreviewEffect> chain = new List<PreviewEffect>();
            for (int i = 0; i < names.Count; i++) chain.Add(new PreviewEffect { Name = names[i], Live = i });
            return chain;
        }

        private static List<PreviewEffect> CopyChain(List<PreviewEffect> chain)
        {
            return chain.ConvertAll(delegate (PreviewEffect item) { return new PreviewEffect { Name = item.Name }; });
        }

        private PreviewEffect At(List<PreviewEffect> chain, Dictionary<string, object> p, string name)
        {
            int index = Protocol.Integer(p, "index", 0, 1000, -1);
            if (chain == null) return null;
            if (index < 0 || index >= chain.Count) throw new ArgumentException("Effect index out of range. Inspect get_project detail=true.");
            if (chain[index].Name != name) throw new ArgumentException("Effect " + index + " is " + (chain[index].Name ?? "unknown") + ", not " + name + ".");
            return chain[index];
        }

        private string TransitionProblem(PreviewEvent ev, string side, long length)
        {
            List<double[]> neighbours = new List<double[]>();
            foreach (PreviewEvent other in ev.Track.Events) if (other != ev) neighbours.Add(new double[] { S(other.Start), S(other.End) });
            return OutputRules.TransitionOverlapWarning(side, S(ev.Start), S(ev.End), S(length), neighbours);
        }

        // ---- What an editor would look for ---------------------------------------------------------------------------------

        // Gaps in the picture, overlaps, transitions with nothing under them, picture and sound that lost each other. Each has a key made of
        // the events concerned, not of times, so that a problem that only moved is still the same one.
        private Dictionary<string, PreviewIssue> Scan()
        {
            Dictionary<string, PreviewIssue> found = new Dictionary<string, PreviewIssue>();
            double least = frame / 2;
            List<PreviewEvent> covering = new List<PreviewEvent>();
            for (int index = 0; index < project.Tracks.Count; index++)
            {
                PreviewTrack track = project.Tracks[index];
                List<PreviewEvent> sorted = new List<PreviewEvent>(track.Events);
                sorted.Sort(Compare);
                PreviewEvent reach = null;
                foreach (PreviewEvent ev in sorted)
                {
                    if (track.Covers && !ev.Mute && ev.HasTake) covering.Add(ev);
                    if (reach != null && reach.End - ev.Start > least)
                    {
                        long end = Math.Min(reach.End, ev.End);
                        bool inside = ev.End <= reach.End;
                        PreviewIssue issue = new PreviewIssue
                        {
                            Key = "overlap:" + reach.Label + ">" + ev.Label, Code = inside ? "event_inside_another" : "overlap", Severity = inside ? "problem" : "warning", Track = index,
                            Start = ev.Start, End = end,
                            Message = inside ? Name(ev) + " lies inside " + Name(reach) + " on track " + index + ": one hides or mixes with the other."
                                : Name(reach) + " and " + Name(ev) + " overlap by " + T(end - ev.Start) + " on track " + index + ": VEGAS crossfades them. Fine if that is meant."
                        };
                        issue.Ids.Add(reach.Label); issue.Ids.Add(ev.Label);
                        found[issue.Key] = issue;
                    }
                    if (reach == null || ev.End > reach.End) reach = ev;
                    if (ev.TransitionIn && ev.Shown > 0) AddTransition(found, ev, "in", ev.Shown, index);
                    if (ev.TransitionOut && ev.FadeOut > 0) AddTransition(found, ev, "out", ev.FadeOut, index);
                }
            }
            covering.Sort(Compare);
            long reached = 0; PreviewEvent last = null;
            foreach (PreviewEvent ev in covering)
            {
                if (ev.Start - reached > least) AddGap(found, last, ev, reached, ev.Start);
                if (ev.End > reached) { reached = ev.End; last = ev; }
            }
            long projectEnd = End();
            if (covering.Count > 0 && projectEnd - reached > least) AddGap(found, last, null, reached, projectEnd);
            foreach (PreviewEvent ev in made) AddDrift(found, ev);
            foreach (PreviewEvent ev in Everything()) if (ev.Before != null) AddDrift(found, ev);
            return found;
        }

        private static int Compare(PreviewEvent a, PreviewEvent b) { int order = a.Start.CompareTo(b.Start); return order != 0 ? order : a.End.CompareTo(b.End); }

        private static void AddGap(Dictionary<string, PreviewIssue> found, PreviewEvent left, PreviewEvent right, long from, long to)
        {
            PreviewIssue issue = new PreviewIssue
            {
                Key = "gap:" + (left == null ? "start" : left.Label) + ">" + (right == null ? "end" : right.Label), Code = "gap", Severity = "problem", Start = from, End = to,
                Message = "No visible picture from " + T(from) + " to " + T(to) + ": the render is black there."
            };
            if (left != null) issue.Ids.Add(left.Label); if (right != null) issue.Ids.Add(right.Label);
            found[issue.Key] = issue;
        }

        private void AddTransition(Dictionary<string, PreviewIssue> found, PreviewEvent ev, string side, long length, int track)
        {
            string problem = TransitionProblem(ev, side, length);
            if (problem == null) return;
            PreviewIssue issue = new PreviewIssue { Key = "transition:" + ev.Label + side, Code = "transition_without_overlap", Severity = "warning", Track = track, Message = problem,
                Start = side == "in" ? ev.Start : ev.End - length, End = side == "in" ? ev.Start + length : ev.End };
            issue.Ids.Add(ev.Label); found[issue.Key] = issue;
        }

        // Grouped picture and sound that covered the same source together when the forecast began and no longer line up.
        private void AddDrift(Dictionary<string, PreviewIssue> found, PreviewEvent ev)
        {
            if (ev.Deleted || ev.Group == 0 || !ev.SyncKnown || !ev.OffsetKnown) return;
            foreach (PreviewEvent other in Members(ev.Group))
            {
                if (other == ev || other.Video == ev.Video || !other.SyncKnown || !other.OffsetKnown) continue;
                if (ev.BaseStart >= other.BaseStart + other.BaseLength || other.BaseStart >= ev.BaseStart + ev.BaseLength) continue;
                bool rate = Math.Abs(ev.Rate / ev.BaseRate - other.Rate / other.BaseRate) > 1e-9;
                long drift = (ev.Anchor - ev.BaseAnchor) - (other.Anchor - other.BaseAnchor);
                if (ev.Rate != ev.BaseRate) drift = (ev.Start - ev.BaseStart) - (other.Start - other.BaseStart);    // the offset of a new rate counts other seconds
                if (!rate && Math.Abs(drift) <= frame / 2) continue;
                PreviewEvent picture = ev.Video ? ev : other, sound = ev.Video ? other : ev;
                PreviewIssue issue = new PreviewIssue
                {
                    Key = "sync:" + picture.Label + "/" + sound.Label, Code = "group_out_of_sync", Severity = "problem", Start = picture.Start, End = picture.Start + Math.Abs(drift),
                    Message = "The picture " + Name(picture) + " and its grouped sound " + Name(sound) + (rate ? " no longer play at the same speed." : " are " + T(Math.Abs(drift)) + " apart from where they were.")
                };
                issue.Ids.Add(picture.Label); issue.Ids.Add(sound.Label); found[issue.Key] = issue;
            }
        }

        private Dictionary<long, List<PreviewEvent>> members; private int membersAt = -1, membersCount;
        private List<PreviewEvent> Members(long group)
        {
            int count = byId.Count;
            if (membersAt != current || membersCount != count)
            {
                members = new Dictionary<long, List<PreviewEvent>>(); membersAt = current; membersCount = count;
                foreach (PreviewEvent ev in Everything())
                {
                    if (ev.Group == 0) continue;
                    List<PreviewEvent> list;
                    if (!members.TryGetValue(ev.Group, out list)) members[ev.Group] = list = new List<PreviewEvent>();
                    list.Add(ev);
                }
            }
            List<PreviewEvent> result;
            return members.TryGetValue(group, out result) ? result : new List<PreviewEvent>();
        }

        // ---- The reply -----------------------------------------------------------------------------------------------------

        private Dictionary<string, object> Result(Dictionary<string, PreviewIssue> initial, Dictionary<string, PreviewIssue> final, Dictionary<string, int> since, bool blocked)
        {
            int ready = 0, partial = 0, stopped = 0, skipped = 0; PreviewOutcome wall = null;
            List<object> steps = new List<object>();
            foreach (PreviewOutcome item in outcomes)
            {
                if (item.Status == "ready") ready++; else if (item.Status == "partial") partial++; else if (item.Status == "blocked") { stopped++; wall = item; } else skipped++;
                Dictionary<string, object> step = new Dictionary<string, object> { { "index", item.Index }, { "action", item.Action }, { "status", item.Status } };
                if (item.Effect != null) step["effect"] = item.Effect;
                if (item.Makes.Count > 0) step["makes"] = item.Makes.Count <= 8 ? (object)item.Makes : new List<string> { item.Makes[0], "...", item.Makes[item.Makes.Count - 1] };
                if (item.Unverified.Count > 0) step["unverified"] = item.Unverified;
                if (item.Warnings.Count > 0) step["warnings"] = item.Warnings;
                if (item.Reason != null) step["reason"] = item.Reason;
                steps.Add(step);
            }
            bool whole = !blocked && unknown == null;
            Dictionary<string, object> result = new Dictionary<string, object>
            {
                { "preview", true }, { "applied", false }, { "verdict", blocked ? "blocked" : partial > 0 ? "partial" : "ready" }, { "step_count", outcomes.Count },
                { "steps_ready", ready }, { "steps_partial", partial }, { "steps_blocked", stopped }, { "steps_not_evaluated", skipped },
                { "blocked_step", wall == null ? null : new Dictionary<string, object> { { "index", wall.Index }, { "action", wall.Action }, { "reason", wall.Reason } } },
                { "duration", new Dictionary<string, object> { { "before", R(project.Length) }, { "after", whole && lengthKnown ? (object)R(End()) : null } } },
                { "event_count", new Dictionary<string, object> { { "before", eventsBefore }, { "after", whole ? (object)byId.Count : null } } },
                { "track_count", new Dictionary<string, object> { { "before", tracksBefore }, { "after", whole ? (object)project.Tracks.Count : null } } },
                { "steps", steps }
            };
            if (!blocked) Changes(result, initial, final, since);
            result["limits"] = "A forecast covers the timeline: tracks, events, times, fades, groups, envelopes, markers. It says nothing about the picture or the sound: check a frame or a render. "
                + "ready is not an approval.";
            return result;
        }

        private void Changes(Dictionary<string, object> result, Dictionary<string, PreviewIssue> initial, Dictionary<string, PreviewIssue> final, Dictionary<string, int> since)
        {
            List<PreviewEvent> changed = new List<PreviewEvent>(), created = made.FindAll(delegate (PreviewEvent ev) { return !ev.Deleted; });
            List<PreviewEvent> removed = deleted.FindAll(delegate (PreviewEvent ev) { return ev.MadeBy < 0; });
            HashSet<int> affected = new HashSet<int>();
            foreach (PreviewEvent ev in Everything())
            {
                if (ev.Before != null) changed.Add(ev);
                if (ev.Before != null || ev.MadeBy >= 0) affected.Add(project.Tracks.IndexOf(ev.Track));
            }
            List<object> listed = new List<object>(), moved = new List<object>();
            foreach (PreviewEvent ev in created) listed.Add(Listed("created", ev, null, State(ev, null, project.Tracks.IndexOf(ev.Track))));
            foreach (PreviewEvent ev in removed) listed.Add(Listed("deleted", ev, State(ev.Before, null, beforeTracks[ev.Id]), null));
            changed.Sort(Compare);
            foreach (PreviewEvent ev in changed)
            {
                Dictionary<string, object> before = State(ev.Before, ev, -1), after = State(ev, ev.Before, -1);
                if (after.Count == 0) continue;      // what changed is not a value listed here (pan/crop, a plug-in's settings): the step tells it
                // A long ripple is told by its moves: the events listed are first those that something else happened to.
                (after.Count == 1 && after.ContainsKey("start") ? moved : listed).Add(Listed("changed", ev, before, after));
            }
            listed.AddRange(moved);
            result["events"] = new Dictionary<string, object>
            {
                { "created", created.Count }, { "deleted", removed.Count }, { "changed", changed.Count },
                { "listed", listed.Count > EventsListed ? listed.GetRange(0, EventsListed) : listed }, { "truncated", listed.Count > EventsListed }
            };
            result["moves"] = moves;
            List<object> tracks = new List<object>(), envelopes = new List<object>();
            for (int i = 0; i < project.Tracks.Count; i++)
            {
                PreviewTrack track = project.Tracks[i];
                if (track.MadeBy >= 0) tracks.Add(new Dictionary<string, object> { { "track_index", i }, { "type", track.Video ? "video" : "audio" }, { "name", track.Name }, { "step", track.MadeBy } });
                if (!track.EnvelopeChanged) continue;
                affected.Add(i);
                List<object> points = new List<object>(); List<PreviewPoint> all = track.VolumeEnvelope.Points;
                for (int k = 0; k < all.Count && k < PointsListed; k++)
                    points.Add(new Dictionary<string, object> { { "time", R(all[k].X) }, { "volume_db", all[k].Y <= 0 ? null : (object)Math.Round(20 * Math.Log10(all[k].Y), 3) } });
                envelopes.Add(new Dictionary<string, object> { { "track_index", i }, { "points_before", track.PointsBefore }, { "points_after", all.Count }, { "points", points },
                    { "truncated", all.Count > PointsListed } });
            }
            List<int> indices = new List<int>(affected); indices.Sort();
            result["tracks"] = new Dictionary<string, object> { { "affected", indices }, { "created", tracks } };
            result["markers"] = Count(markersBefore, project.Markers.Count, markersMoved); result["regions"] = Count(regionsBefore, project.Regions.Count, regionsMoved);
            result["captions"] = Count(captionsBefore, project.Captions.Count, captionsMoved);
            result["envelopes"] = envelopes;
            List<PreviewIssue> introduced = new List<PreviewIssue>(), old = new List<PreviewIssue>(); int resolved = 0;
            foreach (KeyValuePair<string, PreviewIssue> item in final)
            {
                PreviewIssue start; bool existed = initial.TryGetValue(item.Key, out start);
                bool grew = existed && item.Value.Extent > start.Extent + frame / 2;
                if (existed && !grew) { old.Add(item.Value); continue; }
                int step; item.Value.Step = since.TryGetValue(item.Key, out step) ? step : -1;
                if (grew) item.Value.Message += " It was " + T(start.Extent) + " long before.";
                introduced.Add(item.Value);
            }
            foreach (string key in initial.Keys) if (!final.ContainsKey(key)) resolved++;
            Comparison<PreviewIssue> order = delegate (PreviewIssue a, PreviewIssue b)
            { int rank = String.CompareOrdinal(a.Severity, b.Severity); return rank != 0 ? rank : a.Start != b.Start ? a.Start.CompareTo(b.Start) : String.CompareOrdinal(a.Key, b.Key); };
            introduced.Sort(order); old.Sort(order);
            result["issues"] = new Dictionary<string, object>
            {
                { "introduced", introduced.ConvertAll<object>(Told).GetRange(0, Math.Min(IssuesListed, introduced.Count)) }, { "introduced_total", introduced.Count },
                { "resolved_total", resolved }, { "preexisting", old.ConvertAll<object>(Told).GetRange(0, Math.Min(5, old.Count)) }, { "preexisting_total", old.Count }
            };
        }

        private static Dictionary<string, object> Count(int before, int after, int moved)
        {
            return new Dictionary<string, object> { { "before", before }, { "after", after }, { "moved", moved } };
        }

        private static object Told(PreviewIssue issue)
        {
            Dictionary<string, object> item = new Dictionary<string, object>
            {
                { "code", issue.Code }, { "severity", issue.Severity }, { "message", issue.Message }, { "start", R(issue.Start) }, { "end", R(issue.End) }, { "event_ids", issue.Ids }
            };
            if (issue.Track >= 0) item["track_index"] = issue.Track;
            if (issue.Step >= 0) item["step"] = issue.Step;
            return item;
        }

        private static Dictionary<string, object> Listed(string change, PreviewEvent ev, object before, object after)
        {
            Dictionary<string, object> item = new Dictionary<string, object> { { "change", change }, { "event_id", ev.Label }, { "steps", ev.MadeBy >= 0 && ev.Steps.Count == 0 ? new List<int> { ev.MadeBy } : ev.Steps } };
            if (before != null) item["before"] = before;
            if (after != null) item["after"] = after;
            return item;
        }

        private static bool Same(List<PreviewEffect> a, List<PreviewEffect> b)
        {
            if (a.Count != b.Count) return false;
            for (int i = 0; i < a.Count; i++) if (a[i].Name != b[i].Name) return false;
            return true;
        }

        // The event's values as get_project gives them; only those that differ from `other` when it is given. track -1: left out.
        private Dictionary<string, object> State(PreviewEvent ev, PreviewEvent other, int track)
        {
            Dictionary<string, object> state = new Dictionary<string, object>();
            if (track >= 0) state["track_index"] = track;
            if (other == null || ev.Start != other.Start) state["start"] = R(ev.Start);
            if (other == null || ev.Length != other.Length) state["duration"] = R(ev.Length);
            if (other == null || ev.Offset != other.Offset || ev.Rate != other.Rate || !ev.OffsetKnown) state["offset"] = ev.OffsetKnown ? (object)Math.Round(SourceOffset(ev), 7) : null;
            if (other == null || ev.Rate != other.Rate) state["playback_rate"] = ev.Rate;
            if (other == null || ev.Mute != other.Mute) state["mute"] = ev.Mute;
            if (other == null || ev.Shown != other.Shown || ev.ShownKnown != other.ShownKnown) state["fade_in"] = ev.ShownKnown ? (object)R(ev.Shown) : null;
            if (other == null || ev.FadeOut != other.FadeOut) state["fade_out"] = R(ev.FadeOut);
            if (other == null && !String.IsNullOrEmpty(ev.Name)) state["name"] = ev.Name;
            if (other != null && ev.Chain != null && other.Chain != null && !Same(ev.Chain, other.Chain)) state["effects"] = ev.Chain.ConvertAll(delegate (PreviewEffect item) { return item.Name; });
            return state;
        }
    }
}
