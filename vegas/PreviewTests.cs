using System;
using System.Collections.Generic;
using System.Web.Script.Serialization;

namespace CutBridge.VegasConnector
{
    // Offline checks of the vegas_batch forecast (Preview.cs). The expected fades, lengths and splits are values read back from VEGAS 23
    // build 302 on 2026-12-23, not assumptions; scripts/verify-preview.py compares forecasts with real edits in VEGAS itself.
    internal static class PreviewTests
    {
        private static int checks;
        private static void Assert(bool value, string label) { checks++; if (!value) throw new Exception(label); }
        private static void Equal(object expected, object actual, string label)
        {
            checks++;
            string a = Convert.ToString(expected, System.Globalization.CultureInfo.InvariantCulture), b = Convert.ToString(actual, System.Globalization.CultureInfo.InvariantCulture);
            if (a != b) throw new Exception(label + ": expected " + a + ", got " + b);
        }

        // VEGAS as a forecast may read it: a few files, plug-ins and chains.
        private sealed class Facts : PreviewFacts
        {
            internal Dictionary<string, PreviewMedia> Files = new Dictionary<string, PreviewMedia>();
            internal Dictionary<long, List<string>> Chains = new Dictionary<long, List<string>>();
            internal HashSet<long> Cropped = new HashSet<long>(), Ramped = new HashSet<long>();
            internal string Closing; internal double SourceSeconds = 12; internal bool Still;
            internal int Reads;
            internal override PreviewSource Source(long eventId)
            { Assert(eventId > 0, "a source is asked of an event VEGAS has"); Reads++; return new PreviewSource { Seconds = SourceSeconds, Video = eventId < 1000, Path = "a.mp4", Width = 1920, Height = 1080, Image = Still }; }
            internal override PreviewMedia Media(string path) { PreviewMedia media; if (!Files.TryGetValue(path, out media)) throw new ArgumentException("Input file not found: " + path); return media; }
            internal override string ClosingMedia(string action) { return Closing; }
            internal override string PlugIn(string kind, string name, string preset, object[] parameters, double duration, bool allowHeavy)
            { return name == "Glow" || name == "Cross Effect" ? preset == "none such" ? "no preset" : null : "No installed " + kind + " plug-in named '" + name + "'."; }
            internal override string Generator(string name, string preset, object[] parameters, double duration) { return null; }
            internal override List<string> EventChain(long eventId) { List<string> chain; return Chains.TryGetValue(eventId, out chain) ? chain : new List<string>(); }
            internal override List<string> TrackChain(int liveIndex) { return new List<string> { "Track EQ" }; }
            internal override string SetEffect(Dictionary<string, object> p, long eventId, int liveTrack, int liveIndex) { LastEffect = liveTrack + "/" + liveIndex; return null; }
            internal string LastEffect;
            internal override string SetGenerator(Dictionary<string, object> p, long eventId) { return null; }
            internal override bool PanCropSet(long eventId) { return Cropped.Contains(eventId); }
            internal override bool RampSet(long eventId) { return Ramped.Contains(eventId); }
        }

        private static readonly JavaScriptSerializer Json = new JavaScriptSerializer { MaxJsonLength = 64 * 1048576 };
        private static Dictionary<string, object> D(string json) { return (Dictionary<string, object>)Json.DeserializeObject(json.Replace('\'', '"')); }

        private static long Sec(double seconds) { return StepRules.Ticks(seconds); }
        private static PreviewEvent Ev(long id, double start, double length, long group = 0, bool video = true, double offset = 0)
        { return new PreviewEvent { Id = id, Start = Sec(start), Length = Sec(length), Group = group, Video = video, Offset = Sec(offset), Name = "e" + id }; }
        private static PreviewTrack Track(bool video, params PreviewEvent[] events)
        { return new PreviewTrack { Video = video, Live = 0, Name = video ? "V" : "A", Events = new List<PreviewEvent>(events) }; }
        private static PreviewProject Project(double fps, params PreviewTrack[] tracks)
        {
            PreviewProject project = new PreviewProject { Fps = fps, QuickFade = 100000 };
            project.Tracks.AddRange(tracks);
            for (int i = 0; i < tracks.Length; i++) tracks[i].Live = i;
            return Measure(project);
        }
        private static PreviewProject Measure(PreviewProject project)
        {
            foreach (PreviewTrack track in project.Tracks) foreach (PreviewEvent ev in track.Events) project.Length = Math.Max(project.Length, ev.Start + ev.Length);
            foreach (long time in project.Markers) project.Length = Math.Max(project.Length, time);
            foreach (long time in project.Captions) project.Length = Math.Max(project.Length, time);
            foreach (long[] region in project.Regions) project.Length = Math.Max(project.Length, region[0] + region[1]);
            return project;
        }

        // steps: "action {json params}" pairs.
        private static Dictionary<string, object> Run(PreviewProject project, PreviewFacts facts, params string[] steps)
        {
            List<string> actions = new List<string>(); List<Dictionary<string, object>> parameters = new List<Dictionary<string, object>>(); List<string> before = new List<string>();
            foreach (string step in steps)
            {
                int at = step.IndexOf(' '); actions.Add(step.Substring(0, at)); parameters.Add(D(step.Substring(at + 1))); before.Add(Json.Serialize(parameters[parameters.Count - 1]));
            }
            Dictionary<string, object> result = new Projection(project, facts ?? new Facts()).Run(actions, parameters);
            for (int i = 0; i < parameters.Count; i++) Assert(Json.Serialize(parameters[i]) == before[i], "a forecast leaves the request as it was");
            string encoded = Json.Serialize(result);        // what the reply carries, read back as Python will
            return (Dictionary<string, object>)Json.DeserializeObject(encoded);
        }
        private static object At(object value, string path)
        {
            foreach (string part in path.Split('.'))
            {
                object[] list = value as object[]; int index;
                if (list != null) { index = Int32.Parse(part); if (index >= list.Length) return null; value = list[index]; continue; }
                Dictionary<string, object> map = value as Dictionary<string, object>;
                if (map == null || !map.TryGetValue(part, out value)) return null;
            }
            return value;
        }
        private static Dictionary<string, object> Listed(Dictionary<string, object> result, string id)
        {
            foreach (object raw in (object[])At(result, "events.listed")) { Dictionary<string, object> item = (Dictionary<string, object>)raw; if ((string)item["event_id"] == id) return item; }
            return null;
        }
        private static string Codes(Dictionary<string, object> result, string which)
        {
            List<string> codes = new List<string>();
            foreach (object item in (object[])At(result, "issues." + which)) codes.Add((string)((Dictionary<string, object>)item)["code"]);
            return String.Join(",", codes.ToArray());
        }
        private static void Blocked(Dictionary<string, object> result, int step, string text, string label)
        {
            Equal("blocked", result["verdict"], label + " verdict"); Equal(step, At(result, "blocked_step.index"), label + " step");
            string reason = (string)At(result, "blocked_step.reason");
            Assert(reason.IndexOf(text, StringComparison.OrdinalIgnoreCase) >= 0, label + ": " + reason);
            Assert(At(result, "duration.after") == null && !result.ContainsKey("events") && !result.ContainsKey("preview_id"), label + ": a blocked forecast gives no result to act on");
        }

