using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Web.Script.Serialization;

namespace CutBridge.VegasConnector
{
    // Offline checks of sequence protection (Protection.cs). Expected values are worked by hand from the timeline below; the canonical
    // digests and float reprs come from Python.
    // Timeline: video track 0 holds "1" [0,3) and "2" [3,6); audio track 1 holds "1001" [0,3) and "1002" [3,6). Protected range [3,6).
    internal static class ProtectionTests
    {
        private static int checks;
        private static void Assert(bool value, string label) { checks++; if (!value) throw new Exception(label); }
        private static void Equal(object expected, object actual, string label)
        {
            checks++;
            string a = Convert.ToString(expected, CultureInfo.InvariantCulture), b = Convert.ToString(actual, CultureInfo.InvariantCulture);
            if (a != b) throw new Exception(label + ": expected " + a + ", got " + b);
        }

        private class Facts : PreviewFacts
        {
            internal override PreviewSource Source(long eventId) { return new PreviewSource { Seconds = 60, Video = true, Path = "a.mp4", Width = 1920, Height = 1080 }; }
            internal override PreviewMedia Media(string path) { return new PreviewMedia { Read = false }; }
            internal override string ClosingMedia(string action) { return null; }
            internal override string PlugIn(string kind, string name, string preset, object[] parameters, double duration, bool allowHeavy) { return null; }
            internal override string Generator(string name, string preset, object[] parameters, double duration) { return null; }
            internal override List<string> EventChain(long eventId) { return new List<string>(); }
            internal override List<string> TrackChain(int liveIndex) { return new List<string>(); }
            internal override string SetEffect(Dictionary<string, object> p, long eventId, int liveTrack, int liveIndex) { return null; }
            internal override string SetGenerator(Dictionary<string, object> p, long eventId) { return null; }
            internal override bool PanCropSet(long eventId) { return false; }
            internal override bool RampSet(long eventId) { return false; }
        }

        private sealed class KnownFacts : Facts
        {
            internal override PreviewMedia Media(string path) { return new PreviewMedia { Pooled = true, Video = new PreviewSource { Seconds = 12, Video = true, Path = path, Width = 1920, Height = 1080 } }; }
        }

        private static readonly JavaScriptSerializer Json = new JavaScriptSerializer { MaxJsonLength = 64 * 1048576 };
        private static Dictionary<string, object> D(string json) { return (Dictionary<string, object>)Json.DeserializeObject(json.Replace('\'', '"')); }

        private static long Sec(double seconds) { return StepRules.Ticks(seconds); }
        private static PreviewEvent Ev(long id, double start, double length, bool video = true)
        { return new PreviewEvent { Id = id, Start = Sec(start), Length = Sec(length), Video = video, Name = "e" + id }; }
        private static PreviewTrack Track(bool video, string name, params PreviewEvent[] events)
        { return new PreviewTrack { Video = video, Name = name, Events = new List<PreviewEvent>(events) }; }

        private static PreviewProject Build()
        {
            PreviewProject project = new PreviewProject { Fps = 30, QuickFade = 100000 };
            project.Tracks.Add(Track(true, "V", Ev(1, 0, 3), Ev(2, 3, 3)));
            project.Tracks.Add(Track(false, "A", Ev(1001, 0, 3, false), Ev(1002, 3, 3, false)));
            for (int i = 0; i < project.Tracks.Count; i++) project.Tracks[i].Live = i;
            foreach (PreviewTrack track in project.Tracks) foreach (PreviewEvent ev in track.Events) project.Length = Math.Max(project.Length, ev.End);
            return project;
        }

        private static ProtectionRule Rule(string json) { return ProtectionRule.Parse(D(json)); }
        private static List<ProtectionRule> Rules(params string[] json)
        {
            List<ProtectionRule> rules = new List<ProtectionRule>();
            foreach (string item in json) rules.Add(Rule(item));
            return rules;
        }

        // steps: "action {json params}". The copy is built fresh: a policy run changes it.
        private static ProtectionReport Evaluate(PreviewProject project, List<ProtectionRule> rules, params string[] steps) { return Evaluate(project, rules, new Facts(), steps); }
        private static ProtectionReport Evaluate(PreviewProject project, List<ProtectionRule> rules, PreviewFacts facts, params string[] steps)
        {
            List<string> actions = new List<string>(); List<Dictionary<string, object>> parameters = new List<Dictionary<string, object>>();
            foreach (string step in steps)
            {
                int at = step.IndexOf(' ');
                actions.Add(step.Substring(0, at)); parameters.Add(D(step.Substring(at + 1)));
            }
            return ProtectionPolicy.Evaluate(project, facts, actions, parameters, rules);
        }

        private static ProtectionReport Locked(params string[] steps)
        {
            return Evaluate(Build(), Rules("{'id':'r','mode':'locked','start':3,'end':6}"), steps);
        }

        private static string Axes(ProtectionReport report)
        {
            if (report.Blocked) return "BLOCKED " + Json.Serialize(report.Forecast["blocked_step"]);
            List<string> items = new List<string>();
            foreach (ProtectionViolation violation in report.Violations) items.Add(violation.Axis + "@" + violation.EventId + "#" + violation.Step);
            items.Sort(StringComparer.Ordinal);
            return String.Join(",", items.ToArray());
        }

