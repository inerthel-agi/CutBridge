using System;
using System.Collections.Generic;
using System.IO;
using System.Reflection;
using System.Runtime.CompilerServices;
using System.Runtime.InteropServices;

namespace CutBridge.VegasConnector
{
    // No VEGAS instance is created. Only expired/malformed requests reach Tick.
    internal static class MailboxTests
    {
        private static int checks;
        private sealed class ExplodingResult { public string Boom { get { throw new NotSupportedException("getter failed"); } } }
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern bool CreateHardLink(string name, string existing, IntPtr security);
        private static void Assert(bool value, string label)
        {
            checks++; if (!value) throw new Exception(label);
        }
        internal static int Main(string[] args)
        {
            if (args.Length < 1 || args.Length > 2) { Console.Error.WriteLine("Pass ScriptPortal.Vegas.dll and an optional expired JSON request fixture."); return 1; }
            Assembly vegasAssembly = Assembly.LoadFrom(args[0]);
            AppDomain.CurrentDomain.AssemblyResolve += delegate(object sender, ResolveEventArgs request)
            {
                return new AssemblyName(request.Name).Name == "ScriptPortal.Vegas" ? vegasAssembly : null;
            };
            try { Run(args.Length == 2 ? args[1] : null); Console.WriteLine("PASS: " + checks + " offline mailbox checks."); return 0; }
            catch (Exception error) { Console.Error.WriteLine(error.GetType().Name + ": " + error.Message); return 1; }
        }

        // Which protection a session holds as projects are opened, saved and closed, and as the connector is stopped and started.
        private static void SessionProtection()
        {
            string home = Path.Combine(Path.GetTempPath(), "CutBridge-session-tests-" + Guid.NewGuid().ToString("N")), veg = Path.Combine(home, "show.veg");
            Directory.CreateDirectory(home);
            try
            {
                Func<ProtectionBinding> bound = delegate
                {
                    ProtectionBinding binding = new ProtectionBinding();
                    ProtectionRule rule = ProtectionRule.Parse(new Dictionary<string, object> { { "id", "r" }, { "mode", "locked" }, { "start", 0 }, { "end", 3 } });
                    binding.Bind("0123456789abcdef", "ws", null, new List<ProtectionRule> { rule }, new List<ProtectionException>(), null, new List<SceneTrack>());
                    return binding;
                };
                Session session = new Session { Home = home };
                Assert(session.ProtectionStale && Protocol.String(session.ProtectionBeat(), "state") == "unverified", "nothing is claimed before the project is read");
                session.LoadProtection(null); Assert(session.Protection.State == ProtectionBinding.None, "an unsaved project has no protection");
                session.Protection = bound(); session.ProjectChanged(); session.LoadProtection(null);
                Assert(session.Protection.State == ProtectionBinding.None, "a new project does not inherit the protection of the one before");
                session.Protection = bound(); session.ProjectChanged(); session.Restarted = true; session.LoadProtection(null);
                Assert(session.Protection.State == ProtectionBinding.Unverified && session.Protection.Rules.Count == 1, "after a restart of the connector, an unsaved project's protection is kept and must be verified");
                ProtectionBinding saved = bound(); saved.ProjectPath = veg; ProtectionStore.Save(home, saved, veg);
                session.ProjectChanged(); session.LoadProtection(veg); Assert(session.Protection.State == ProtectionBinding.Unverified, "a saved project's protection comes back with it");
                session.ProjectChanged(); session.LoadProtection(Path.Combine(home, "other.veg")); Assert(session.Protection.State == ProtectionBinding.None, "and does not follow to another project");
                // Saved for the first time, or under another name, from the VEGAS menu: no event says so.
                string renamed = Path.Combine(home, "renamed.veg");
                session.Protection = bound(); session.FollowSavedProject(null); Assert(session.Protection.ProjectPath == null, "an unsaved project has nowhere to follow to");
                session.FollowSavedProject(renamed); Assert(session.Protection.ProjectPath == renamed && ProtectionStore.Load(home, renamed).Rules.Count == 1, "the protection follows a save made in VEGAS");
                Assert(ProtectionStore.Load(home, veg).Rules.Count == 1, "and the older file keeps its own");
            }
            finally { Directory.Delete(home, true); }
        }