        private static PreviewProject Reference(double firstDb, double secondDb, int firstCurve = 4, int secondCurve = 4, double fps = 30)
        {
            PreviewTrack audio = Track(false, Ev(1001, 0, 3, 1, false), Ev(1002, 5, 3, 2, false));
            audio.Envelopes.Add(new PreviewEnvelope { Volume = true, Points = new List<PreviewPoint> {
                new PreviewPoint { X = 0, Y = 1, Curve = 4 }, new PreviewPoint { X = Sec(3), Y = OutputRules.Linear(firstDb), Curve = firstCurve }, new PreviewPoint { X = Sec(5), Y = OutputRules.Linear(secondDb), Curve = secondCurve } } });
            PreviewProject project = Project(fps, Track(true, Ev(1, 0, 3, 1), Ev(2, 5, 3, 2)), audio);
            project.Markers.Add(Sec(6));
            return Measure(project);
        }

        private static void ReferenceEdit()
        {
            Dictionary<string, object> result = Run(Reference(-3, -12), null, "ripple {'start':4,'close_gap':true}");
            Blocked(result, 0, "incompatible envelope points at 3 s and 5 s", "levels that differ");
            Blocked(Run(Reference(-3, -3, 4, 1), null, "ripple {'start':4,'close_gap':true}"), 0, "different values or curves", "curves that differ");
            result = Run(Reference(-3, -3), null, "ripple {'start':4,'close_gap':true}");
            Equal("ready", result["verdict"], "equal points"); Equal(8, At(result, "duration.before"), "length before"); Equal(6, At(result, "duration.after"), "length after");
            Equal(3, At(Listed(result, "2"), "after.start"), "picture moved"); Equal(3, At(Listed(result, "1002"), "after.start"), "sound moved");
            Assert(Listed(result, "1") == null && Listed(result, "1001") == null, "the first pair is not listed");
            Equal(1, At(result, "markers.moved"), "marker moved"); Equal("3/2", At(result, "envelopes.0.points_before") + "/" + At(result, "envelopes.0.points_after"), "edge points become one");
            Equal(1, At(result, "issues.resolved_total"), "the gap is resolved"); Equal(0, At(result, "issues.introduced_total"), "nothing new");
            Equal(-2, At(result, "moves.0.shift_seconds"), "the move is told"); Equal(2, At(result, "moves.0.events"), "both events move");
        }

        private static void SplitsAndReferences()
        {
            Facts facts = new Facts();
            Dictionary<string, object> result = Run(Project(30, Track(true, Ev(1, 0, 6, 0, true, 1))), facts, "split_event {'event_id':'1','position':2}", "split_event {'event_id':'$0.0','position':4}", "delete_event {'event_id':'$0.0'}");
            Equal("ready", result["verdict"], "split, split right, delete the middle"); Equal(2, At(result, "event_count.after"), "two parts left");
            Equal("$1.0", At(result, "events.listed.0.event_id"), "the last part is named by its step"); Equal(4, At(result, "events.listed.0.after.start"), "its start");
            Equal(5, At(result, "events.listed.0.after.offset"), "its source position"); Equal(1, At(result, "events.created"), "a part made and deleted is not listed as made");
            Equal("gap", Codes(result, "introduced"), "the hole"); Equal(2, At(result, "issues.introduced.0.step"), "the step that made the hole");
            Equal(0, facts.Reads, "a split reads no media");
            Blocked(Run(Project(30, Track(true, Ev(1, 0, 6))), null, "split_event {'event_id':'1','position':2}", "delete_event {'event_id':'$0.0'}", "delete_event {'event_id':'$0.0'}"), 2, "was deleted by step 1", "a second delete");
            Blocked(Run(Project(30, Track(true, Ev(1, 0, 6))), null, "delete_event {'event_id':'1'}", "edit_event {'event_id':'1','mute':true}"), 1, "was deleted by step 0", "an edit after a delete");
            Blocked(Run(Project(30, Track(true, Ev(1, 0, 6))), null, "split_event {'event_id':'1','position':6}"), 0, "strictly inside", "a split at the end");
            Blocked(Run(Project(30, Track(true, Ev(1, 0, 6))), null, "delete_event {'event_id':'77'}"), 0, "no longer exists", "an unknown ID");
            Blocked(Run(Project(30, Track(true, Ev(1, 0, 6))), null, "delete_event {'event_id':'$0.0'}"), 0, "must name an earlier step", "a reference to itself");
            Blocked(Run(Project(30, Track(true, Ev(1, 0, 6))), null, "split_event {'event_id':'1','position':2}", "delete_event {'event_id':'$0.1'}"), 1, "names event 1 of step 0", "a reference past the end");
            PreviewEvent locked = Ev(1, 0, 6); locked.Locked = true;
            Blocked(Run(Project(30, Track(true, locked)), null, "split_event {'event_id':'1','position':2}"), 0, "locked", "a locked event");
            // Skipped after a wall, and told so.
            result = Run(Project(30, Track(true, Ev(1, 0, 6))), null, "split_event {'event_id':'1','position':9}", "delete_event {'event_id':'1'}");
            Equal("blocked/not_evaluated", At(result, "steps.0.status") + "/" + At(result, "steps.1.status"), "after a wall"); Equal(1, result["steps_not_evaluated"], "counted");
        }