        private static void Classification()
        {
            foreach (string action in BatchRules.StepActions)
                Assert(ProtectionActions.Class(action) == ProtectionActions.Enforce, "a batch step is enforced: " + action);
            // Every action of Actions.Supported (as published in the heartbeat) must have a class; ProtectionActions must not invent one.
            string[] supported = {
                "get_project", "list_renderers", "list_effects", "probe_media", "set_project", "add_clips", "merge_project", "edit_event",
                "split_event", "delete_event", "set_audio", "set_event_speed", "set_event_motion", "add_effect", "remove_effect", "set_effect",
                "set_markers", "add_generated", "snapshot", "preflight", "preview_effect", "new_project", "open_project", "replace_media",
                "set_event_velocity", "set_track_motion", "add_adjustment_track", "set_captions", "add_subtitles", "generate_proxies",
                "set_transition", "undo_last", "save_project", "render", "batch", "ripple", "preview_batch", "bind_protection", "protection_status" };
            foreach (string action in supported) Assert(ProtectionActions.Class(action) != null, "unclassified action: " + action);
            List<string> classified = new List<string>(ProtectionActions.Classified);
            Equal(supported.Length, classified.Count, "the classes cover exactly the supported actions");
            Equal(null, ProtectionActions.Class("bogus_action"), "an unknown action has no class");
            Equal(ProtectionActions.Recovery, ProtectionActions.Class("undo_last"), "undo is a recovery");
            Equal(ProtectionActions.Refuse, ProtectionActions.Class("merge_project"), "merge refuses while active");
        }

        private static void Vectors()
        {
            Equal("0.1", ProtectionDigest.Float(0.1), "0.1");
            Equal("1e-05", ProtectionDigest.Float(1e-05), "1e-05");
            Equal("0.0001", ProtectionDigest.Float(0.0001), "0.0001");
            Equal("1.5e+16", ProtectionDigest.Float(1.5e16), "1.5e16");
            Equal("1e+16", ProtectionDigest.Float(1e16), "1e16");
            Equal("123456.789", ProtectionDigest.Float(123456.789), "123456.789");
            Equal("100.0", ProtectionDigest.Float(100.0), "100.0");
            Equal("-2.0", ProtectionDigest.Float(-2.0), "-2.0");
            Equal("2.5e-07", ProtectionDigest.Float(2.5e-07), "2.5e-07");
            Equal("1000000000000000.0", ProtectionDigest.Float(1e15), "1e15");
            Equal("0.5", ProtectionDigest.Float(0.5), "0.5");
            Equal("3e-05", ProtectionDigest.Float(3.0e-5), "3e-05");
            Equal("-0.0", ProtectionDigest.Float(-0.0), "-0.0");
            // The same steps Python hashed: canonical form and SHA-256.
            string json = "[{\"action\":\"edit_event\",\"params\":{\"event_id\":\"1\",\"mute\":true,\"gain_db\":-3.5}},"
                + "{\"action\":\"ripple\",\"params\":{\"start\":4,\"close_gap\":true}},"
                + "{\"action\":\"set_audio\",\"params\":{\"track_index\":1,\"volume_db\":-2.0}},"
                + "{\"action\":\"add_subtitles\",\"params\":{\"cues\":[{\"start\":0,\"duration\":1.25,\"text\":\"Caf\\u00e9 \\u03a9 \\u007f\\n\"}]}}]";
            object[] raw = (object[])Json.DeserializeObject(json);
            List<Dictionary<string, object>> steps = new List<Dictionary<string, object>>();
            foreach (object item in raw) steps.Add((Dictionary<string, object>)item);
            Equal("d2288dbdf0ae83a2bed2cc60610dce3ab99aa7dff3165cbd8e72aa406663537b", ProtectionDigest.Steps(steps), "steps_sha256 as Python computes it");
            Equal("[{\"action\":\"edit_event\",\"params\":{\"event_id\":\"1\",\"gain_db\":-3.5,\"mute\":true}}]", ProtectionDigest.Canonical(new object[] { steps[0] }), "keys sorted, no spaces");
        }

        private static void RuleParsing()
        {
            ProtectionRule rule = Rule("{'id':'hook','mode':'timing_locked','start':3,'end':6,'track_indices':[0,1],'event_ids':['2'],'label':'Hook'}");
            Equal(Sec(3), rule.Start, "start in ticks"); Equal(Sec(6), rule.End, "end in ticks"); Equal(2, rule.Tracks.Count, "track scope"); Assert(rule.EventIds.Contains("2"), "event scope");
            Equal("timing", String.Join(",", new List<string>(rule.Axes).ToArray()), "timing_locked protects timing only");
            Assert(Throws(delegate { Rule("{'id':'r','mode':'bogus','start':0,'end':1}"); }), "an unknown mode is refused, never read as unlocked");
            Assert(Throws(delegate { Rule("{'id':'r','mode':'locked','start':6,'end':6}"); }), "an empty range is refused");
            Assert(Throws(delegate { Rule("{'id':'r','mode':'locked','start':0,'end':1,'extra':1}"); }), "an unknown key is refused");
            Assert(Throws(delegate { Rule("{'id':'bad id','mode':'locked','start':0,'end':1}"); }), "an id with a space is refused");
            Assert(Throws(delegate { Rule("{'id':'r','mode':'locked','start':0,'end':1,'event_ids':['a1']}"); }), "event IDs are decimal");
            Assert(Throws(delegate { ProtectionRule.ParseAll(new object[] { D("{'id':'r','mode':'locked','start':0,'end':1}"), D("{'id':'r','mode':'locked','start':2,'end':3}") }); }), "a rule ID is listed once");
            Assert(Throws(delegate { ProtectionRule.ParseAll(new object[33]); }), "at most 32 rules");
            Equal(4, ProtectionRule.AxesOf("locked").Count, "locked protects four axes");
            Equal(4, ProtectionRule.AxesOf("review_required").Count, "review_required protects four axes");
        }