        [MethodImpl(MethodImplOptions.NoInlining)]
        private static void Run(string fixture)
        {
            string prior = Environment.GetEnvironmentVariable("CUTBRIDGE_HOME");
            string home = Path.Combine(Path.GetTempPath(), "CutBridge-mailbox-tests-" + Guid.NewGuid().ToString("N"));
            Environment.SetEnvironmentVariable("CUTBRIDGE_HOME", home);
            Assert(Actions.Changes("merge_project") && Actions.Writes("merge_project"), "merge_project is a recorded, guarded mutation");
            Assert(Array.IndexOf(Actions.Supported, "preview_batch") >= 0 && !Actions.Changes("preview_batch") && !Actions.Writes("preview_batch"),
                "a forecast is published, and is neither an edit nor a write");
            foreach (string action in new[] { "bind_protection", "protection_status" })
                Assert(Array.IndexOf(Actions.Supported, action) >= 0 && !Actions.Changes(action) && !Actions.Writes(action), action + " is published and edits nothing");
            foreach (string action in Actions.Supported) Assert(ProtectionActions.Class(action) != null, "every action says how protection treats it: " + action);
            foreach (string action in Actions.Supported)
                Assert(!Actions.Changes(action) || ProtectionActions.Class(action) != ProtectionActions.Read, "no edit is classified as a read: " + action);
            SessionProtection();
            Session merged = new Session(); merged.MergedSources.Add("D:\\Out\\b.veg"); merged.ProjectChanged();
            Assert(merged.MergedSources.Count == 0, "opening another project forgets the merged sources");
            Bridge first = new Bridge(null, delegate { });
            Bridge second = new Bridge(null, delegate { });
            try
            {
                first.Start();
                Assert(first.IsRunning, "connector started");
                Assert(File.Exists(Path.Combine(home, "heartbeat.json")), "heartbeat published");
                bool locked = false;
                try { second.Start(); } catch (IOException) { locked = true; }
                Assert(locked && !second.IsRunning, "second connector excluded");

                if (fixture != null)
                {
                    string fixtureName = Path.GetFileName(fixture);
                    string fixtureId = Path.GetFileNameWithoutExtension(fixture);
                    Assert(Protocol.IdPattern.IsMatch(fixtureId), "Python fixture filename recognized by .NET Framework");
                    string fixtureSource = Path.Combine(home, "fixture-source.tmp");
                    File.Copy(fixture, fixtureSource);
                    string fixtureRequest = Path.Combine(home, "requests", fixtureName);
                    Assert(CreateHardLink(fixtureRequest, fixtureSource, IntPtr.Zero), "Python-style hardlink publication recreated");
                    Assert(Directory.GetFiles(Path.Combine(home, "requests"), "*.json").Length == 1, ".NET Framework enumeration sees hardlinked request");
                    first.Tick();
                    Dictionary<string, object> fixtureReply = Protocol.ReadObject(Path.Combine(home, "responses", fixtureName));
                    Assert(Protocol.String(fixtureReply, "state") == "failed" && Protocol.String(fixtureReply, "error").Contains("expired"),
                        "Python expired fixture claimed and rejected without accessing VEGAS");
                }

                File.WriteAllText(Path.Combine(home, "requests", "probe.txt"), "diagnostic marker");
                File.WriteAllText(Path.Combine(home, "requests", "invalid.json"), "not a request");
                File.WriteAllText(Path.Combine(home, "requests", "0123456789abcdef0123456789abcdef.json.tmp"), "not published");
                Directory.CreateDirectory(Path.Combine(home, "requests", "stray-dir"));
                first.Tick();
                // Force a fresh heartbeat without waiting for the normal two-second interval.
                first.Stop(); first.Start(); first.Tick();
                Dictionary<string, object> diagnostics = Protocol.ReadObject(Path.Combine(home, "heartbeat.json"));
                Assert(first.IsRunning, "non-request files excluded without failure");
                Assert(Protocol.Integer(diagnostics, "request_count", 0, Int32.MaxValue, -1) == 0, "non-request files do not count as pending requests");
                Assert(!diagnostics.ContainsKey("all_files") && !diagnostics.ContainsKey("all_entries")
                    && !diagnostics.ContainsKey("requests_directory_exists") && !diagnostics.ContainsKey("request_probe_exists"),
                    "D1: removed diagnostic scan fields are omitted from heartbeat.json");
                Assert(File.Exists(Path.Combine(home, "requests", "probe.txt")), "non-json file untouched");
                Assert(File.Exists(Path.Combine(home, "requests", "invalid.json")), "invalid filename untouched");
                Assert(File.Exists(Path.Combine(home, "requests", "0123456789abcdef0123456789abcdef.json.tmp")), "unpublished temporary sibling untouched");
                // Uppercase .JSON request filename is still discovered by the single *.json scan.
                string upperExpired = "2123456789abcdef0123456789abcdef";
                Protocol.WriteAtomic(Path.Combine(home, "requests", upperExpired + ".JSON"), new Dictionary<string, object>
                {
                    { "id", upperExpired }, { "created_utc", DateTime.UtcNow.AddMinutes(-2).ToString("o") },
                    { "expires_utc", DateTime.UtcNow.AddMinutes(-1).ToString("o") }, { "action", "get_project" },
                    { "params", new Dictionary<string, object>() }
                });
                first.Tick();
                Assert(Protocol.String(Protocol.ReadObject(Path.Combine(home, "responses", upperExpired + ".json")), "state") == "failed",
                    "D1: uppercase .JSON request still claimed by single *.json scan");

                string expired = "0123456789abcdef0123456789abcdef";
                Protocol.WriteAtomic(Path.Combine(home, "requests", expired + ".json"), new Dictionary<string, object>
                {
                    { "id", expired }, { "created_utc", DateTime.UtcNow.AddMinutes(-2).ToString("o") },
                    { "expires_utc", DateTime.UtcNow.AddMinutes(-1).ToString("o") }, { "action", "delete_event" },
                    { "params", new Dictionary<string, object> { { "track_index", 0 }, { "event_index", 0 } } }
                });
                first.Tick();
                Dictionary<string, object> response = Protocol.ReadObject(Path.Combine(home, "responses", expired + ".json"));
                Assert(Protocol.String(response, "state") == "failed", "expired mutation rejected before touching null VEGAS host");
                Assert(Protocol.String(response, "error").Contains("expired"), "expiry failure explicit");
                Assert(Directory.GetFiles(Path.Combine(home, "processing"), "*.json").Length == 0, "expired claim finalized");

                // Existing terminal IDs are never executed again, even with malformed request contents.
                File.WriteAllText(Path.Combine(home, "requests", expired + ".json"), "invalid JSON");
                first.Tick();
                Assert(Protocol.String(Protocol.ReadObject(Path.Combine(home, "responses", expired + ".json")), "error").Contains("expired"), "terminal reply preserved on duplicate");

                // A scanner holding a fresh request without delete sharing must not stop the connector.
                string held = "3123456789abcdef0123456789abcdef";
                string heldPath = Path.Combine(home, "requests", held + ".json");
                Protocol.WriteAtomic(heldPath, new Dictionary<string, object>
                {
                    { "id", held }, { "created_utc", DateTime.UtcNow.AddMinutes(-2).ToString("o") },
                    { "expires_utc", DateTime.UtcNow.AddMinutes(-1).ToString("o") }, { "action", "delete_event" },
                    { "params", new Dictionary<string, object> { { "track_index", 0 }, { "event_index", 0 } } }
                });
                using (new FileStream(heldPath, FileMode.Open, FileAccess.Read, FileShare.ReadWrite)) first.Tick();
                Assert(first.IsRunning && File.Exists(heldPath) && !File.Exists(Path.Combine(home, "responses", held + ".json")),
                    "held request deferred: connector running, request untouched");
                first.Tick();
                Assert(Protocol.String(Protocol.ReadObject(Path.Combine(home, "responses", held + ".json")), "state") == "failed",
                    "deferred request claimed on the next tick");

                Assert(Protocol.String(diagnostics, "state") == "ready" && Protocol.String(diagnostics, "project_token").Length == 32, "heartbeat reports idle state and project identity");
                Dictionary<string, object> beat = diagnostics["protection"] as Dictionary<string, object>;
                Assert(beat != null && Protocol.String(beat, "state") == "unverified", "without a project read, the heartbeat claims no protection state");
                Assert(Array.IndexOf((object[])diagnostics["capabilities"], "protection") >= 0, "the heartbeat names the protection capability");

                string interrupted = "1123456789abcdef0123456789abcdef";
                File.WriteAllText(Path.Combine(home, "processing", interrupted + ".json"), "unreadable request from interrupted process");
                Protocol.WriteAtomic(Path.Combine(home, "responses", interrupted + ".json"), Protocol.Reply(interrupted, "running",
                    new Dictionary<string, object> { { "action", "edit_event" }, { "revision_before", "00112233445566ff" } }, null));
                first.Stop();
                Assert(!File.Exists(Path.Combine(home, "heartbeat.json")), "stop removes heartbeat");
                // Start-up housekeeping: week-old terminal replies and stale cancel signals go; running replies stay.
                string stale = "4123456789abcdef0123456789abcdef", fresh = "5123456789abcdef0123456789abcdef", oldRunning = "6123456789abcdef0123456789abcdef";
                Protocol.WriteAtomic(Path.Combine(home, "responses", stale + ".json"), Protocol.Reply(stale, "completed", null, null));
                Protocol.WriteAtomic(Path.Combine(home, "responses", fresh + ".json"), Protocol.Reply(fresh, "failed", null, "x"));
                Protocol.WriteAtomic(Path.Combine(home, "responses", oldRunning + ".json"), Protocol.Reply(oldRunning, "running", null, null));
                File.SetLastWriteTimeUtc(Path.Combine(home, "responses", stale + ".json"), DateTime.UtcNow.AddDays(-8));
                File.SetLastWriteTimeUtc(Path.Combine(home, "responses", oldRunning + ".json"), DateTime.UtcNow.AddDays(-8));
                File.WriteAllText(Path.Combine(home, "cancel", "7123456789abcdef0123456789abcdef"), "");
                second.Start();
                Assert(!File.Exists(Path.Combine(home, "responses", stale + ".json")) && File.Exists(Path.Combine(home, "responses", fresh + ".json"))
                    && File.Exists(Path.Combine(home, "responses", oldRunning + ".json")), "old terminal replies pruned, recent and running ones kept");
                Assert(Directory.GetFiles(Path.Combine(home, "cancel")).Length == 0, "stale cancel signals cleared on start");
                response = Protocol.ReadObject(Path.Combine(home, "responses", interrupted + ".json"));
                Assert(Protocol.String(response, "state") == "failed", "processing leftovers failed on restart");
                Assert(Protocol.String(response, "error").Contains("unknown"), "unknown effects disclosed");
                Dictionary<string, object> recovered = Protocol.Object(response["result"], "result");
                Assert(Protocol.Boolean(recovered, "interrupted", false) && Protocol.String(recovered, "revision_before") == "00112233445566ff",
                    "interruption flagged with the recorded revision for explicit comparison");
                object[] listed = Protocol.ReadObject(Path.Combine(home, "heartbeat.json"))["interrupted_jobs"] as object[];
                Assert(listed != null && listed.Length == 1 && (string)listed[0] == interrupted, "heartbeat lists recovered interruptions");
                Assert(!File.Exists(Path.Combine(home, "processing", interrupted + ".json")), "recovery never replays leftover");

                string running = "2123456789abcdef0123456789abcdef";
                File.WriteAllText(Path.Combine(home, "requests", running + ".json"), "invalid request");
                Protocol.WriteAtomic(Path.Combine(home, "responses", running + ".json"), Protocol.Reply(running, "running", null, null));
                second.Tick();
                response = Protocol.ReadObject(Path.Combine(home, "responses", running + ".json"));
                Assert(Protocol.String(response, "state") == "failed" && Protocol.String(response, "error").Contains("not replayed"), "orphan running response blocks mutation retry");

                string corrupt = "8123456789abcdef0123456789abcdef";
                File.WriteAllText(Path.Combine(home, "requests", corrupt + ".json"), "invalid request");
                File.WriteAllText(Path.Combine(home, "responses", corrupt + ".json"), "{broken");
                second.Tick();
                response = Protocol.ReadObject(Path.Combine(home, "responses", corrupt + ".json"));
                Assert(second.IsRunning && Protocol.String(response, "state") == "failed" && Protocol.String(response, "error").Contains("not replayed"),
                    "unreadable reply fails its request without stopping the connector");
                    Seams();
            }
            finally
            {
                first.Stop(); second.Stop();
                Environment.SetEnvironmentVariable("CUTBRIDGE_HOME", prior);
                if (Directory.Exists(home)) Directory.Delete(home, true);
            }
        }