        // Read back from VEGAS on 2026-12-23: start, length, fade-in and fade-out of both parts of a picture (5+3 s, fades 0.5/0.4) cut at 6.2 s, and of its sound.
        private static void SplitFades()
        {
            foreach (bool video in new bool[] { true, false })
            {
                PreviewEvent ev = Ev(video ? 1 : 1001, 5, 3, 0, video, 2); ev.FadeIn = Sec(0.5); ev.FadeOut = Sec(0.4); ev.Mute = true;
                Dictionary<string, object> result = Run(Project(30, Track(video, ev)), null, "split_event {'event_id':'" + ev.Id + "','position':6.2}");
                Dictionary<string, object> left = Listed(result, ev.Id.ToString()), right = Listed(result, "$0.0");
                Equal("1.2", At(left, "after.duration"), "left length"); Equal(video ? 0 : 0.01, At(left, "after.fade_out"), "left fade-out"); Assert(At(left, "after.fade_in") == null, "the left part keeps its fade-in");
                Equal("6.2/1.8/3.2", At(right, "after.start") + "/" + Convert.ToString(At(right, "after.duration"), System.Globalization.CultureInfo.InvariantCulture) + "/" + At(right, "after.offset"), "right part");
                Equal(video ? 0 : 0.01, At(right, "after.fade_in"), "right fade-in"); Equal(0.4, At(right, "after.fade_out"), "the right part keeps the fade-out"); Equal(true, At(right, "after.mute"), "and the mute");
            }
        }

        // Seven sounds read back from VEGAS on 2026-12-23: only a changed source position brings the quick fade, and only where the fade is shorter.
        private static void QuickFades()
        {
            Func<double, double, double, string, string> shown = delegate (double offset, double fadeIn, double fadeOut, string edit)
            {
                PreviewEvent sound = Ev(1001, 0, 2, 0, false, offset); sound.FadeIn = Sec(fadeIn); sound.FadeOut = Sec(fadeOut);
                Facts facts = new Facts(); facts.Files["C:\\b.wav"] = File(true, -1, 40);
                Dictionary<string, object> item = Listed(Run(Project(30, Track(false, sound)), facts, edit.Split('|')), "1001") ?? new Dictionary<string, object>();
                return Convert.ToString(At(item, "after.fade_in") ?? fadeIn, System.Globalization.CultureInfo.InvariantCulture) + "/" + Convert.ToString(At(item, "after.fade_out") ?? fadeOut, System.Globalization.CultureInfo.InvariantCulture);
            };
            Equal("0.01/0.01", shown(1, 0, 0, "edit_event {'event_id':'1001','offset':2}"), "a new offset");
            Equal("0.5/0.4", shown(1, 0.5, 0.4, "edit_event {'event_id':'1001','offset':2}"), "longer fades stay"); Equal("0.01/0.01", shown(1, 0.005, 0, "edit_event {'event_id':'1001','offset':2}"), "a shorter one grows");
            Equal("0/0", shown(1, 0, 0, "edit_event {'event_id':'1001','offset':1}"), "the same offset"); Equal("0/0", shown(0, 0, 0, "set_event_speed {'event_id':'1001','rate':0.5}"), "a speed from the file's start");
            Equal("0.01/0.01", shown(1, 0, 0, "set_event_speed {'event_id':'1001','rate':0.5}"), "a speed further in"); Equal("0/0", shown(1, 0, 0, "edit_event {'event_id':'1001','duration':1.5}"), "a length alone");
            Equal("0/0", shown(1, 0, 0, "edit_event {'event_id':'1001','offset':3,'fade_in':0,'fade_out':0}"), "fades given with the offset win");
            Equal("0.01/0.01", shown(1, 0, 0, "replace_media {'items':[{'event_id':'1001','path':'C:\\\\b.wav','offset':1}]}"), "another file at the same offset: its take started at 0");
        }

        // A track hides the black under it only when it is visible, at a level above 0 and in normal mode: a step that changes one leaves the others.
        private static void Backdrops()
        {
            Func<bool, double, bool, string, bool> covers = delegate (bool mute, double level, bool blends, string edit)
            {
                PreviewTrack track = Track(true, Ev(1, 0, 3)); track.Mute = mute; track.Level = level; track.Blends = blends;
                Run(Project(30, track), null, "set_track_motion {'track_index':0," + edit + "}");
                return track.Covers;
            };
            Assert(!covers(false, 0, true, "'composite_mode':'normal'"), "normal mode at level 0 still shows nothing");
            Assert(!covers(true, 1, true, "'composite_mode':'normal'"), "a muted track covers nothing");
            Assert(covers(false, 0, false, "'composite_level':1"), "raised from 0 it covers again");
            Assert(covers(false, 1, true, "'composite_mode':'normal'"), "back to normal it covers");
            Assert(!covers(false, 1, false, "'composite_level':0"), "at level 0 it covers no more");
            Assert(!covers(false, 1, false, "'composite_mode':'screen'"), "a blend mode lets the black through");
        }