        private static bool Throws(Action action)
        {
            try { action(); return false; }
            catch (ArgumentException) { return true; }
        }

        private static ProtectionReport Mode(string mode, params string[] steps)
        {
            return Evaluate(Build(), Rules("{'id':'r','mode':'" + mode + "','start':3,'end':6}"), steps);
        }

        // Every mode against the edits a rule is asked about (J1): what each one lets through.
        private static void Modes()
        {
            string[] modes = { "locked", "timing_locked", "visual_locked", "audio_locked", "content_locked", "review_required" };
            string[][] table =
            {
                //              step                                                                  locked timing visual audio content review
                new[] { "edit_event {'event_id':'2','duration':2}",                                    "x",   "x",   "x",   "-",  "x",    "x" },   // trim a picture
                new[] { "edit_event {'event_id':'1002','duration':2}",                                 "x",   "x",   "-",   "x",  "x",    "x" },   // trim a sound
                new[] { "edit_event {'event_id':'2','fade_in':0.5}",                                   "x",   "-",   "x",   "-",  "-",    "x" },
                new[] { "edit_event {'event_id':'1002','fade_out':0.5}",                               "x",   "-",   "-",   "x",  "-",    "x" },
                new[] { "add_effect {'event_id':'2','plugin':'Glow'}",                                 "x",   "-",   "x",   "-",  "-",    "x" },   // colour
                new[] { "edit_event {'event_id':'1002','gain_db':-3}",                                 "x",   "-",   "-",   "x",  "-",    "x" },
                new[] { "edit_event {'event_id':'1002','normalize':true}",                             "x",   "-",   "-",   "x",  "-",    "x" },
                new[] { "set_audio {'track_index':1,'volume_db':-3}",                                  "x",   "-",   "-",   "x",  "-",    "x" },
                new[] { "edit_event {'event_id':'2','mute':true}",                                     "x",   "-",   "x",   "-",  "-",    "x" },
                new[] { "edit_event {'event_id':'2','offset':1}",                                      "x",   "-",   "x",   "-",  "x",    "x" },   // slip
                new[] { "set_event_speed {'event_id':'2','rate':0.5}",                                 "x",   "-",   "x",   "-",  "x",    "x" },
                new[] { "set_event_velocity {'event_id':'2','points':[{'time':0,'speed':1},{'time':2,'speed':0.5}]}", "x", "-", "x", "-", "x", "x" },
                new[] { "set_event_motion {'event_id':'2','keyframes':[{'time':0,'x':0,'y':0,'width':960,'height':540}]}", "x", "-", "x", "-", "-", "x" },
                new[] { "delete_event {'event_id':'2'}",                                               "x",   "x",   "x",   "-",  "x",    "x" },
                new[] { "split_event {'event_id':'2','position':4}",                                   "x",   "x",   "x",   "-",  "x",    "x" },
                new[] { "ripple {'start':3,'delta':1}",                                                "x",   "x",   "x",   "x",  "-",    "x" },   // an intact move
                new[] { "set_track_motion {'track_index':0,'composite_level':0.5}",                    "x",   "-",   "x",   "-",  "-",    "x" },
                new[] { "set_markers {'markers':[{'time':4,'label':'m'}]}",                            "-",   "-",   "-",   "-",  "-",    "-" },
                new[] { "edit_event {'event_id':'1','mute':true}",                                     "-",   "-",   "-",   "-",  "-",    "-" }    // ends where the range starts
            };
            foreach (string[] row in table)
                for (int i = 0; i < modes.Length; i++)
                {
                    ProtectionReport report = Mode(modes[i], row[0]);
                    Assert(!report.Blocked, "the forecast accepts " + row[0]);
                    Equal(row[i + 1], report.Count > 0 ? "x" : "-", modes[i] + " against " + row[0] + " (" + Axes(report) + ")");
                }
        }

