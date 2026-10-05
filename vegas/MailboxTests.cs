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

        [MethodImpl(MethodImplOptions.NoInlining)]
        private static void Run(string fixture)
        {
            string prior = Environment.GetEnvironmentVariable("CUTBRIDGE_HOME");
            string home = Path.Combine(Path.GetTempPath(), "CutBridge-mailbox-tests-" + Guid.NewGuid().ToString("N"));
            Environment.SetEnvironmentVariable("CUTBRIDGE_HOME", home);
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
                first.Tick();
                // Force a fresh heartbeat without waiting for the normal two-second interval.
                first.Stop(); first.Start(); first.Tick();
                Dictionary<string, object> diagnostics = Protocol.ReadObject(Path.Combine(home, "heartbeat.json"));
                Assert(first.IsRunning, "non-request files excluded without failure");
                Assert(Protocol.Integer(diagnostics, "request_count", 0, Int32.MaxValue, -1) == 0
                    && Protocol.Integer(diagnostics, "all_files", 0, Int32.MaxValue, -1) >= 3, "diagnostics distinguish files from valid requests");
                Assert(Protocol.Boolean(diagnostics, "request_probe_exists", false), "diagnostic marker visible by direct file lookup");
                Assert(File.Exists(Path.Combine(home, "requests", "invalid.json")), "invalid filename untouched");
                Assert(File.Exists(Path.Combine(home, "requests", "0123456789abcdef0123456789abcdef.json.tmp")), "unpublished temporary sibling untouched");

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

        [MethodImpl(MethodImplOptions.NoInlining)]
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
                uiTitle = "lot3-test.veg - VEGAS Pro 23.0";
                bridge.Tick();
                beat = Protocol.ReadObject(Path.Combine(home, "heartbeat.json"));
                Assert(executed == 1 && Count(home, "requests") == 0 && Protocol.String(Response(home, waiting), "state") == "completed" && Protocol.String(beat, "state") == "ready" && !Protocol.Boolean(beat, "busy", true),
                    "queued request claimed once VEGAS is idle again; heartbeat ready");
                // A request that expired while VEGAS was busy is still refused when it is finally claimed.
                uiTitle = "50% - x - VEGAS Pro 23.0";
                string lapsing = Submit(home, "get_project", none, 0, 1);
                bridge.Tick(); executed = 0; System.Threading.Thread.Sleep(1300);
                uiTitle = null;
                bridge.Tick();
                Assert(Protocol.String(Response(home, lapsing), "state") == "failed" && Protocol.String(Response(home, lapsing), "error").Contains("expired") && executed == 0, "queued request expiry still applies after an external busy period");
                bridge.MainWindowTitle = null;

                // REL-05: a 2 MiB result becomes a small failed reply; the connector keeps running.
                bridge.Executor = delegate(string action, Dictionary<string, object> p, DateTime deadline)
                {
                    return new Dictionary<string, object> { { "action", action }, { "revision_before", "aa" }, { "blob", new string('x', 2 * Protocol.MaxJsonBytes) } };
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
                Assert(Protocol.String(reply, "error").Contains("WAS applied") && Protocol.String(Protocol.Object(reply["result"], "result"), "revision_before") == "aa", "oversize edit receipt says the edit was applied and keeps revision_before");

                // REL-06: a throwing executor fails the job only; so does a revision reader that throws.
                bridge.Executor = delegate(string action, Dictionary<string, object> p, DateTime deadline) { throw new InvalidOperationException("boom"); };
                string thrown = Submit(home, "get_project", none, 0, 120);
                bridge.Tick();
                Assert(Protocol.String(Response(home, thrown), "state") == "failed" && Protocol.String(Response(home, thrown), "error").Contains("boom") && bridge.IsRunning, "throwing executor fails the job, not the connector");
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
                fromSidecar.Stop(); fromSidecar.Start();
                Assert(fromSidecar.HomeMismatch != null && fromSidecar.HomeMismatch.Contains("other"), "sidecar naming another folder is exposed");
                fromSidecar.Stop();
                Assert(lines.Count > 0, "bridge logged its activity");
            }
            finally
            {
                bridge.Stop();
                try { Directory.Delete(root, true); } catch (IOException) { }
            }
        }
    }
}