        // The automatic crossfade, row by row as VEGAS showed it (work of 2026-12-23): the later event's fade-in is the overlap.
        private static void Crossfades()
        {
            Func<double, double, string, string> shown = delegate (double firstLength, double fadeIn, string edit)
            {
                PreviewEvent second = Ev(2, 4, 3); second.FadeIn = Sec(fadeIn);
                Dictionary<string, object> result = Run(Project(30, Track(true, Ev(1, 0, firstLength), second)), null, edit.Split('|'));
                object value = At(Listed(result, "2"), "after.fade_in");
                return result["verdict"] + " " + (value == null ? "unchanged" : Convert.ToString(value, System.Globalization.CultureInfo.InvariantCulture));
            };
            Equal("ready 0.7", shown(3, 0, "edit_event {'event_id':'1','duration':4.7}"), "the first one stretched over it");
            Equal("ready 0.2", shown(3, 0, "edit_event {'event_id':'1','duration':4.7}|edit_event {'event_id':'1','duration':4.2}"), "and shortened");
            Equal("ready unchanged", shown(3, 0, "edit_event {'event_id':'1','duration':4.7}|edit_event {'event_id':'1','duration':3}"), "and back");
            Equal("ready 0.5", shown(3, 0, "edit_event {'event_id':'2','start':2.5}"), "moved onto the first");
            Equal("ready 0.5", shown(3, 0, "edit_event {'event_id':'2','start':2.5,'fade_in':0}"), "a fade-in given does not show under an overlap");
            Equal("ready 0.4", shown(3, 1, "edit_event {'event_id':'2','start':2.6}"), "a longer own fade is hidden");
            Equal("ready unchanged", shown(3, 1, "edit_event {'event_id':'2','start':2.6}|edit_event {'event_id':'2','start':4}"), "and comes back");
            Equal("ready 0.2", shown(3, 1, "edit_event {'event_id':'2','start':2.6,'fade_in':0.2}|edit_event {'event_id':'2','start':4}"), "with the value written meanwhile");
            // Overlapping when the forecast starts: the own fade is hidden, so what comes back is unknown and said so.
            PreviewEvent over = Ev(2, 2, 3); over.FadeIn = Sec(1);
            Dictionary<string, object> parted = Run(Project(30, Track(true, Ev(1, 0, 3), over)), null, "edit_event {'event_id':'2','start':4}");
            Equal("partial", parted["verdict"], "parting an overlap found in place"); Assert(((Dictionary<string, object>)Listed(parted, "2")["after"]).ContainsKey("fade_in") && At(Listed(parted, "2"), "after.fade_in") == null, "the fade is null, not guessed");
            over = Ev(2, 2, 3); over.FadeIn = Sec(1);
            Dictionary<string, object> gone = Run(Project(30, Track(true, Ev(1, 0, 3), over)), null, "delete_event {'event_id':'1'}");
            Assert(Listed(gone, "2") != null, "a neighbour that loses its overlap is listed, though no step names it");
            // Three stacked: the longest overlap wins; the same start: the longer event shows the shorter one's length.
            PreviewEvent b = Ev(2, 4, 3), c = Ev(3, 8, 3);
            Dictionary<string, object> stacked = Run(Project(30, Track(true, Ev(1, 0, 3), b, c)), null, "edit_event {'event_id':'2','start':2}", "edit_event {'event_id':'3','start':2.5}");
            Equal("1/2.5", At(Listed(stacked, "2"), "after.fade_in") + "/" + Convert.ToString(At(Listed(stacked, "3"), "after.fade_in"), System.Globalization.CultureInfo.InvariantCulture), "three stacked events");
            Equal("overlap,overlap", Codes(stacked, "introduced"), "each overlap is told once");
            Dictionary<string, object> inside = Run(Project(30, Track(true, Ev(1, 0, 6), Ev(2, 8, 1))), null, "edit_event {'event_id':'2','start':2}");
            Equal("partial", inside["verdict"], "an event placed inside another"); Equal("event_inside_another", Codes(inside, "introduced"), "is a problem");
            // Overlapping pairs that move together keep what they show.
            over = Ev(2, 2, 3); over.FadeIn = Sec(1);
            Equal("ready", Run(Project(30, Track(true, Ev(1, 0, 3), over)), null, "ripple {'start':0,'delta':1}")["verdict"], "a crossfaded pair moves whole");
            PreviewProject manual = Project(30, Track(true, Ev(1, 0, 3), Ev(2, 4, 3))); manual.AutoCrossfade = false;
            Equal("partial", Run(manual, null, "edit_event {'event_id':'2','start':2.5}")["verdict"], "automatic crossfades off: not measured, so not claimed");
        }

        private static void GroupsAndSync()
        {
            PreviewProject project = Project(30, Track(true, Ev(1, 0, 6, 5)), Track(false, Ev(1001, 0, 6, 5, false)));
            Dictionary<string, object> result = Run(project, null, "edit_event {'event_id':'1','start':1}");
            Equal("ready", result["verdict"], "moving a picture alone is possible"); Assert(Codes(result, "introduced").Contains("group_out_of_sync"), "and its sound is told to stay behind");
            project = Project(30, Track(true, Ev(1, 0, 6, 5)), Track(false, Ev(1001, 0, 6, 5, false)));
            result = Run(project, null, "split_event {'event_id':'1','position':3}", "split_event {'event_id':'1001','position':3}", "ripple {'start':3,'delta':1}");
            Equal("ready", result["verdict"], "split both, insert a second"); Equal("gap", Codes(result, "introduced"), "in step after it"); Equal(7, At(result, "duration.after"), "one second longer");
            project = Project(30, Track(true, Ev(1, 0, 6, 5)), Track(false, Ev(1001, 0, 6, 5, false)));
            result = Run(project, null, "split_event {'event_id':'1','position':3}", "split_event {'event_id':'1001','position':3}", "ripple {'start':3,'delta':1}", "ripple {'start':3.5,'close_gap':true}");
            Equal("6/0", At(result, "duration.after") + "/" + At(result, "issues.introduced_total"), "inserted and closed again: nothing is left"); Equal(4, At(result, "event_count.after"), "four parts");
            Assert(At(Listed(result, "$0.0"), "after.start").ToString() == "3", "the right part is back");
            project = Project(30, Track(true, Ev(1, 0, 6, 5)), Track(false, Ev(1001, 0, 6, 5, false)));
            Blocked(Run(project, null, "split_event {'event_id':'1','position':3}", "ripple {'start':3,'delta':1,'track_indices':[0]}"), 1, "$0.0 (e1) on track 0, which would move", "a grouped sound that would stay");
            project = Project(30, Track(true, Ev(1, 0, 6, 5)), Track(false, Ev(1001, 0, 6, 5, false)));
            Equal("ready", Run(project, null, "set_event_speed {'event_id':'1','rate':0.5,'include_group':true}")["verdict"], "both slowed");
            project = Project(30, Track(true, Ev(1, 0, 6, 5)), Track(false, Ev(1001, 0, 6, 5, false)));
            Assert(Codes(Run(project, null, "set_event_speed {'event_id':'1','rate':0.5}"), "introduced") == "group_out_of_sync", "one slowed alone");
        }