        private static void Scenarios()
        {
            ProtectionReport report = Locked("edit_event {'event_id':'2','mute':true}");
            Equal("ready", report.Forecast["verdict"], "the forecast is ready"); Equal("visual@2#0", Axes(report), "one violation, a muted picture");
            Assert(!report.Eligible, "a violation makes the batch ineligible");
            Equal("audio@1002#0,content@1002#0,content@2#0,timing@1002#0,timing@2#0,visual@2#0", Axes(Locked("ripple {'start':3,'delta':1}")), "a ripple at 3 s moves both pairs");
            // Only what happens inside the range counts: event 1 reaches 3 s, and its far edge may move while it stays outside.
            Assert(Locked("edit_event {'event_id':'1','start':0.5,'offset':0.5,'duration':2.5}").Eligible, "trimming the head of the clip before the range is allowed");
            Equal("timing@1#0,visual@1#0,content@1#0,visual@2#0", String.Join(",", Sorted(Axes(Locked("edit_event {'event_id':'1','duration':4}")), "timing@1#0,visual@1#0,content@1#0,visual@2#0")), "a neighbour that grows into the range: it enters, and event 2 gets a crossfade");

            // A long piece of music under the protected opening: its tail may be trimmed and faded, its level inside the range may not change.
            Func<PreviewProject> music = delegate
            {
                PreviewProject project = Build();
                PreviewTrack track = Track(false, "M", Ev(5001, 0, 40, false)); track.Live = 2; project.Tracks.Add(track); project.Length = Sec(40); return project;
            };
            List<ProtectionRule> opening = Rules("{'id':'r','mode':'locked','start':0,'end':3}");
            Assert(Evaluate(music(), opening, "edit_event {'event_id':'5001','duration':38,'fade_out':2}").Eligible, "the music's tail is outside the range");
            Equal("timing@5001#0,audio@5001#0", String.Join(",", Sorted(Axes(Evaluate(music(), opening, "edit_event {'event_id':'5001','duration':2}")), "timing@5001#0,audio@5001#0")), "music cut inside the range");
            string duck = "set_audio {'track_index':2,'envelope':[{'time':0,'volume_db':0},{'time':10,'volume_db':0},{'time':11,'volume_db':-12}]}";
            Assert(Evaluate(music(), opening, duck).Eligible, "a duck after the range leaves a steady level inside it");
            Equal("audio@#0", Axes(Evaluate(music(), opening, "set_audio {'track_index':2,'envelope':[{'time':0,'volume_db':0},{'time':10,'volume_db':-12}]}")), "a slope that starts inside the range is a change of the track");

            // Layers: a title over a protected picture changes what is seen, not its timing or its content.
            string title = "add_generated {'kind':'solid','start':4,'duration':1,'insert_at':0}";
            Equal("visual@$0.0#0", Axes(Mode("visual_locked", title)), "a layer over a protected picture");
            Assert(Mode("timing_locked", title).Eligible && Mode("audio_locked", title).Eligible && Mode("content_locked", title).Eligible, "a new layer beside the cut leaves its timing, sound and content");
            Equal("visual@$0.0#0", Axes(Evaluate(Build(), Rules("{'id':'r','mode':'visual_locked','start':3,'end':6,'track_indices':[0]}"), title)), "a rule on one video track still protects its picture from a layer above");
            Assert(Evaluate(Build(), Rules("{'id':'r','mode':'locked','start':3,'end':6,'track_indices':[1]}"), "edit_event {'event_id':'2','mute':true}").Eligible, "a rule on the sound track does not see the picture");
            Equal("audio@1002#0", Axes(Evaluate(Build(), Rules("{'id':'r','mode':'locked','start':3,'end':6,'track_indices':[1]}"), "edit_event {'event_id':'1002','mute':true}")), "and sees its own sound");
            Equal("visual@#1", Axes(Mode("visual_locked", "add_adjustment_track {}", "add_effect {'track_index':0,'plugin':'Glow'}")), "an empty adjustment track shows nothing; an effect on it reaches every picture below");
            Equal("audio@#0", Axes(Mode("audio_locked", "add_effect {'track_index':1,'plugin':'EQ'}")), "an effect on the sound track");

            // Grouped sound and picture: moving the picture alone takes a protected sound out of sync; moving both does not.
            Func<PreviewProject> grouped = delegate { PreviewProject project = Build(); project.Tracks[0].Events[1].Group = project.Tracks[1].Events[1].Group = 7; return project; };
            Equal("audio@1002#0", Axes(Evaluate(grouped(), Rules("{'id':'r','mode':'audio_locked','start':3,'end':6}"), "edit_event {'event_id':'2','start':3.2}")), "the sound lost its picture");
            Assert(Evaluate(grouped(), Rules("{'id':'r','mode':'content_locked','start':3,'end':6}"), "ripple {'start':3,'delta':20}").Eligible, "protected content may move as it is, far from its range");
            Equal("content@#1", Axes(Evaluate(grouped(), Rules("{'id':'r','mode':'content_locked','start':0,'end':6}"), "ripple {'start':3,'delta':2}", "add_generated {'kind':'solid','start':3.5,'duration':1,'video_track':0}")),
                "a clip put between two protected ones breaks their order");

            // Influence nobody can describe: a file no one could read stops the whole description of the timeline.
            Equal("unknown@#0", Axes(Locked("add_clips {'clips':[{'path':'C:\\\\u.mp4','start':9,'duration':1}]}")), "an unreadable clip may reach any range");
            Assert(Locked("add_clips {'clips':[{'path':'C:\\\\u.mp4','start':9,'duration':1}]}").Unknown, "and no exception covers it");
            Assert(Locked("add_subtitles {'cues':[{'start':10,'duration':1,'text':'x'}]}").Eligible, "a subtitle outside the range is allowed");
            Equal("visual@$0.0#0", Axes(Mode("visual_locked", "add_subtitles {'cues':[{'start':4,'duration':1,'text':'x'}]}")), "a subtitle over the range");
            // alpha is a property of the file, so it changes every event that uses it (Facts gives a.mp4 for each).
            Equal("visual@2#0", Axes(Evaluate(Build(), Rules("{'id':'r','mode':'visual_locked','start':3,'end':6}"), new KnownFacts(), "add_clips {'clips':[{'path':'a.mp4','start':9,'duration':1,'alpha':'straight','include_audio':false}]}")), "a shared file's alpha mode");

            ProtectionReport both = Evaluate(Build(), Rules("{'id':'a','mode':'timing_locked','start':3,'end':6}", "{'id':'b','mode':'visual_locked','start':0,'end':3}"), "edit_event {'event_id':'2','start':3.5}");
            Equal("timing@2#0", Axes(both), "one violation, from rule a only"); Equal("a", both.Violations[0].Rule, "named by its rule");
            Assert(!Locked("ripple {'start':2,'delta':1}").Eligible && Locked("ripple {'start':2,'delta':1}").Blocked, "a refused ripple is not eligible");
        }