        // ---- Simulated seam tests (no VEGAS: the executor and revision reader are injected). ----
        private static string NewId() { return Guid.NewGuid().ToString("N"); }

        private static string Submit(string home, string action, Dictionary<string, object> parameters, double createdOffset, double expiresIn)
        {
            string id = NewId();
            Protocol.WriteAtomic(Path.Combine(home, "requests", id + ".json"), new Dictionary<string, object>
            {
                { "id", id }, { "created_utc", DateTime.UtcNow.AddSeconds(createdOffset).ToString("o") },
                { "expires_utc", DateTime.UtcNow.AddSeconds(expiresIn).ToString("o") }, { "action", action }, { "params", parameters }
            });
            return id;
        }

        private static Dictionary<string, object> Response(string home, string id)
        {
            return Protocol.ReadObject(Path.Combine(home, "responses", id + ".json"));
        }

        private static int Count(string home, string folder) { return Directory.GetFiles(Path.Combine(home, folder), "*.json").Length; }

        [DllImport("user32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern IntPtr CreateWindowEx(uint exStyle, string className, string title, uint style, int x, int y, int width, int height,
            IntPtr parent, IntPtr menu, IntPtr instance, IntPtr param);
        [DllImport("user32.dll")] private static extern bool DestroyWindow(IntPtr window);

        private static IntPtr StaticWindow(string title)
        {
            return CreateWindowEx(0, "STATIC", title, 0, 0, 0, 10, 10, IntPtr.Zero, IntPtr.Zero, IntPtr.Zero, IntPtr.Zero);
        }

        // CB-04: the render progress fallback reads window text with a bound. On the owner's thread the text is read directly;
        // a window whose thread does not pump messages (VEGAS busy during a render) cannot hold the calling thread.
        private static void BoundedWindowMessages()
        {
            IntPtr own = StaticWindow("Cancel");
            Assert(own != IntPtr.Zero && Bridge.WindowText(own, 64) == "Cancel", "window text read directly on the owner thread");
            DestroyWindow(own);
            IntPtr stuck = IntPtr.Zero;
            using (System.Threading.ManualResetEvent created = new System.Threading.ManualResetEvent(false), release = new System.Threading.ManualResetEvent(false))
            {
                // An MTA thread waiting on an event does not pump messages.
                System.Threading.Thread owner = new System.Threading.Thread(delegate() { stuck = StaticWindow("Cancel"); created.Set(); release.WaitOne(15000); });
                owner.Start();
                Assert(created.WaitOne(10000) && stuck != IntPtr.Zero, "window created on a thread that stops pumping");
                System.Diagnostics.Stopwatch watch = System.Diagnostics.Stopwatch.StartNew();
                string text = Bridge.WindowText(stuck, 64);
                watch.Stop();
                release.Set(); owner.Join(15000);
                Assert(text == null && watch.ElapsedMilliseconds < 2000, "a window whose thread does not answer is not waited for (" + watch.ElapsedMilliseconds + " ms)");
            }
        }

        [MethodImpl(MethodImplOptions.NoInlining)]
        // Auto export off (the default): a render is held until the panel answers, and never runs before it.
        private static void Approval()
        {
            string root = Path.Combine(Path.GetTempPath(), "CutBridge-approval-" + NewId());
            string home = Path.Combine(root, "mailbox"), docs = Path.Combine(root, "docs");
            Directory.CreateDirectory(home); Directory.CreateDirectory(docs);
            Bridge bridge = new Bridge(null, delegate { }, home, false, docs);
            int executed = 0;
            Dictionary<string, object> card = new Dictionary<string, object> { { "file_name", "clip.mp4" }, { "encoder", "gpu" }, { "requested_start", 2.0 }, { "requested_duration", 10.5 } };
            Dictionary<string, object> none = new Dictionary<string, object>(), ran = null;
            bridge.Executor = delegate(string action, Dictionary<string, object> p, DateTime deadline) { executed++; ran = p; return new Dictionary<string, object> { { "ok", true } }; };
            bridge.SummaryReader = delegate(Dictionary<string, object> p) { return card; };
            try
            {
                bridge.Start();
                Dictionary<string, object> beat = Protocol.ReadObject(Path.Combine(home, "heartbeat.json"));
                Assert(!bridge.AutoExport && Protocol.String(beat, "export_mode") == "approval" && Protocol.String(beat, "encoder_preference") == "gpu",
                    "defaults at start: every render waits for approval, GPU preferred");
                Assert(bridge.Interpolation == 0 && (beat["interpolation"] as string) == "off", "frame interpolation is Off at start");
                Assert(beat.ContainsKey("close_media_on_focus_loss") && beat["close_media_on_focus_loss"] == null && bridge.CloseMediaOnFocusLoss == null,
                    "the close-media preference is published, null without VEGAS");
                Assert(!bridge.KeepMediaAlwaysOpen && beat["keep_media_open"] is bool && !(bool)beat["keep_media_open"], "Keep media open is off until the user turns it on");
                bridge.KeepMediaAlwaysOpen = true;
                Assert((bool)Protocol.ReadObject(Path.Combine(home, "settings.json"))["keep_media_open"], "the choice is saved in the mailbox");
                object[] published = beat["actions"] as object[];
                Assert(published != null && Array.IndexOf(published, "replace_media") >= 0 && Array.IndexOf(published, "open_project") >= 0
                    && published.Length == Actions.Supported.Length, "the supported actions are published for the server");

                string held = Submit(home, "render", none, 0, 120);
                bridge.Tick();
                Dictionary<string, object> reply = Response(home, held), result = Protocol.Object(reply["result"], "result");
                Assert(Protocol.String(reply, "state") == "running" && Protocol.Boolean(result, "awaiting_approval", false) && executed == 0 && bridge.AwaitingRender == card,
                    "render held: running reply says awaiting_approval, nothing executed");
                beat = Protocol.ReadObject(Path.Combine(home, "heartbeat.json"));
                Assert(Protocol.String(beat, "state") == "awaiting_approval" && Protocol.Boolean(beat, "busy", false)
                    && Protocol.String(Protocol.Object(beat["approval"], "approval"), "file_name") == "clip.mp4", "heartbeat shows the waiting render and its card");
                string queued = Submit(home, "get_project", none, 0, 120);
                bridge.Tick(); bridge.Tick();
                Assert(executed == 0 && Count(home, "requests") == 1, "other requests stay queued behind the held render");
                bridge.Decide(true); bridge.Tick();
                Assert(Protocol.String(Response(home, held), "state") == "completed" && executed == 1 && bridge.AwaitingRender == null, "approved render runs once");
                Assert(ran != null && Convert.ToDouble(ran["start"]) == 2.0 && Convert.ToDouble(ran["duration"]) == 10.5, "the approved region is the one shown on the card");
                bridge.Tick();
                Assert(Protocol.String(Response(home, queued), "state") == "completed" && executed == 2, "queued request runs after the answer");

                string refused = Submit(home, "render", none, 0, 120);
                bridge.Tick(); bridge.Decide(false); bridge.Decide(true); bridge.Tick();
                reply = Response(home, refused);
                Assert(Protocol.String(reply, "state") == "failed" && Protocol.String(reply, "error").Contains("refused") && executed == 2
                    && Protocol.String(Protocol.Object(reply["result"], "result"), "approval") == "refused", "refused render fails without running; a later click does not change the answer");
                JobRecord last = bridge.History[bridge.History.Count - 1];
                Assert(bridge.DeclinedJobs == 1 && bridge.FailedJobs == 0 && last.Declined == "refused" && !last.Ok, "the panel counts a refused render as declined, not failed");

                string cancelled = Submit(home, "render", none, 0, 120);
                bridge.Tick();
                File.WriteAllText(Path.Combine(home, "cancel", cancelled), "");
                bridge.Tick();
                reply = Response(home, cancelled);
                Assert(Protocol.String(reply, "state") == "failed" && Protocol.String(reply, "error").Contains("Cancelled by the agent") && executed == 2
                    && !File.Exists(Path.Combine(home, "cancel", cancelled)), "agent cancel ends the wait; the signal is cleared");
                Assert(bridge.DeclinedJobs == 2 && bridge.FailedJobs == 0, "a render cancelled before approval is declined too");

                bridge.SummaryReader = delegate(Dictionary<string, object> p) { throw new ArgumentException("Exact installed renderer/template not found; call list_renderers."); };
                string invalid = Submit(home, "render", none, 0, 120);
                bridge.Tick();
                Assert(Protocol.String(Response(home, invalid), "state") == "failed" && Protocol.String(Response(home, invalid), "error").Contains("list_renderers")
                    && bridge.AwaitingRender == null && executed == 2, "an invalid render fails at once instead of asking the user");
                Assert(bridge.FailedJobs == 1 && bridge.DeclinedJobs == 2, "an invalid render is a real failure");
                bridge.SummaryReader = delegate(Dictionary<string, object> p) { return card; };

                string stopped = Submit(home, "render", none, 0, 120);
                bridge.Tick(); bridge.Stop();
                Assert(!bridge.IsRunning && Protocol.String(Response(home, stopped), "state") == "failed" && Protocol.String(Response(home, stopped), "error").Contains("stopped")
                    && Count(home, "processing") == 0 && executed == 2, "stopping CutBridge refuses the waiting render");

                bridge.Start();
                bridge.AutoExport = true; bridge.EncoderPreference = "cpu"; bridge.EncoderPreference = "other";
                beat = Protocol.ReadObject(Path.Combine(home, "heartbeat.json"));
                Assert(Protocol.String(beat, "export_mode") == "auto" && Protocol.String(beat, "encoder_preference") == "cpu", "panel settings published; an unknown preference is ignored");
                bridge.Interpolation = 4; bridge.Interpolation = 5; bridge.Interpolation = 3;
                beat = Protocol.ReadObject(Path.Combine(home, "heartbeat.json"));
                Assert(bridge.Interpolation == 3 && !(beat["interpolation"] is string) && Convert.ToInt32(beat["interpolation"]) == 3, "the frame-rate multiplier is published; an unknown one is ignored");
                bridge.Interpolation = 0;
                beat = Protocol.ReadObject(Path.Combine(home, "heartbeat.json"));
                Assert((beat["interpolation"] as string) == "off", "Off is published as off");
                string auto = Submit(home, "render", none, 0, 120);
                bridge.Tick();
                Assert(Protocol.String(Response(home, auto), "state") == "completed" && executed == 3, "auto export runs the render without asking");
            }
            finally
            {
                bridge.Stop();
                try { Directory.Delete(root, true); } catch (IOException) { }
            }
        }

        private static void Seams()
        {
            string root = Path.Combine(Path.GetTempPath(), "CutBridge-seams-" + Guid.NewGuid().ToString("N"));
            string home = Path.Combine(root, "mailbox"), docs = Path.Combine(root, "docs");
            Directory.CreateDirectory(home); Directory.CreateDirectory(docs);
            List<string> lines = new List<string>();
            Bridge bridge = new Bridge(null, delegate(string text) { lines.Add(text); }, home, false, docs);
            Dictionary<string, object> none = new Dictionary<string, object>();
            try
            {
                // REL-17: a clock that stepped back is clamped; ordinary time is left alone.
                Session clock = new Session();
                Assert(!clock.ClampClock(DateTime.UtcNow.AddSeconds(5)), "clock ahead of the project change is untouched");
                clock.ProjectChangedUtc = DateTime.UtcNow.AddHours(1);
                Assert(clock.ClampClock(DateTime.UtcNow) && clock.ProjectChangedUtc <= DateTime.UtcNow, "stepped-back clock resets the project-change time");

                // Queued before the first Start: refused as a restart, never executed (REL-07).
                Directory.CreateDirectory(Path.Combine(home, "requests"));
                string early = Submit(home, "get_project", none, -30, 90);
                int executed = 0; DateTime seenDeadline = DateTime.MinValue;
                bridge.Executor = delegate(string action, Dictionary<string, object> p, DateTime deadline) { executed++; seenDeadline = deadline; return new Dictionary<string, object> { { "ok", true } }; };
                bridge.Start();
                string token1 = Protocol.String(Protocol.ReadObject(Path.Combine(home, "heartbeat.json")), "project_token");
                bridge.Tick();
                Dictionary<string, object> reply = Response(home, early);
                Assert(Protocol.String(reply, "state") == "failed" && Protocol.String(reply, "error").Contains("restarted") && executed == 0, "request queued before a start is refused without execution");
                bridge.Stop(); bridge.Start();
                Assert(Protocol.String(Protocol.ReadObject(Path.Combine(home, "heartbeat.json")), "project_token") != token1, "project_token renewed by Stop/Start");
                Dictionary<string, object> beat = Protocol.ReadObject(Path.Combine(home, "heartbeat.json"));
                Assert(Protocol.String(beat, "home_source") == "environment" && Protocol.String(beat, "home") == home && beat.ContainsKey("build_sha256"), "heartbeat exposes home, its source and the build identity");

                // Normal completion through the seam; the budget outlasts the queue expiry (PROTO-12).
                string ok = Submit(home, "get_project", none, 0, 120);
                bridge.Tick();
                Assert(Protocol.String(Response(home, ok), "state") == "completed" && executed == 1 && Count(home, "processing") == 0, "seam executor completes a request");
                Assert(seenDeadline > DateTime.UtcNow.AddSeconds(Protocol.ExecutionBudgetSeconds - 30), "executor receives the execution deadline, not the queue expiry");
                string slow = Submit(home, "get_project", none, 0, 2);
                bridge.Executor = delegate(string action, Dictionary<string, object> p, DateTime deadline)
                {
                    System.Threading.Thread.Sleep(2500); Protocol.EnsureFresh(deadline); return new Dictionary<string, object> { { "slept", true } };
                };
                bridge.Tick();
                Assert(Protocol.String(Response(home, slow), "state") == "completed", "execution may outlast expires_utc once claimed");

                // Fallback decision: the handler thread acts only when work is due and Tick has been silent over 1.5 s.
                Assert(!Bridge.HandlerMustAct(10000, 9000, true, true), "recent Tick service: handler does not act");
                Assert(Bridge.HandlerMustAct(10000, 8000, true, false) && Bridge.HandlerMustAct(10000, 8000, false, true), "silent Tick with a cancel or heartbeat due: handler acts");
                Assert(!Bridge.HandlerMustAct(10000, 8000, false, false), "nothing due: handler does nothing");
                BoundedWindowMessages();

                // REL-16: VEGAS busy outside CutBridge (main window title shows progress): state says so, nothing is claimed.
                string uiTitle = "37% - lot3-test.veg - VEGAS Pro 23.0";
                bridge.MainWindowTitle = delegate { return uiTitle; };
                bridge.Executor = delegate(string action, Dictionary<string, object> p, DateTime deadline) { executed++; return new Dictionary<string, object>(); };
                executed = 0;
                string waiting = Submit(home, "get_project", none, 0, 120);
                bridge.Tick();
                beat = Protocol.ReadObject(Path.Combine(home, "heartbeat.json"));
                Assert(Protocol.String(beat, "state") == "rendering" && Protocol.Boolean(beat, "busy", false) && Protocol.String(beat, "action") == "vegas_ui"
                    && beat["job_id"] == null && Convert.ToDouble(beat["render_percent"]) == 37, "UI render: heartbeat rendering, vegas_ui, no job_id, percent from the title");
                Assert(executed == 0 && Count(home, "requests") == 1 && Count(home, "processing") == 0 && !File.Exists(Path.Combine(home, "responses", waiting + ".json")), "request stays queued while VEGAS renders by itself");
                uiTitle = "0% (2 of 108) - Opening project";
                bridge.Tick();
                beat = Protocol.ReadObject(Path.Combine(home, "heartbeat.json"));
                Assert(Protocol.String(beat, "state") == "busy" && Protocol.String(beat, "action") == "vegas_operation" && beat["render_percent"] == null && executed == 0,
                    "project load: heartbeat busy, vegas_operation, nothing claimed");
                Assert(Protocol.String(beat, "external_title") == uiTitle, "external_title published while VEGAS runs its own operation");
                uiTitle = "42% - Building peaks - VEGAS Pro 23.0";
                bridge.Tick();
                beat = Protocol.ReadObject(Path.Combine(home, "heartbeat.json"));
                Assert(Protocol.String(beat, "state") == "busy" && Protocol.String(beat, "action") == "vegas_operation" && Protocol.String(beat, "external_title") == uiTitle && executed == 0,
                    "building peaks: classified as vegas_operation with external_title");
                // Check 8 (2026-12-06): under Missing Media the title stays "100% - ..."; that is an operation waiting on a dialog, not a render.
                uiTitle = "100% - Untitled - VEGAS Pro 23.0";
                bridge.ModalDialogReader = delegate { return new string[] { "Missing Media" }; };
                bridge.Tick();
                beat = Protocol.ReadObject(Path.Combine(home, "heartbeat.json"));
                object[] waitingOn = beat["modal_dialogs"] as object[];
                Assert(Protocol.String(beat, "state") == "busy" && Protocol.String(beat, "action") == "vegas_operation" && beat["render_percent"] == null
                    && waitingOn != null && waitingOn.Length == 1 && (string)waitingOn[0] == "Missing Media" && executed == 0 && Count(home, "requests") == 1,
                    "percent title under a dialog: busy, vegas_operation, the dialog named, nothing claimed");
                bridge.ModalDialogReader = null;
                uiTitle = "lot3-test.veg - VEGAS Pro 23.0";
                bridge.Tick();
                beat = Protocol.ReadObject(Path.Combine(home, "heartbeat.json"));
                Assert(executed == 1 && Count(home, "requests") == 0 && Protocol.String(Response(home, waiting), "state") == "completed" && Protocol.String(beat, "state") == "ready" && !Protocol.Boolean(beat, "busy", true) && beat["external_title"] == null,
                    "queued request claimed once VEGAS is idle again; heartbeat ready and external_title cleared");
                // A request that expired while VEGAS was busy is still refused when it is finally claimed.
                uiTitle = "50% - x - VEGAS Pro 23.0";
                string lapsing = Submit(home, "get_project", none, 0, 1);
                bridge.Tick(); executed = 0; System.Threading.Thread.Sleep(1300);
                uiTitle = null;
                bridge.Tick();
                Assert(Protocol.String(Response(home, lapsing), "state") == "failed" && Protocol.String(Response(home, lapsing), "error").Contains("expired") && executed == 0, "queued request expiry still applies after an external busy period");
                bridge.MainWindowTitle = null;

                // REL-05 & N1: a 2 MiB result becomes a small failed reply keeping revision and revision_before; the connector keeps running.
                bridge.Executor = delegate(string action, Dictionary<string, object> p, DateTime deadline)
                {
                    return new Dictionary<string, object> { { "action", action }, { "revision_before", "aa" }, { "revision", "bb" }, { "blob", new string('x', 2 * Protocol.MaxJsonBytes) } };
                };
                bridge.RevisionReader = delegate { return "aa"; };
                string big = Submit(home, "get_project", none, 0, 120);
                bridge.Tick();
                reply = Response(home, big);
                Assert(Protocol.String(reply, "state") == "failed" && Protocol.String(reply, "error").Contains("1 MiB") && new FileInfo(Path.Combine(home, "responses", big + ".json")).Length < 4096,
                    "oversize read result: small failed reply");
                Assert(bridge.IsRunning && Count(home, "processing") == 0, "connector still running, processing empty after an oversize result");
                string bigEdit = Submit(home, "delete_event", none, 0, 120);
                bridge.Tick();
                reply = Response(home, bigEdit);
                Dictionary<string, object> bigEditResult = Protocol.Object(reply["result"], "result");
                Assert(Protocol.String(reply, "error").Contains("WAS applied") && Protocol.String(reply, "error").Contains("compare revision_before with revision")
                    && !Protocol.String(reply, "error").Contains("revision_after")
                    && Protocol.String(bigEditResult, "revision_before") == "aa" && Protocol.String(bigEditResult, "revision") == "bb",
                    "N1: oversize edit receipt says the edit was applied and keeps both revision_before and revision");

                // C3: an unexpected non-I/O serializer exception must still write a terminal failed reply and clear processing.
                bridge.Executor = delegate(string action, Dictionary<string, object> p, DateTime deadline) { return new ExplodingResult(); };
                string unserializable = Submit(home, "get_project", none, 0, 120);
                bridge.Tick();
                reply = Response(home, unserializable);
                Assert(Protocol.String(reply, "state") == "failed" && Protocol.String(reply, "error").Contains("serialized") && !bridge.IsBusy && Count(home, "processing") == 0 && bridge.IsRunning,
                    "C3: unexpected serialization error produces a terminal failed reply and clears processing");
                Assert(Protocol.String(Protocol.ReadObject(Path.Combine(home, "heartbeat.json")), "state") == "ready",
                    "C3: heartbeat returns to ready after unexpected serialization error");
                string unserializableEdit = Submit(home, "delete_event", none, 0, 120);
                bridge.Tick();
                reply = Response(home, unserializableEdit);
                Assert(Protocol.String(reply, "state") == "failed" && Protocol.String(reply, "error").Contains("WAS applied") && Count(home, "processing") == 0,
                    "C3: unexpected serialization error on an edit states that the command WAS applied");

                // C8: an existing processing/<id>.json must not starve subsequent requests in the queue (with or without terminal reply).
                bridge.Executor = delegate(string action, Dictionary<string, object> p, DateTime deadline) { return new Dictionary<string, object> { { "ok", true } }; };
                string orphanId = "00000000000000000000000000000001";
                string terminalOrphanId = "00000000000000000000000000000002";
                string afterOrphanId = "fffffffffffffffffffffffffffffffe";
                File.WriteAllText(Path.Combine(home, "processing", orphanId + ".json"), "orphan");
                File.WriteAllText(Path.Combine(home, "processing", terminalOrphanId + ".json"), "orphan-terminal");
                Protocol.WriteAtomic(Path.Combine(home, "responses", terminalOrphanId + ".json"), Protocol.Reply(terminalOrphanId, "completed", new Dictionary<string, object> { { "kept", true } }, null));
                foreach (string dupId in new string[] { orphanId, terminalOrphanId, afterOrphanId })
                    Protocol.WriteAtomic(Path.Combine(home, "requests", dupId + ".json"), new Dictionary<string, object>
                    {
                        { "id", dupId }, { "created_utc", DateTime.UtcNow.ToString("o") }, { "expires_utc", DateTime.UtcNow.AddMinutes(2).ToString("o") },
                        { "action", "get_project" }, { "params", none }
                    });
                bridge.Tick();
                Assert(Protocol.String(Response(home, orphanId), "state") == "failed" && Protocol.String(Response(home, orphanId), "error").Contains("not replayed"),
                    "C8: duplicate request colliding with orphan processing file is failed without replay");
                Assert(Protocol.String(Response(home, terminalOrphanId), "state") == "completed" && Protocol.Boolean(Protocol.Object(Response(home, terminalOrphanId)["result"], "result"), "kept", false),
                    "C8: duplicate request with orphan processing file and terminal reply preserves original reply");
                Assert(Protocol.String(Response(home, afterOrphanId), "state") == "completed" && Count(home, "processing") == 0,
                    "C8: subsequent request behind orphan processing files is not starved");

                // C9: a pending terminal reply that stays locked across Stop/Start is delivered on restart instead of reported interrupted.
                string spooled = Submit(home, "get_project", none, 0, 120);
                FileStream spoolHold = null;
                bridge.Executor = delegate(string action, Dictionary<string, object> p, DateTime deadline)
                {
                    spoolHold = new FileStream(Path.Combine(home, "responses", spooled + ".json"), FileMode.Open, FileAccess.Read, FileShare.None);
                    return new Dictionary<string, object> { { "saved", "yes" } };
                };
                bridge.Tick();
                Assert(Protocol.String(Protocol.ReadObject(Path.Combine(home, "heartbeat.json")), "reply_pending") == spooled, "C9: reply is pending while response file is held");
                bridge.Stop();
                spoolHold.Dispose();
                bridge.Start();
                reply = Response(home, spooled);
                Assert(Protocol.String(reply, "state") == "completed" && Protocol.String(Protocol.Object(reply["result"], "result"), "saved") == "yes",
                    "C9: pending completed reply delivered after restart instead of reported interrupted");
                object[] afterSpoolInterrupted = Protocol.ReadObject(Path.Combine(home, "heartbeat.json"))["interrupted_jobs"] as object[];
                Assert(afterSpoolInterrupted != null && afterSpoolInterrupted.Length == 0 && Count(home, "processing") == 0,
                    "C9: delivered pending reply is not listed as interrupted and cleans up processing");

                // REL-06: a throwing executor fails the job only; so does a revision reader that throws.
                bridge.Executor = delegate(string action, Dictionary<string, object> p, DateTime deadline) { throw new InvalidOperationException("boom"); };
                string thrown = Submit(home, "get_project", none, 0, 120);
                bridge.Tick();
                Assert(Protocol.String(Response(home, thrown), "state") == "failed" && Protocol.String(Response(home, thrown), "error").Contains("boom") && bridge.IsRunning, "throwing executor fails the job, not the connector");

                // A6 / B5: partial failure details carried by ActionFailureException appear in the failed reply result without overwriting core diagnostics.
                int revCalls = 0;
                bridge.RevisionReader = delegate { return (++revCalls == 1) ? "rev0" : "rev1"; };
                bridge.Executor = delegate(string action, Dictionary<string, object> p, DateTime deadline)
                {
                    List<object> partialAdded = new List<object>
                    {
                        new Dictionary<string, object> { { "track_index", 0 }, { "event_index", 0 }, { "event_id", "77" }, { "type", "video" } }
                    };
                    throw new ActionFailureException("clip 2 failed. 1 event was already added before this failure (see added_events).",
                        new Dictionary<string, object> { { "added_events", partialAdded }, { "action", "spoofed" } },
                        new InvalidOperationException("clip 2 failed."));
                };
                string partialClips = Submit(home, "add_clips", none, 0, 120);
                bridge.Tick();
                reply = Response(home, partialClips);
                Dictionary<string, object> partialClipResult = Protocol.Object(reply["result"], "result");
                object[] addedEvents = partialClipResult.ContainsKey("added_events") ? partialClipResult["added_events"] as object[] : null;
                Assert(Protocol.String(reply, "state") == "failed" && Protocol.String(partialClipResult, "action") == "add_clips"
                    && Protocol.String(partialClipResult, "revision_before") == "rev0" && Protocol.String(partialClipResult, "revision_after") == "rev1"
                    && Protocol.Boolean(partialClipResult, "timeline_changed", false)
                    && addedEvents != null && addedEvents.Length == 1
                    && Protocol.String(Protocol.Object(addedEvents[0], "event"), "event_id") == "77",
                    "A6: failed add_clips reply preserves added_events alongside revision diagnostics without overwriting action");

                // Batch rollback requested: the job's failure path reads no timeline revision after the undo (a read after
                // Project.Undo() hung VEGAS). The executor's own reads are zeroed on entry; the failed reply carries no revision_after.
                int batchReads = 0;
                bridge.RevisionReader = delegate { batchReads++; return "rev0"; };
                bridge.Executor = delegate(string action, Dictionary<string, object> p, DateTime deadline)
                {
                    batchReads = 0;
                    ActionFailureException undone = new ActionFailureException("Step 2 (edit_event) failed: boom.",
                        new Dictionary<string, object> { { "failed_step", 2 }, { "failed_action", "edit_event" }, { "applied_steps", 2 },
                            { "rollback", "requested" }, { "expected_revision", "rev0" } },
                        new InvalidOperationException("boom."));
                    undone.SkipRevisionRead = true;
                    throw undone;
                };
                string undoneBatch = Submit(home, "batch", none, 0, 120);
                bridge.Tick();
                reply = Response(home, undoneBatch);
                Dictionary<string, object> undoneResult = Protocol.Object(reply["result"], "result");
                Assert(Protocol.String(reply, "state") == "failed" && batchReads == 0 && !undoneResult.ContainsKey("revision_after")
                    && Protocol.String(undoneResult, "rollback") == "requested" && Protocol.String(undoneResult, "revision_before") == "rev0"
                    && Protocol.String(undoneResult, "action") == "batch",
                    "batch undo requested: no timeline read on the failure path, no revision_after, the reply names the rollback");
                bridge.Executor = delegate(string action, Dictionary<string, object> p, DateTime deadline)
                {
                    List<object> partialProxies = new List<object>
                    {
                        new Dictionary<string, object> { { "path", "C:\\media\\a.mp4" }, { "proxy", "C:\\media\\a.mp4.sfvp0" }, { "exists", false } }
                    };
                    throw new ActionFailureException("proxy 2 failed. 1 proxy was already started before this failure (see started).",
                        new Dictionary<string, object> { { "started", partialProxies } },
                        new InvalidOperationException("proxy 2 failed."));
                };
                string partialProxyJob = Submit(home, "generate_proxies", none, 0, 120);
                bridge.Tick();
                reply = Response(home, partialProxyJob);
                Dictionary<string, object> partialProxyResult = Protocol.Object(reply["result"], "result");
                object[] startedProxies = partialProxyResult.ContainsKey("started") ? partialProxyResult["started"] as object[] : null;
                Assert(Protocol.String(reply, "state") == "failed" && Protocol.String(partialProxyResult, "action") == "generate_proxies"
                    && startedProxies != null && startedProxies.Length == 1
                    && Protocol.String(Protocol.Object(startedProxies[0], "proxy"), "path") == "C:\\media\\a.mp4",
                    "B5: failed generate_proxies reply preserves started proxies");
                executed = 0;
                bridge.Executor = delegate(string action, Dictionary<string, object> p, DateTime deadline) { executed++; return new Dictionary<string, object>(); };
                bridge.RevisionReader = delegate { throw new NullReferenceException("no project"); };
                string noRevision = Submit(home, "delete_event", none, 0, 120);
                bridge.Tick();
                reply = Response(home, noRevision);
                Assert(Protocol.String(reply, "state") == "failed" && Protocol.String(reply, "error").Contains("nothing was changed") && executed == 0 && bridge.IsRunning && Count(home, "processing") == 0,
                    "exception before the running reply: failed reply, nothing executed, connector running");

                // REL-06: a terminal reply that cannot be written is retried on later ticks.
                bridge.RevisionReader = delegate { return "bb"; };
                string held = Submit(home, "get_project", none, 0, 120);
                FileStream hold = null;
                bridge.Executor = delegate(string action, Dictionary<string, object> p, DateTime deadline)
                {
                    hold = new FileStream(Path.Combine(home, "responses", held + ".json"), FileMode.Open, FileAccess.Read, FileShare.None);
                    return new Dictionary<string, object> { { "done", true } };
                };
                bridge.Tick();
                Assert(bridge.IsRunning && !bridge.IsBusy && Protocol.String(Protocol.ReadObject(Path.Combine(home, "heartbeat.json")), "reply_pending") == held, "reply write failure keeps the connector running with the reply pending");
                Assert(Count(home, "processing") == 1, "request stays in processing while its reply is pending");
                string queuedUi = Submit(home, "get_project", none, 0, 120);
                bridge.Tick();
                Assert(!File.Exists(Path.Combine(home, "responses", queuedUi + ".json")), "no new request is claimed while a reply is pending");
                hold.Dispose();
                bridge.Executor = delegate(string action, Dictionary<string, object> p, DateTime deadline) { return new Dictionary<string, object>(); };
                bridge.Tick();
                Assert(Protocol.String(Response(home, held), "state") == "completed" && Count(home, "processing") == 0, "pending reply delivered once the file is released");
                bridge.Tick();
                Assert(Protocol.String(Response(home, queuedUi), "state") == "completed", "queued request runs after the pending reply");

                // CB-03: VEGAS change notifications. One delivered after a mutation ends but before the next Tick is that
                // mutation's own (measured live: 8 ms after a failed add_effect); a later one, or one after a read job, revokes.
                string edit = Submit(home, "edit_event", none, 0, 120);
                bridge.Tick();
                Assert(Protocol.String(Response(home, edit), "state") == "completed", "seam mutation completed");
                bridge.State.LastJobId = edit; bridge.State.UndoRevoked = false; // as Actions.Execute records a completed mutation
                bridge.OnHostChange(null, EventArgs.Empty);
                Assert(!bridge.State.UndoRevoked, "a notification delivered right after the mutation, before the next Tick, is its own");
                bridge.Tick();
                bridge.OnHostChange(null, EventArgs.Empty);
                Assert(bridge.State.UndoRevoked, "a notification after the next Tick revokes undo_last");
                bridge.State.UndoRevoked = false;
                string afterRead = Submit(home, "get_project", none, 0, 120);
                bridge.Tick();
                Assert(Protocol.String(Response(home, afterRead), "state") == "completed", "seam read completed");
                bridge.OnHostChange(null, EventArgs.Empty);
                Assert(bridge.State.UndoRevoked, "a notification right after a read job is not a mutation's own: it revokes");
                bridge.State.LastJobId = null;

                // The review panel: the heartbeat lists the answers this window wrote, at most the last 32.
                for (int written = 0; written < 40; written++) bridge.PanelAnswerWritten("digest" + written);
                System.Collections.ICollection listed = (System.Collections.ICollection)Protocol.ReadObject(Path.Combine(home, "heartbeat.json"))["panel_answers"];
                List<string> names = new List<string>(); foreach (object name in listed) names.Add((string)name);
                Assert(names.Count == 32 && names.Contains("digest39") && !names.Contains("digest7"), "the heartbeat lists the last 32 answers the window wrote");

                // The review panel: a change by hand makes the last read revision old. No revision is claimed until the timeline is read again.
                int panelReads = 0;
                bridge.RevisionReader = delegate { panelReads++; bridge.OnHostChange(null, EventArgs.Empty); return "2222222222222222"; };
                bridge.State.LastReadRevision = "1111111111111111";
                Assert(bridge.PanelRevision == "1111111111111111" && panelReads == 0, "an untouched project costs the panel no read");
                bridge.OnHostChange(null, EventArgs.Empty);
                Assert(bridge.PanelRevision == null && panelReads == 0, "while VEGAS is being edited by hand no revision is claimed and nothing is read");
                bridge.State.HandChangedMs -= 1500;
                Assert(bridge.PanelRevision == "2222222222222222" && bridge.PanelRevision == "2222222222222222" && panelReads == 1, "once quiet, the timeline is read once, and that read is not taken for another change");
                bridge.OnHostChange(null, EventArgs.Empty); bridge.State.HandChangedMs -= 1500;
                bridge.RevisionReader = delegate { throw new InvalidOperationException("no project"); };
                bool failedRead = false;
                try { string ignored = bridge.PanelRevision; } catch (InvalidOperationException) { failedRead = true; }
                Assert(failedRead && bridge.PanelRevision == null, "a read that fails leaves no revision, never the old one");

                // REL-01 recovery (simulated): an interrupted render reports its output and drops the orphan partial.
                bridge.Stop();
                string outDir = Path.Combine(root, "out"); Directory.CreateDirectory(outDir);
                string output = Path.Combine(outDir, "final.mp4");
                File.WriteAllText(output, "12345");
                string jobId = NewId();
                string partial = OutputRules.RenderPartialPath(output, jobId);
                File.WriteAllText(partial, "partial");
                Protocol.WriteAtomic(Path.Combine(home, "processing", jobId + ".json"), new Dictionary<string, object>
                {
                    { "id", jobId }, { "action", "render" }, { "params", new Dictionary<string, object> { { "path", output } } }
                });
                string readOnly = NewId();
                Protocol.WriteAtomic(Path.Combine(home, "processing", readOnly + ".json"), new Dictionary<string, object> { { "id", readOnly }, { "action", "get_project" }, { "params", none } });
                string unc = NewId();
                Protocol.WriteAtomic(Path.Combine(home, "processing", unc + ".json"), new Dictionary<string, object>
                {
                    { "id", unc }, { "action", "render" }, { "params", new Dictionary<string, object> { { "path", @"\\attacker.invalid\share\x.mp4" } } }
                });
                bridge.Start();
                Dictionary<string, object> recovered = Protocol.Object(Response(home, jobId)["result"], "result");
                Assert(Protocol.String(recovered, "output_path") == output && Protocol.Boolean(recovered, "output_exists", false) && Protocol.Integer(recovered, "output_bytes", 0, 1000, -1) == 5,
                    "interrupted render reply carries output_path, output_exists and output_bytes");
                Assert(!File.Exists(partial) && File.Exists(output), "orphan partial removed, previous output untouched");
                Assert(Protocol.String(Response(home, readOnly), "error").Contains("No edit was made"), "interrupted read-only request says no edit was made");
                Assert(Protocol.String(Protocol.Object(Response(home, unc)["result"], "result"), "output_check").Contains("UNC"), "interrupted request with a UNC path is reported without touching the network");
                object[] detail = Protocol.ReadObject(Path.Combine(home, "heartbeat.json"))["interrupted_detail"] as object[];
                Assert(detail != null && detail.Length == 3, "heartbeat lists recovered interruptions with timestamps");

                // REL-18: orphan temporary files older than an hour go, fresh ones stay; 5000 aged replies prune quickly.
                bridge.Stop();
                string oldTemp = Path.Combine(home, "responses", NewId() + ".json." + NewId() + ".tmp");
                string freshTemp = Path.Combine(home, "requests", NewId() + ".json." + NewId() + ".tmp");
                File.WriteAllText(oldTemp, "x"); File.WriteAllText(freshTemp, "x");
                File.SetLastWriteTimeUtc(oldTemp, DateTime.UtcNow.AddHours(-3));
                string runningOld = NewId();
                Protocol.WriteAtomic(Path.Combine(home, "responses", runningOld + ".json"), Protocol.Reply(runningOld, "running", null, null));
                File.SetLastWriteTimeUtc(Path.Combine(home, "responses", runningOld + ".json"), DateTime.UtcNow.AddDays(-9));
                for (int i = 0; i < 5000; i++)
                {
                    string old = NewId(); string file = Path.Combine(home, "responses", old + ".json");
                    File.WriteAllText(file, "{\"id\":\"" + old + "\",\"state\":\"completed\",\"result\":{},\"error\":null}");
                    File.SetLastWriteTimeUtc(file, DateTime.UtcNow.AddDays(-9));
                }
                System.Diagnostics.Stopwatch watch = System.Diagnostics.Stopwatch.StartNew();
                bridge.Start();
                watch.Stop();
                Assert(!File.Exists(oldTemp) && File.Exists(freshTemp), "stale temporary file pruned, fresh one kept");
                Assert(File.Exists(Path.Combine(home, "responses", runningOld + ".json")), "old running reply kept as the replay guard");
                Assert(Count(home, "responses") < 4500, "aged terminal replies pruned at start, bounded by the 3 s pass budget (left " + Count(home, "responses") + " in " + watch.ElapsedMilliseconds + " ms)");
                Assert(watch.ElapsedMilliseconds < 8000, "Start with 5000 aged replies stays within its time budget");
                bridge.Stop();

                // REL-14: a sidecar home that does not exist is refused without creating it; a changed sidecar is reported.
                string missing = Path.Combine(root, "moved-away");
                Bridge moved = new Bridge(null, delegate { }, missing, true, docs);
                bool refused = false;
                try { moved.Start(); } catch (DirectoryNotFoundException error) { refused = error.Message.Contains("Install-Vegas.ps1") && error.Message.Contains(missing); }
                Assert(refused && !Directory.Exists(missing) && !moved.IsRunning, "missing sidecar home refused with an installation hint and nothing created");
                string ext = Path.Combine(docs, "Vegas Application Extensions"); Directory.CreateDirectory(ext);
                File.WriteAllText(Path.Combine(ext, "CutBridge.home"), home);
                Bridge fromSidecar = new Bridge(null, delegate { }, home, true, docs);
                fromSidecar.Start();
                Assert(fromSidecar.HomeMismatch == null && Protocol.String(Protocol.ReadObject(Path.Combine(home, "heartbeat.json")), "home_source") == "sidecar", "matching sidecar: no mismatch, source reported");
                File.WriteAllText(Path.Combine(ext, "CutBridge.home"), Path.Combine(root, "other"));
                fromSidecar.Tick();
                Assert(fromSidecar.HomeMismatch != null && fromSidecar.HomeMismatch.Contains("other"), "C2: live sidecar change detected on Tick without restart");
                Assert(Protocol.String(Protocol.ReadObject(Path.Combine(home, "heartbeat.json")), "sidecar_home").Contains("other"), "C2: updated sidecar_home published in heartbeat on Tick");
                fromSidecar.Stop();

                // C7: a sidecar home ending in work\bridge without a sibling cutbridge folder is refused on Start.
                string orphanBridge = Path.Combine(root, "moved-repo", "work", "bridge");
                Directory.CreateDirectory(orphanBridge);
                Bridge orphan = new Bridge(null, delegate { }, orphanBridge, true, docs);
                bool orphanRefused = false;
                try { orphan.Start(); } catch (DirectoryNotFoundException error) { orphanRefused = error.Message.Contains("Install-Vegas.ps1") && error.Message.Contains("cutbridge"); }
                Assert(orphanRefused && !orphan.IsRunning, "C7: sidecar work\\bridge without sibling cutbridge folder is refused");
                orphan.Stop();

                // C12: open VEGAS #32770 modal dialogs are surfaced in heartbeat.json on Tick and cleared when closed.
                bridge.Start();
                string[] openDialogs = new string[] { "Missing Media" };
                bridge.ModalDialogReader = delegate { return openDialogs; };
                bridge.Tick();
                object[] beatDialogs = Protocol.ReadObject(Path.Combine(home, "heartbeat.json"))["modal_dialogs"] as object[];
                Assert(beatDialogs != null && beatDialogs.Length == 1 && (string)beatDialogs[0] == "Missing Media",
                    "C12: visible modal dialogs published in heartbeat.json");
                openDialogs = new string[0];
                bridge.Tick();
                beatDialogs = Protocol.ReadObject(Path.Combine(home, "heartbeat.json"))["modal_dialogs"] as object[];
                Assert(beatDialogs != null && beatDialogs.Length == 0, "C12: closed modal dialogs cleared in heartbeat.json");
                bridge.ModalDialogReader = null;

                // C10: concurrent handler-thread and UI-thread heartbeats never collide or overwrite final ready state.
                bridge.AutoExport = true;
                Exception workerError = null;
                bool keepHammering = true;
                System.Threading.Thread worker = new System.Threading.Thread(delegate()
                {
                    try
                    {
                        while (keepHammering)
                        {
                            bridge.ServiceRenderHeartbeatForTest();
                            System.Threading.Thread.Sleep(2);
                        }
                    }
                    catch (Exception error) { workerError = error; }
                });
                bridge.Executor = delegate(string action, Dictionary<string, object> p, DateTime deadline)
                {
                    worker.Start();
                    System.Threading.Thread.Sleep(80);
                    return new Dictionary<string, object> { { "rendered", true } };
                };
                string renderJob = Submit(home, "render", none, 0, 120);
                bridge.Tick();
                // Keep hammering briefly after Finish() cleared IsBusy while toggling panel settings on the UI thread.
                for (int i = 0; i < 10; i++)
                {
                    bridge.EncoderPreference = (i % 2 == 0) ? "cpu" : "gpu";
                    System.Threading.Thread.Sleep(5);
                }
                keepHammering = false;
                Assert(worker.Join(10000) && workerError == null, "C10: concurrent handler-thread heartbeats completed with no exception");
                beat = Protocol.ReadObject(Path.Combine(home, "heartbeat.json"));
                Assert(Protocol.String(Response(home, renderJob), "state") == "completed"
                    && Protocol.String(beat, "state") == "ready" && !Protocol.Boolean(beat, "busy", true),
                    "C10: handler thread never overwrites ready heartbeat after render completes");

                // C1: process-exit cleanup removes heartbeat.json without VEGAS calls, and a fresh connector starts with approval mode.
                Assert(File.Exists(Path.Combine(home, "heartbeat.json")), "C1: heartbeat exists before exit cleanup");
                bridge.CleanupOnProcessExit();
                Assert(!File.Exists(Path.Combine(home, "heartbeat.json")), "C1: process-exit cleanup removes heartbeat.json");
                bridge.Stop();
                Protocol.WriteAtomic(Path.Combine(home, "settings.json"), new Dictionary<string, object> { { "keep_media_open", true } });
                Bridge freshBridge = new Bridge(null, delegate { }, home, false, docs);
                Assert(!freshBridge.KeepMediaAlwaysOpen && freshBridge.CloseMediaOnFocusLoss == null,
                    "S2: before Start, KeepMediaAlwaysOpen is false and CloseMediaOnFocusLoss is null");
                freshBridge.Start();
                Assert(freshBridge.KeepMediaAlwaysOpen && freshBridge.CloseMediaOnFocusLoss == null,
                    "S2: Start loads keep_media_open=true even while CloseMediaOnFocusLoss stays null (unreadable/no VEGAS)");
                beat = Protocol.ReadObject(Path.Combine(home, "heartbeat.json"));
                Assert(!freshBridge.AutoExport && Protocol.String(beat, "export_mode") == "approval",
                    "C1: fresh connector always starts with export_mode approval");
                freshBridge.Stop();

                Assert(lines.Count > 0, "bridge logged its activity");
                Approval();
            }
            finally
            {
                bridge.Stop();
                try { Directory.Delete(root, true); } catch (IOException) { }
            }
        }
    }
}