        private static void FrameRates()
        {
            foreach (double fps in new double[] { 24000 / 1001.0, 24, 25, 30000 / 1001.0, 30, 50, 60000 / 1001.0, 60 })
            {
                // 200 frames in three cuts, each time rounded to 6 decimals as an agent sends it; insert 7 frames at the second cut, then close them.
                Func<int, double> at = delegate (int n) { return Math.Round(n / fps, 6); };
                PreviewProject project = Project(fps, Track(true, Ev(1, 0, at(200))));
                string cut = at(61).ToString("R", System.Globalization.CultureInfo.InvariantCulture), third = at(143).ToString("R", System.Globalization.CultureInfo.InvariantCulture);
                string insert = at(7).ToString("R", System.Globalization.CultureInfo.InvariantCulture), middle = at(64).ToString("R", System.Globalization.CultureInfo.InvariantCulture);
                Dictionary<string, object> result = Run(project, null, "split_event {'event_id':'1','position':" + cut + "}", "split_event {'event_id':'$0.0','position':" + third + "}",
                    "ripple {'start':" + cut + ",'delta':" + insert + "}", "ripple {'start':" + middle + ",'close_gap':true}");
                string label = fps.ToString("0.###", System.Globalization.CultureInfo.InvariantCulture) + " fps";
                Equal("ready", result["verdict"], label); Equal(at(200), At(result, "duration.after"), label + ": exactly the length it had");
                Equal(at(61), At(Listed(result, "$0.0"), "after.start"), label + ": the cut is back to the tick"); Equal(0, At(result, "issues.introduced_total"), label + ": no sliver of a gap or an overlap");
                Equal(at(143), At(Listed(result, "$1.0"), "after.start"), label + ": the second cut too");
                // A time read back and rounded to milliseconds still names the edge: half a frame of tolerance, as in the edit.
                project = Project(fps, Track(true, Ev(1, 0, at(61)), Ev(2, at(90), 2)));
                double rounded = Math.Round(at(90), 3);
                result = Run(project, null, "ripple {'start':" + rounded.ToString("R", System.Globalization.CultureInfo.InvariantCulture) + ",'close_gap':true}");
                Equal(at(61), At(Listed(result, "2"), "after.start"), label + ": closed from a rounded time");
            }
            Equal(12345679, StepRules.Ticks(1.23456785 + 1e-9), "half a tick rounds up"); Equal(0, StepRules.Ticks(0), "zero");
        }

        private static void ProjectEnd()
        {
            PreviewProject project = Project(30, Track(true, Ev(1, 0, 3)), Track(false, Ev(1001, 0, 3, 0, false)));
            project.Regions.Add(new long[] { Sec(30), Sec(5) }); Measure(project);
            Equal("35/35", At(Run(project, null, "delete_event {'event_id':'1'}"), "duration.before") + "/" + At(Run(project, null, "edit_event {'event_id':'1001','mute':true}"), "duration.after"), "a region past the last event sets the length");
            // The points a duck keeps depend on the length the earlier steps give the project.
            project = Project(30, Track(false, Ev(1001, 0, 10, 0, false)));
            Dictionary<string, object> result = Run(project, null, "edit_event {'event_id':'1001','duration':4}",
                "set_audio {'track_index':0,'trim_to_project':true,'envelope':[{'time':0.85,'volume_db':0},{'time':1,'volume_db':-12},{'time':2,'volume_db':-12},{'time':2.8,'volume_db':0},{'time':6.85,'volume_db':0},{'time':7,'volume_db':-12},{'time':8,'volume_db':0}]}");
            Assert(((string)At(result, "steps.1.effect")).Contains("1 ducked passage"), "one of two passages is left: " + At(result, "steps.1.effect"));
            Equal(6, At(result, "envelopes.0.points_after"), "the point at 0 s, the four of the first passage and the level reached at the end (TrimDuck, as in the edit)");
            Blocked(Run(Project(30, Track(false, Ev(1001, 0, 3, 0, false))), null, "set_audio {'track_index':0,'trim_to_project':true,'envelope':[{'time':6.85,'volume_db':0},{'time':7,'volume_db':-12}]}"), 0, "No speech falls inside", "speech after the end");
            Blocked(Run(Reference(-3, -3), null, "set_audio {'track_index':1,'envelope':[{'time':0,'volume_db':0}]}"), 0, "replace_envelope", "automation in place");
            Blocked(Run(Reference(-3, -3), null, "set_audio {'track_index':0,'volume_db':-6}"), 0, "the audio tracks are 1", "a video track");
            Blocked(Run(Reference(-3, -3), null, "set_audio {'track_index':1,'replace_envelope':true,'envelope':[{'time':0,'volume_db':9}]}"), 0, "outside the envelope range", "a level VEGAS cannot hold");
            // VEGAS reports a length this forecast does not reproduce: it says so instead of giving a number.
            project = Project(30, Track(true, Ev(1, 0, 3))); project.Length = Sec(99);
            Assert(At(Run(project, null, "edit_event {'event_id':'1','duration':2}"), "duration.after") == null, "an unexplained length is not forecast");
        }

        private static PreviewMedia File(bool pooled, double video, double audio, int width = 1920, int height = 1080)
        {
            return new PreviewMedia { Pooled = pooled, Video = video < 0 ? null : new PreviewSource { Video = true, Seconds = video, Path = "x.mp4", Width = width, Height = height },
                Audio = audio < 0 ? null : new PreviewSource { Seconds = audio, Path = "x.mp4" } };
        }