        private static string[] Sorted(string actual, string expected)
        {
            List<string> a = new List<string>(actual.Split(',')), b = new List<string>(expected.Split(','));
            a.Sort(StringComparer.Ordinal); b.Sort(StringComparer.Ordinal);
            return String.Join(",", a.ToArray()) == String.Join(",", b.ToArray()) ? expected.Split(',') : a.ToArray();
        }

        private static void Curves()
        {
            Func<long, double, SceneKey> key = delegate (long x, double value) { return new SceneKey { X = x, Value = value.ToString(CultureInfo.InvariantCulture), Curve = "4" }; };
            Equal("-", ProtectedView.Inside(new List<SceneKey>(), 10, 20), "no point");
            Equal("=1", ProtectedView.Inside(new List<SceneKey> { key(0, 1), key(30, 1), key(40, 0) }, 10, 20), "a steady level, whatever follows the next point");
            Assert(ProtectedView.Inside(new List<SceneKey> { key(0, 1), key(30, 0) }, 10, 20) != ProtectedView.Inside(new List<SceneKey> { key(0, 1), key(31, 0) }, 10, 20), "the slope through the range depends on the point after it");
            Equal(ProtectedView.Inside(new List<SceneKey> { key(5, 1), key(12, 0), key(25, 1) }, 10, 20), ProtectedView.Inside(new List<SceneKey> { key(0, 0.3), key(5, 1), key(12, 0), key(25, 1), key(50, 0) }, 10, 20), "points further away do not count");
        }

        private static List<SceneTrack> Scene(PreviewProject project)
        {
            new Projection(project, new Facts());        // labels the events
            return ProtectedView.Scene(project, new Dictionary<PreviewTrack, string>());
        }

        private static ProtectionBinding BoundTo(PreviewProject project, params string[] rules)
        {
            ProtectionBinding binding = new ProtectionBinding();
            binding.Bind("0123456789abcdef", "ws", null, Rules(rules), new List<ProtectionException>(), null, Scene(project));
            return binding;
        }

        private static void Exceptions()
        {
            ProtectionReport found = Locked("edit_event {'event_id':'2','mute':true}");
            string sha = ProtectionDigest.Sha256("[]");
            ProtectionException exception = ProtectionException.Parse(D("{'id':'x1','rules':['r'],'steps_sha256':'" + sha + "'}"));
            Equal(null, exception.Refusal(found, sha), "an exception naming the rule covers its violation");
            Assert(exception.Refusal(found, new string('0', 64)).Contains("other steps"), "an exception for other steps covers nothing");
            Assert(ProtectionException.Parse(D("{'id':'x2','rules':['other'],'steps_sha256':'" + sha + "'}")).Refusal(found, sha).Contains("does not cover rule r"), "an exception for another rule covers nothing");
            Assert(exception.Refusal(Locked("add_clips {'clips':[{'path':'C:\\\\u.mp4','start':9,'duration':1}]}"), sha).Contains("cannot be described"), "an unknown influence is never covered");
            exception.Used = true;
            Assert(exception.Refusal(found, sha).Contains("already used"), "a used exception is never valid again");
            Assert(Throws(delegate { ProtectionException.Parse(D("{'id':'x3','rules':['r'],'steps_sha256':'ABC'}")); }), "the steps hash must be 64 lowercase hex");
        }

        // Two readings of VEGAS compared with each other: what a person changed by hand, what an undo brings back, what a reopen keeps.
        // An exception answers a forecast: a change of the same range that the forecast did not show is not covered by it.
        private static void ExceptionLimits()
        {
            List<ProtectionRule> rules = Rules("{'id':'r','mode':'locked','start':3,'end':6}");
            ProtectionReport report = Evaluate(Build(), rules, "edit_event {'event_id':'2','mute':true}");
            ProtectionBinding binding = BoundTo(Build(), "{'id':'r','mode':'locked','start':3,'end':6}");
            PreviewProject asked = Build(); asked.Tracks[0].Events[1].Mute = true;
            Assert(ProtectionBinding.Beyond(rules[0], binding.Views["r"], binding.See(Scene(asked))["r"], report.Foreseen) == null, "what the forecast showed is covered");
            asked.Tracks[1].Events[1].Mute = true;
            ProtectionViolation beyond = ProtectionBinding.Beyond(rules[0], binding.Views["r"], binding.See(Scene(asked))["r"], report.Foreseen);
            Assert(beyond != null && beyond.Axis == ProtectionAxis.Audio, "the sound changed with it, which nobody was shown");
            report = Evaluate(Build(), rules, "add_generated {'kind':'solid','start':4,'duration':1,'insert_at':0}");
            Assert(report.Foreseen.Contains("r|visual|$"), "a new event is foreseen without an id");
        }