        private static void Clips()
        {
            Facts facts = new Facts(); facts.Files["C:\\a.mp4"] = File(true, 12, 12); facts.Files["C:\\new.mp4"] = File(false, 12, 12); facts.Files["C:\\odd.bin"] = new PreviewMedia { Read = false };
            facts.Files["C:\\music.wav"] = File(true, -1, 40);
            // Tracks as VEGAS made them on 2026-12-23: missing ones at the end, an inserted one shifts the others, a generated one goes where asked.
            Dictionary<string, object> result = Run(Project(30), facts, "add_clips {'clips':[{'path':'C:\\\\a.mp4','start':0,'duration':3,'video_track':2,'audio_track':1}]}");
            Equal("ready", result["verdict"], "a file VEGAS has open"); Equal(5, At(result, "track_count.after"), "five tracks");
            string made = ""; foreach (object item in (object[])At(result, "tracks.created")) made += At(item, "track_index") + (string)At(item, "type") + ";";
            Equal("0video;1video;2video;3audio;4audio;", made, "their order"); Equal("2/4", At(Listed(result, "$0.0"), "after.track_index") + "/" + At(Listed(result, "$0.1"), "after.track_index"), "picture first, then sound");
            result = Run(Project(30, Track(true, Ev(1, 0, 3)), Track(false)), facts, "add_clips {'clips':[{'path':'C:\\\\a.mp4','start':0,'duration':3,'include_audio':false}],'insert_video_track':0}", "add_adjustment_track {'name':'x'}", "edit_event {'event_id':'1','mute':true}");
            Equal("1", At(Listed(result, "$0.0"), "after.track_index"), "an adjustment track on top shifts the clip"); Equal("adjustment", ((string)At(result, "steps.1.effect")).Contains("adjustment") ? "adjustment" : "", "told");
            result = Run(Project(30, Track(true)), facts, "add_clips {'clips':[{'path':'C:\\\\new.mp4','start':0,'duration':3}]}");
            Equal("partial", result["verdict"], "a file VEGAS has not opened"); Equal(3, At(result, "duration.after"), "its place is still forecast");
            Blocked(Run(Project(30, Track(true)), facts, "add_clips {'clips':[{'path':'C:\\\\a.mp4','start':0,'duration':13}]}"), 0, "beyond source duration", "more than the file holds");
            Blocked(Run(Project(30, Track(true)), facts, "add_clips {'clips':[{'path':'C:\\\\new.mp4','start':0,'duration':13}]}"), 0, "beyond source duration", "the same from ffprobe, well past the end");
            Equal("partial", Run(Project(30, Track(true)), facts, "add_clips {'clips':[{'path':'C:\\\\new.mp4','start':0,'duration':12.02}]}")["verdict"], "within a frame of ffprobe's end: not decided");
            Blocked(Run(Project(30, Track(true)), facts, "add_clips {'clips':[{'path':'C:\\\\gone.mp4','start':0,'duration':1}]}"), 0, "not found", "a missing file");
            Blocked(Run(Project(30, Track(true)), facts, "add_clips {'clips':[{'path':'C:\\\\music.wav','start':0,'duration':1}],'insert_video_track':0}"), 0, "at least one clip with a video stream", "a new picture track for a sound");
            // Nobody knows what the file holds: every later step is checked against what is known, never refused or accepted for sure.
            result = Run(Project(30, Track(true, Ev(1, 0, 3))), facts, "add_clips {'clips':[{'path':'C:\\\\odd.bin','start':5,'duration':3}]}", "edit_event {'event_id':'$0.0','mute':true}", "ripple {'start':4,'close_gap':true}", "edit_event {'event_id':'1','mute':true}");
            Equal("partial/partial/partial/partial", At(result, "steps.0.status") + "/" + At(result, "steps.1.status") + "/" + At(result, "steps.2.status") + "/" + At(result, "steps.3.status"), "doubt spreads to what follows");
            Assert(At(result, "duration.after") == null && At(result, "event_count.after") == null, "no length and no count are claimed"); Assert(((string)At(result, "steps.2.unverified.1")).Contains("would refuse"), "a refusal on the known part is told as such");
            // Replacing media: checked whole before anything is touched.
            result = Run(Project(30, Track(true, Ev(1, 0, 3), Ev(2, 4, 3))), facts, "replace_media {'items':[{'event_id':'1','path':'C:\\\\a.mp4','offset':2}]}");
            Equal("ready 2", result["verdict"] + " " + At(Listed(result, "1"), "after.offset"), "the same picture size");
            facts.Files["C:\\small.mp4"] = File(true, 12, -1, 1280, 720);
            Equal("partial", Run(Project(30, Track(true, Ev(1, 0, 3))), facts, "replace_media {'items':[{'event_id':'1','path':'C:\\\\small.mp4'}]}")["verdict"], "another picture size: VEGAS rescales the box");
            Blocked(Run(Project(30, Track(false, Ev(1001, 0, 3, 0, false))), facts, "replace_media {'items':[{'event_id':'1001','path':'C:\\\\small.mp4'}]}"), 0, "no audio stream", "a silent file under a sound");
        }

        private static void EffectsAndTitles()
        {
            Facts facts = new Facts(); facts.Chains[1] = new List<string> { "Glow", "Blur" };
            Dictionary<string, object> result = Run(Project(30, Track(true, Ev(1, 0, 6))), facts, "add_effect {'event_id':'1','plugin':'Glow'}", "remove_effect {'event_id':'1','index':0,'plugin':'Glow'}",
                "set_effect {'event_id':'1','index':0,'plugin':'Blur','preset':'x'}", "set_effect {'event_id':'1','index':1,'plugin':'Glow','preset':'x'}", "edit_event {'event_id':'1','mute':true}");
            Equal("partial/ready/partial/partial/ready", At(result, "steps.0.status") + "/" + At(result, "steps.1.status") + "/" + At(result, "steps.2.status") + "/" + At(result, "steps.3.status") + "/" + At(result, "steps.4.status"), "effects are partial, what does not depend on them is not");
            Equal("0/1", facts.LastEffect, "the effect VEGAS has is checked at its own index"); Assert(((string)At(result, "steps.3.unverified.0")).Contains("does not exist in VEGAS yet"), "one made in the batch cannot be");
            Equal("partial", result["verdict"], "so the batch is partial"); Equal("Blur,Glow", String.Join(",", Array.ConvertAll((object[])At(Listed(result, "1"), "after.effects"), Convert.ToString)), "the chain it leaves");
            Blocked(Run(Project(30, Track(true, Ev(1, 0, 6))), facts, "remove_effect {'event_id':'1','index':1,'plugin':'Glow'}"), 0, "is Blur, not Glow", "a shifted chain");
            Blocked(Run(Project(30, Track(true, Ev(1, 0, 6))), facts, "add_effect {'event_id':'1','plugin':'Nothing'}"), 0, "No installed video plug-in", "an unknown plug-in");
            Dictionary<string, object> split = Run(Project(30, Track(true, Ev(1, 0, 6))), facts, "split_event {'event_id':'1','position':3}", "set_effect {'event_id':'$0.0','index':1,'plugin':'Blur','preset':'x'}");
            Equal("ready/partial", At(split, "steps.0.status") + "/" + At(split, "steps.1.status"), "the right part has the chain, not yet in VEGAS");
            result = Run(Project(30, Track(true, Ev(1, 0, 3), Ev(2, 3, 3))), facts, "set_transition {'event_id':'2','side':'in','plugin':'Cross Effect','duration':0.5}");
            Equal("partial", result["verdict"], "a transition"); Assert(((string)At(result, "steps.0.warnings.0")).Contains("No other event"), "without overlap is warned"); Equal("transition_without_overlap", Codes(result, "introduced"), "and listed");
            result = Run(Project(30, Track(true, Ev(1, 0, 3))), facts, "add_subtitles {'cues':[{'start':0.5,'duration':1,'text':'one'},{'start':1.5,'duration':1,'text':'two'}]}", "edit_event {'event_id':'$0.1','duration':0.8}");
            Equal("partial/ready", At(result, "steps.0.status") + "/" + At(result, "steps.1.status"), "subtitles are laid out by VEGAS; editing one is not in doubt");
            Equal("0", At(Listed(result, "$0.1"), "after.track_index"), "on a new top track"); Equal("CutBridge Subtitles", At(result, "tracks.created.0.name"), "named");
            Blocked(Run(Project(30, Track(true, Ev(1, 0, 3))), facts, "add_subtitles {'video_track':0,'cues':[{'start':0.5,'duration':1,'text':'one'}]}"), 0, "overlaps an event already on that track", "subtitles over a clip");
            facts.Closing = "refused while VEGAS closes media"; Blocked(Run(Project(30), facts, "add_generated {'kind':'solid','start':0,'duration':1}"), 0, "closes media", "a generator while VEGAS closes media");
        }

        private static void MotionAndRamps()
        {
            Facts facts = new Facts();
            Blocked(Run(Project(30, Track(true, Ev(1, 0, 3))), facts, "set_event_motion {'event_id':'1','keyframes':[{'time':1,'x':0,'y':0,'width':10,'height':10}]}"), 0, "at time 0", "a first keyframe after 0");
            facts.Cropped.Add(1);
            Blocked(Run(Project(30, Track(true, Ev(1, 0, 3))), facts, "set_event_motion {'event_id':'1','keyframes':[{'time':0,'x':0,'y':0,'width':10,'height':10}]}"), 0, "replace=true", "pan/crop in place");
            Equal("ready", Run(Project(30, Track(true, Ev(1, 0, 3))), facts, "split_event {'event_id':'1','position':1}", "set_event_motion {'event_id':'$0.0','replace':true,'keyframes':[{'time':0,'x':0,'y':0,'width':10,'height':10}]}")["verdict"], "replaced on a right part");
            facts.SourceSeconds = 5;
            Equal("ready", Run(Project(30, Track(true, Ev(1, 0, 3))), facts, "set_event_velocity {'event_id':'1','points':[{'time':0,'speed':1},{'time':3,'speed':2}]}")["verdict"], "a linear ramp that uses 4.5 of 5 s");
            Blocked(Run(Project(30, Track(true, Ev(1, 0, 3))), facts, "set_event_velocity {'event_id':'1','points':[{'time':0,'speed':2}]}"), 0, "needs the source up to 6 s", "6 of 5 s");
            Equal("partial", Run(Project(30, Track(true, Ev(1, 0, 3))), facts, "set_event_velocity {'event_id':'1','points':[{'time':0,'speed':1,'curve':'smooth'},{'time':3,'speed':2}]}")["verdict"], "a smooth curve that may or may not fit");
            Blocked(Run(Project(30, Track(true, Ev(1, 0, 3))), facts, "set_event_velocity {'event_id':'1','points':[{'time':0,'speed':-1}]}"), 0, "backwards past the start", "reverse from the start");
            facts.Ramped.Add(1);
            Equal("partial", Run(Project(30, Track(true, Ev(1, 0, 3))), facts, "split_event {'event_id':'1','position':1}")["verdict"], "a ramp cut in two");
            Blocked(Run(Project(30, Track(true, Ev(1, 0, 3))), facts, "set_event_speed {'event_id':'1','rate':4}"), 0, "beyond source duration", "four times the speed of a 5 s file");
            PreviewTrack moving = Track(true, Ev(1, 0, 3)); moving.HasMotion = true; moving.MotionKeys = new List<long> { 0, Sec(2) };
            Blocked(Run(Project(30, moving), facts, "set_track_motion {'track_index':0,'keyframes':[{'time':0,'x':0,'y':0,'width':10,'height':10}]}"), 0, "replace=true", "track motion in place");
            moving = Track(true, Ev(1, 0, 1), Ev(2, 1, 2)); moving.HasMotion = true; moving.MotionKeys = new List<long> { 0, Sec(2) };
            Blocked(Run(Project(30, moving), facts, "ripple {'start':1,'delta':1}"), 0, "track motion keyframes", "a ripple under track motion");
            moving = Track(true, Ev(1, 0, 1), Ev(2, 1, 2)); moving.MotionReadable = false;
            Equal("partial", Run(Project(30, moving), facts, "ripple {'start':1,'delta':1}")["verdict"], "track motion VEGAS would not show");
        }

        private static void Issues()
        {
            // A gap that was there stays the same gap when it moves; one that grows is told; a crossfade is a warning, not a problem.
            PreviewProject project = Project(30, Track(true, Ev(1, 0, 2), Ev(2, 2, 2), Ev(3, 6, 2)));
            Dictionary<string, object> result = Run(project, null, "ripple {'start':2,'delta':1}");
            Equal("gap/1", Codes(result, "introduced") + "/" + At(result, "issues.preexisting_total"), "the old gap moved, the new one is new"); Equal(0, At(result, "issues.introduced.0.step"), "made by the step");
            Equal("2/3", At(result, "issues.introduced.0.start") + "/" + At(result, "issues.introduced.0.end"), "its place");
            project = Project(30, Track(true, Ev(1, 0, 2), Ev(2, 3, 2)));
            result = Run(project, null, "edit_event {'event_id':'1','mute':false}", "edit_event {'event_id':'2','start':4}");
            Assert(Codes(result, "introduced") == "gap" && ((string)At(result, "issues.introduced.0.message")).Contains("1 s long before") && At(result, "issues.introduced.0.step").ToString() == "1", "a gap that grew says so");
            project = Project(30, Track(true, Ev(1, 0, 2), Ev(2, 2, 2)), Track(true, Ev(3, 0, 4)));
            Equal(0, At(Run(project, null, "delete_event {'event_id':'2'}"), "issues.introduced_total"), "a hole over another picture is no gap");
            project = Project(30, Track(true, Ev(1, 0, 2), Ev(2, 2, 2)));
            Equal("gap", Codes(Run(project, null, "edit_event {'event_id':'2','mute':true}"), "introduced"), "muting a picture opens one");
            result = Run(Project(30, Track(true, Ev(1, 0, 2), Ev(2, 2, 2))), null, "edit_event {'event_id':'2','start':2.004}");
            Equal(0, At(result, "issues.introduced_total"), "less than half a frame is no gap");
            Assert(((object[])At(Run(Project(30, Track(true, Ev(1, 0, 2))), null, "set_markers {'markers':[{'time':1},{'time':1}],'regions':[{'start':5,'duration':1}]}"), "steps")).Length == 1, "markers may share a time");
        }