        private static void LiveChecks()
        {
            ProtectionBinding binding = BoundTo(Build(), "{'id':'r','mode':'locked','start':3,'end':6}");
            Equal(ProtectionBinding.Enforced, binding.State, "bound"); string first = binding.DigestOf("r"); Equal(16, first.Length, "a digest is 16 hex digits");
            binding.Check(binding.See(Scene(Build()))); Equal(ProtectionBinding.Enforced, binding.State, "an unchanged timeline is intact");
            PreviewProject outside = Build(); outside.Tracks[0].Events[0].Mute = true;
            binding.Check(binding.See(Scene(outside))); Equal(ProtectionBinding.Enforced, binding.State, "a manual change outside the range is not a violation");
            PreviewProject inserted = Build(); inserted.Tracks.Insert(0, Track(true, "new"));
            binding.Check(binding.See(Scene(inserted))); Equal(ProtectionBinding.Enforced, binding.State, "nor is an empty track inserted by hand");
            PreviewProject manual = Build(); manual.Tracks[0].Events[1].Mute = true;
            binding.Check(binding.See(Scene(manual)));
            Equal(ProtectionBinding.Violated, binding.State, "a manual change inside it is"); Assert(binding.Detail.Contains("r"), "the rule is named");
            Assert(binding.Refusal("edit_event", D("{}"), false, true) != null, "edits are refused when violated");
            ProtectionBinding unnamed = BoundTo(Build(), "{'id':'r','mode':'locked','start':3,'end':6}");
            Assert(unnamed.Refusal("edit_event", D("{}"), false, false).Contains("expected_revision") && unnamed.Refusal("batch", D("{}"), false, false) != null, "an edit that names no state is refused, as an older client sends it");
            Assert(unnamed.Refusal("edit_event", D("{}"), false, true) == null && unnamed.Refusal("get_project", D("{}"), false, false) == null && unnamed.Refusal("undo_last", D("{}"), false, false) == null && unnamed.Refusal("save_project", D("{}"), false, false) == null, "a named edit, a read, an undo and a save are not");
            Assert(binding.Refusal("undo_last", D("{}"), false, true) == null && binding.Refusal("get_project", D("{}"), false, true) == null && binding.Refusal("open_project", D("{}"), false, true) == null, "reading and recovery are not");
            Assert(binding.Refusal("save_project", D("{}"), true, true) == null && binding.Refusal("save_project", D("{}"), false, true) != null, "a save under a new name only");
            Assert(Throws(delegate { binding.Bind("0123456789abcdef", "ws", null, Rules("{'id':'r','mode':'locked','start':3,'end':6}"), new List<ProtectionException>(), null, Scene(manual)); }), "binding again does not hide the change");
            string changed = null;
            try { binding.Bind("0123456789abcdef", "ws", null, Rules("{'id':'r','mode':'locked','start':3,'end':6}"), new List<ProtectionException>(), null, Scene(manual)); }
            catch (ArgumentException error) { System.Text.RegularExpressions.Match found = System.Text.RegularExpressions.Regex.Match(error.Message, "digest ([0-9a-f]{16})"); changed = found.Groups[1].Value; }
            binding.Check(binding.See(Scene(Build()))); Equal(ProtectionBinding.Enforced, binding.State, "undone by hand: intact again"); Equal(first, binding.DigestOf("r"), "with the same digest");
            binding.Bind("fedcba9876543210", "ws", null, Rules("{'id':'r','mode':'locked','start':3,'end':6}"), new List<ProtectionException>(), new Dictionary<string, string> { { "r", changed } }, Scene(manual));
            Equal(ProtectionBinding.Enforced, binding.State, "the caller names the new digest: accepted"); Equal(changed, binding.DigestOf("r"), "as the new state");

            // An exception's batch, then undo_last: the state before it is accepted too.
            binding = BoundTo(Build(), "{'id':'r','mode':'locked','start':3,'end':6}");
            binding.Accept(binding.See(Scene(manual)), true); Assert(binding.DigestOf("r") != first, "the exception's change is the accepted state");
            binding.Check(binding.See(Scene(Build()))); Equal(ProtectionBinding.Enforced, binding.State, "undoing it is not a violation");
            binding.Check(binding.See(Scene(manual))); Equal(ProtectionBinding.Violated, binding.State, "but its change cannot come back by itself");

            // A rule on a track follows it when tracks are inserted above.
            binding = BoundTo(Build(), "{'id':'r','mode':'audio_locked','start':3,'end':6,'track_indices':[1]}");
            binding.Check(binding.See(Scene(inserted))); Equal(ProtectionBinding.Enforced, binding.State, "the track moved down by one");
            Assert(binding.Rules[0].Tracks.Contains(2) && binding.Rules[0].Tracks.Count == 1, "and the rule follows it");

            // Movable content keeps its digest wherever it goes, and is still protected there.
            binding = BoundTo(Build(), "{'id':'r','mode':'content_locked','start':3,'end':6}"); first = binding.DigestOf("r");
            PreviewProject moved = Build(); foreach (PreviewTrack track in moved.Tracks) track.Events[1].Start = Sec(20);
            binding.Check(binding.See(Scene(moved))); Equal(ProtectionBinding.Enforced, binding.State, "an intact move"); Equal(first, binding.DigestOf("r"), "keeps the content digest");
            Equal(Sec(20), binding.Rules[0].Start, "the range follows");
            moved.Tracks[0].Events[1].Offset = Sec(1); binding.Check(binding.See(Scene(moved))); Equal(ProtectionBinding.Violated, binding.State, "a slip there is seen");
            // After an exception split a protected clip, both parts are protected.
            binding = BoundTo(Build(), "{'id':'r','mode':'content_locked','start':3,'end':6}");
            PreviewProject split = Build(); split.Tracks[0].Events[1].Length = Sec(1); split.Tracks[0].Events.Add(Ev(77, 4, 2)); split.Tracks[0].Events[2].Offset = Sec(1);
            List<SceneTrack> scene = Scene(split);
            Dictionary<string, HashSet<string>> held = binding.Bound();
            binding.Rebind(scene, new HashSet<string> { "r" }); binding.Accept(binding.See(scene), true);
            Assert(binding.Bound()["r"].Contains("77"), "the right part is bound too");
            binding.Restore(held); Assert(!binding.Bound()["r"].Contains("77"), "and forgotten when the batch is undone");

            // One exception more or one rule less, without sending the rules again.
            binding = BoundTo(Build(), "{'id':'r','mode':'locked','start':3,'end':6}", "{'id':'s','mode':'timing_locked','start':0,'end':3}");
            ProtectionException one = ProtectionException.Parse(D("{'id':'x9','rules':['r'],'steps_sha256':'" + new string('b', 64) + "'}"));
            binding.Amend("00000000000000aa", new List<ProtectionException> { one }, new List<string>());
            Assert(binding.Find("x9") != null && binding.Rules.Count == 2 && binding.Generation == "00000000000000aa", "an exception is added to the binding as it is");
            Assert(Throws(delegate { binding.Amend("00000000000000ab", new List<ProtectionException> { one }, new List<string>()); }), "an exception is recorded once");
            Assert(Throws(delegate { binding.Amend("00000000000000ab", new List<ProtectionException>(), new List<string> { "zz" }); }), "an unknown rule cannot be released");
            binding.Check(binding.See(Scene(manual))); Equal(ProtectionBinding.Violated, binding.State, "a change in r");
            Assert(Throws(delegate { binding.Amend("00000000000000ab", new List<ProtectionException> { ProtectionException.Parse(D("{'id':'y','rules':['s'],'steps_sha256':'" + new string('b', 64) + "'}")) }, new List<string>()); }), "no exception while a range is changed");
            binding.Amend("00000000000000ac", new List<ProtectionException>(), new List<string> { "r" }); Equal(ProtectionBinding.Enforced, binding.State, "releasing the changed rule leaves the intact one enforced");
            binding.Check(binding.See(Scene(manual))); Equal(ProtectionBinding.Enforced, binding.State, "and it still is");
            binding.Amend("00000000000000ad", new List<ProtectionException>(), new List<string> { "s" }); Equal(ProtectionBinding.None, binding.State, "the last rule released");
            Assert(Throws(delegate { BoundTo(Build(), "{'id':'r','mode':'locked','start':3,'end':6,'track_indices':[9]}"); }), "a track that does not exist is refused");
            Assert(Throws(delegate { BoundTo(Build(), "{'id':'r','mode':'locked','start':3,'end':6,'event_ids':['99']}"); }), "an event that does not exist is refused");
            binding = BoundTo(Build(), "{'id':'r','mode':'locked','start':3,'end':6}");
            Assert(binding.Refusal("set_project", D("{'width':1280}"), false, true) != null && binding.Refusal("merge_project", D("{}"), false, true) != null, "whole-project changes are refused");
            Assert(binding.Refusal("set_project", D("{'render_quality':'good'}"), false, true) != null, "render quality changes a protected picture");
            Assert(BoundTo(Build(), "{'id':'r','mode':'audio_locked','start':3,'end':6}").Refusal("set_project", D("{'render_quality':'good'}"), false, true) == null, "and no protected sound");
            binding.Bind("0123456789abcdef", "ws", null, new List<ProtectionRule>(), new List<ProtectionException>(), null, Scene(Build()));
            Equal(ProtectionBinding.None, binding.State, "no rule left: released"); Equal(null, binding.Refusal("edit_event", D("{}"), false, true), "and nothing is refused");
        }

        private static void Store()
        {
            // Save, open again (unverified), check against the reopened timeline whose event IDs all changed. An unreadable file is never overwritten.
            string home = Path.Combine(Path.GetTempPath(), "cutbridge-protection-" + Guid.NewGuid().ToString("N")), veg = "D:\\Media\\show.veg";
            Directory.CreateDirectory(home);
            try
            {
                string[] rules = { "{'id':'r','mode':'locked','start':3,'end':6,'track_indices':[0,1]}", "{'id':'c','mode':'content_locked','start':3,'end':6}" };
                ProtectionBinding saved = new ProtectionBinding();
                ProtectionException used = ProtectionException.Parse(D("{'id':'x1','rules':['r'],'steps_sha256':'" + new string('a', 64) + "'}"));
                used.Used = true;
                saved.Bind("0123456789abcdef", "ws", veg, Rules(rules), new List<ProtectionException> { used }, null, Scene(Build()));
                ProtectionStore.Save(home, saved, veg);
                Func<PreviewProject> again = delegate { PreviewProject project = Build(); foreach (PreviewTrack track in project.Tracks) foreach (PreviewEvent ev in track.Events) ev.Id += 50; return project; };
                ProtectionBinding reopened = ProtectionStore.Load(home, veg.ToUpperInvariant());
                Equal(ProtectionBinding.Unverified, reopened.State, "a saved binding is unverified after a reopen"); Equal(2, reopened.Rules.Count, "rules survive"); Equal(Sec(6), reopened.Rules[0].End, "ticks survive");
                Assert(reopened.Refusal("edit_event", D("{}"), false, true) != null, "unverified refuses edits, whoever sends them");
                PreviewProject other = again(); other.Tracks[0].Events[1].Mute = true;
                Assert(Throws(delegate { reopened.Bind("0123456789abcdef", "ws", veg, Rules(rules), new List<ProtectionException>(), null, Scene(other)); }), "a project changed meanwhile is not bound silently");
                Equal(ProtectionBinding.Unverified, reopened.State, "and stays unverified");
                ProtectionException sent = ProtectionException.Parse(D("{'id':'x1','rules':['r'],'steps_sha256':'" + new string('a', 64) + "'}"));
                reopened.Bind("0123456789abcdef", "ws", veg, Rules(rules), new List<ProtectionException> { sent }, null, Scene(again()));
                Equal(ProtectionBinding.Enforced, reopened.State, "the same timeline with new event IDs is verified");
                Assert(sent.Used, "a used exception stays used when it is sent again");
                Equal(ProtectionBinding.None, ProtectionStore.Load(home, "D:\\Media\\other.veg").State, "another project has no binding");

                string file = Path.Combine(home, ProtectionStore.FileName);
                File.WriteAllText(file, "{not json", new System.Text.UTF8Encoding(false));
                ProtectionBinding broken = ProtectionStore.Load(home, veg);
                Equal(ProtectionBinding.Unverified, broken.State, "an unreadable record is unverified"); Assert(broken.Detail.Contains("unreadable"), "the reason is given");
                bool refused = false;
                try { ProtectionStore.Save(home, saved, veg); } catch (Exception) { refused = true; }
                Assert(refused, "an unreadable record is not overwritten"); Equal("{not json", File.ReadAllText(file), "the file is unchanged");
            }
            finally { Directory.Delete(home, true); }
        }