        private static void Size()
        {
            // 1536 events in pairs, 500 envelope points, 64 steps of which one moves nearly everything: bounded in time and in bytes.
            PreviewTrack video = Track(true), audio = Track(false);
            for (int i = 0; i < 768; i++) { video.Events.Add(Ev(i + 1, i * 0.4, 0.3, i + 1)); audio.Events.Add(Ev(5000 + i, i * 0.4, 0.3, i + 1, false)); }
            PreviewEnvelope envelope = new PreviewEnvelope { Volume = true };
            for (int i = 0; i < 500; i++) envelope.Points.Add(new PreviewPoint { X = Sec(i * 0.6), Y = 1, Curve = 4 });
            audio.Envelopes.Add(envelope);
            List<string> steps = new List<string>();
            for (int i = 0; i < 63; i++) steps.Add("edit_event {'event_id':'" + (i + 1) + "','mute':true}");
            steps.Add("ripple {'start':0.4,'delta':1}");
            PreviewProject project = Project(30, video, audio);
            System.Diagnostics.Stopwatch clock = System.Diagnostics.Stopwatch.StartNew();
            Dictionary<string, object> result = Run(project, null, steps.ToArray());
            Assert(clock.ElapsedMilliseconds < 4000, "64 steps on 1536 events took " + clock.ElapsedMilliseconds + " ms");
            Equal("ready/1534/True", result["verdict"] + "/" + At(result, "moves.0.events") + "/" + At(result, "events.truncated"), "the long ripple"); Equal(Projection.EventsListed, ((object[])At(result, "events.listed")).Length, "a bounded list");
            Equal("True", At(result, "events.listed.0.after.mute"), "what a step did to one event comes before what only moved");
            int bytes = System.Text.Encoding.UTF8.GetByteCount(Json.Serialize(result)); Assert(bytes < 65536, "the reply takes " + bytes + " bytes");
            // A mistake in the last of 64 steps is found, with everything before it counted.
            steps[63] = "delete_event {'event_id':'999999'}";
            video = Track(true); for (int i = 0; i < 64; i++) video.Events.Add(Ev(i + 1, i, 1));
            result = Run(Project(30, video), null, steps.ToArray());
            Blocked(result, 63, "no longer exists", "a late mistake"); Equal(63, result["steps_ready"], "the steps before it");
            Console.WriteLine("NOTE: forecast of 64 steps on 1536 events: " + clock.ElapsedMilliseconds + " ms with its checks, " + bytes + " bytes.");
        }

        private static void Coverage()
        {
            HashSet<string> covered = new HashSet<string>(PreviewCoverage.Actions.Keys);
            Assert(covered.SetEquals(BatchRules.StepActions), "every batch action has an entry in the coverage table, and no other");
            // Each one reaches its own forecast: none falls to "this connector has no forecast".
            Facts facts = new Facts(); facts.Files["C:\\a.mp4"] = File(true, 12, 12); facts.Chains[1] = new List<string> { "Glow" };
            string at = "'event_id':'1'";
            Dictionary<string, string> samples = new Dictionary<string, string>
            {
                { "split_event", "{" + at + ",'position':1}" }, { "delete_event", "{" + at + "}" }, { "edit_event", "{" + at + ",'start':1}" }, { "ripple", "{'start':0,'delta':1}" },
                { "set_audio", "{'track_index':1,'volume_db':-3}" }, { "add_clips", "{'clips':[{'path':'C:\\\\a.mp4','start':9,'duration':1}]}" }, { "replace_media", "{'items':[{" + at + ",'path':'C:\\\\a.mp4'}]}" },
                { "set_markers", "{'markers':[{'time':1,'label':'x'}],'bpm':128,'beats_per_measure':3}" }, { "set_captions", "{'captions':[{'time':1,'text':'x'}]}" },
                { "add_subtitles", "{'cues':[{'start':0,'duration':1,'text':'x'}]}" }, { "set_event_speed", "{" + at + ",'rate':0.5}" },
                { "set_event_motion", "{" + at + ",'keyframes':[{'time':0,'x':0,'y':0,'width':960,'height':540}]}" }, { "set_event_velocity", "{" + at + ",'points':[{'time':0,'speed':0.5}]}" },
                { "set_track_motion", "{'track_index':0,'composite_mode':'screen'}" }, { "add_effect", "{" + at + ",'plugin':'Glow'}" }, { "set_effect", "{" + at + ",'index':0,'plugin':'Glow','preset':'x'}" },
                { "remove_effect", "{" + at + ",'index':0,'plugin':'Glow'}" }, { "set_transition", "{" + at + ",'side':'in','plugin':'Cross Effect','duration':0.5}" },
                { "add_generated", "{'kind':'solid','start':0,'duration':1}" }, { "add_adjustment_track", "{}" }
            };
            HashSet<string> partial = new HashSet<string> { "add_subtitles", "add_effect", "set_effect", "set_transition", "add_generated" };
            foreach (string action in BatchRules.StepActions)
            {
                Dictionary<string, object> result = Run(Project(30, Track(true, Ev(1, 0, 3, 1)), Track(false, Ev(1001, 0, 3, 1, false))), facts, action + " " + samples[action]);
                Equal(partial.Contains(action) ? "partial" : "ready", result["verdict"], action);
                Assert(!String.IsNullOrEmpty((string)At(result, "steps.0.effect")), action + " says what it would do");
                Equal(partial.Contains(action), PreviewCoverage.Actions[action].Contains("always partial"), action + " is described as it behaves");
            }
        }

        internal static int Main()
        {
            try
            {
                ReferenceEdit(); SplitsAndReferences(); SplitFades(); QuickFades(); Backdrops(); Crossfades(); GroupsAndSync(); FrameRates(); ProjectEnd(); Clips(); EffectsAndTitles(); MotionAndRamps(); Issues(); Size(); Coverage();
                Console.WriteLine("PASS: " + checks + " offline forecast checks."); return 0;
            }
            catch (Exception error) { Console.Error.WriteLine("FAIL after " + checks + " checks: " + error.GetType().Name + ": " + error.Message + "\n" + error.StackTrace); return 1; }
        }
    }
}