        private static void Performance()
        {
            // 64 steps on 1536 events: a mute of 63 protected events and a ripple. Bounded time; the report stays small.
            PreviewTrack video = Track(true, "V"), audio = Track(false, "A");
            for (int i = 0; i < 768; i++) { video.Events.Add(Ev(i + 1, i * 0.4, 0.3)); audio.Events.Add(Ev(5000 + i, i * 0.4, 0.3, false)); }
            PreviewProject project = new PreviewProject { Fps = 30, QuickFade = 100000 };
            project.Tracks.Add(video); project.Tracks.Add(audio);
            for (int i = 0; i < project.Tracks.Count; i++) project.Tracks[i].Live = i;
            project.Length = Sec(400);
            List<string> steps = new List<string>();
            for (int i = 0; i < 63; i++) steps.Add("edit_event {'event_id':'" + (i + 1) + "','mute':true}");
            steps.Add("ripple {'start':0.4,'delta':1}");
            System.Diagnostics.Stopwatch clock = System.Diagnostics.Stopwatch.StartNew();
            ProtectionReport report = Evaluate(project, Rules("{'id':'r','mode':'locked','start':0,'end':60}"), steps.ToArray());
            long elapsed = clock.ElapsedMilliseconds;
            Assert(elapsed < 4000, "64 steps on 1536 events with a rule took " + elapsed + " ms");
            Assert(report.Count > 0 && report.Violations.Count <= ProtectionViolation.Listed, "violations are counted and listed up to the cap");
            Console.WriteLine("NOTE: policy on 64 steps, 1536 events, one locked range: " + elapsed + " ms, " + report.Count + " violations counted, " + report.Violations.Count + " listed.");
        }

        internal static int Main()
        {
            try
            {
                Classification(); Vectors(); RuleParsing(); Curves(); Modes(); Scenarios(); Exceptions(); ExceptionLimits(); LiveChecks(); Store(); Performance();
                Console.WriteLine("PASS: " + checks + " protection checks.");
                return 0;
            }
            catch (Exception error)
            {
                Console.Error.WriteLine("FAIL after " + checks + " checks: " + error.GetType().Name + ": " + error.Message + "\n" + error.StackTrace);
                return 1;
            }
        }
    }
}
