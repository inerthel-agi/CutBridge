using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using ScriptPortal.Vegas;

namespace CutBridge.VegasConnector
{
    // Connector state that outlives one request. All members are used on the VEGAS UI thread.
    internal sealed class Session
    {
        internal string ProjectToken = Guid.NewGuid().ToString("N");
        internal DateTime ProjectChangedUtc = DateTime.UtcNow;
        internal DateTime RequestCreatedUtc;
        internal string JobId, Action, RevisionBefore;
        // Last completed timeline mutation; undo_last only reverts it while the timeline is unchanged since.
        internal string LastJobId, LastAction, LastRevisionBefore, LastRevisionAfter;
        // Set while project.Render runs, so a cancel signal seen during progress can stop it.
        internal RenderArgs ActiveRender;

        internal void ProjectChanged()
        {
            ProjectToken = Guid.NewGuid().ToString("N"); ProjectChangedUtc = DateTime.UtcNow;
            LastJobId = LastAction = LastRevisionBefore = LastRevisionAfter = null;
        }

        // A wall clock stepped back (VM resume, time sync) must not leave "project changed" in the future:
        // every later write would then be refused until the clock catches up.
        internal bool ClampClock(DateTime nowUtc)
        {
            if (nowUtc >= ProjectChangedUtc) return false;
            ProjectChangedUtc = nowUtc; return true;
        }
    }

    // One finished job, for the window's job track.
    internal sealed class JobRecord
    {
        internal string Action;
        internal DateTime Started, Ended;
        internal bool Ok;
    }

    internal sealed class Bridge
    {
        private readonly Vegas vegas;
        private readonly Action<string> log;
        private readonly string home;
        private readonly bool homeFromSidecar;
        private readonly string documents;
        private readonly Session session = new Session();
        private FileStream connectorLock;
        // Throttles use a monotonic clock: a wall-clock step back must not silence the heartbeat.
        private readonly Stopwatch clock = Stopwatch.StartNew();
        private long heartbeatMs = -1, lastCancelMs = -1, lastPruneMs;
        private DateTime startedUtc;
        private DateTime lastScanUtc;
        private DateTime jobStartedUtc;
        private double renderPercent = -1;
        private int requestCount;
        private int allFiles, allEntries;
        private bool requestsDirectoryExists, requestProbeExists;
        private string lastRequestId;
        private string lastClaimError;
        private string sidecarHome;
        private int uiThreadId;
        private string probedJob, threadLoggedJob, pressedInfo;
        // RenderProgress is raised on a worker thread: the handler only records these under progressLock; Tick does the rest.
        private readonly object progressLock = new object();
        private double progressPercent = -1;
        private int progressThread;
        private long lastServiceMs;                 // clock time of the last ServiceRender run by Tick (guarded by progressLock)
        private string tickPathLoggedJob, handlerPathLoggedJob;
        private readonly object serviceLock = new object();
        // VEGAS busy outside CutBridge (a render or load started from the VEGAS UI), seen in the main window title.
        private string externalKind;      // null, "render" or "operation"
        private double externalPercent = -1;
        private PendingReply pending;
        private static string buildSha;
        private readonly List<string> recoveredInterrupted = new List<string>();
        private readonly List<object> recoveredDetail = new List<object>();
        internal bool IsRunning { get { return connectorLock != null; } }
        internal bool IsBusy { get; private set; }
        // Read by the window to show what the connector is doing; all are written on the UI thread.
        internal string CurrentAction { get { return IsBusy ? session.Action : null; } }
        internal DateTime JobStartedUtc { get { return jobStartedUtc; } }
        internal double RenderPercent { get { return IsBusy && session.Action == "render" ? renderPercent : -1; } }
        internal readonly List<JobRecord> History = new List<JobRecord>();
        internal int CompletedJobs { get; private set; }
        internal int FailedJobs { get; private set; }
        // The mailbox this connector actually uses, and a warning when CutBridge.home now names another folder.
        internal string Home { get { return home; } }
        internal string HomeMismatch
        {
            get
            {
                if (!homeFromSidecar || sidecarHome == null || sidecarHome.Length == 0) return null;
                try { if (String.Equals(Path.GetFullPath(sidecarHome), Path.GetFullPath(home), StringComparison.OrdinalIgnoreCase)) return null; }
                catch (ArgumentException) { }
                return "CutBridge.home now names " + sidecarHome + " but this connector uses " + home + ". Restart the extension.";
            }
        }
        // Test seams (simulated mailbox tests): run an action without a VEGAS project, and read its revision.
#pragma warning disable 0649 // assigned only by MailboxTests
        internal Func<string, Dictionary<string, object>, DateTime, object> Executor;
        internal Func<string> RevisionReader;
        internal Func<string> MainWindowTitle;
#pragma warning restore 0649

        private sealed class PendingReply
        {
            internal string Id, Path, State, Error, Action;
            internal object Result;
        }

        internal Bridge(Vegas host, Action<string> logger)
            : this(host, logger, Protocol.Home(), Protocol.HomeFromSidecar(), Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments)) { }

        internal Bridge(Vegas host, Action<string> logger, string mailbox, bool fromSidecar, string documentsFolder)
        {
            vegas = host; log = logger; home = mailbox; homeFromSidecar = fromSidecar; documents = documentsFolder;
        }

        internal void Start()
        {
            if (IsRunning) return;
            // A sidecar that names a missing folder means a moved or recloned CutBridge: do not recreate the old mailbox.
            if (homeFromSidecar && !Directory.Exists(home))
                throw new DirectoryNotFoundException("Mailbox folder not found: " + home + ". Run scripts/Install-Vegas.ps1 from the current CutBridge folder.");
            foreach (string dir in new string[] { "requests", "processing", "responses", "cancel" })
                Directory.CreateDirectory(Path.Combine(home, dir));
            connectorLock = new FileStream(Path.Combine(home, "connector.lock"), FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None);
            try
            {
                // A restart renews the project identity (the open project may have changed while stopped) and
                // marks the instant before which queued requests are refused instead of executed.
                session.ProjectChanged(); startedUtc = session.ProjectChangedUtc; pending = null;
                uiThreadId = System.Threading.Thread.CurrentThread.ManagedThreadId;
                recoveredInterrupted.Clear(); recoveredDetail.Clear();
                RecoverInterrupted(); PruneMailbox(true); lastPruneMs = clock.ElapsedMilliseconds; Heartbeat(true);
                if (vegas != null)
                {
                    vegas.ProjectOpened += OnProjectChanged; vegas.ProjectClosed += OnProjectChanged;
                    vegas.RenderProgress += OnRenderProgress;
                }
                log("Connected to " + home + (homeFromSidecar ? " (CutBridge.home)" : " (CUTBRIDGE_HOME)") + ". Commands can edit the open VEGAS project.");
            }
            catch { Stop(); throw; }
        }

        internal void Stop()
        {
            if (IsBusy) return;
            if (connectorLock == null) return;
            if (pending != null)
            {
                if (TryDeliver(pending)) log("Delivered the pending reply for " + pending.Id + " before stopping.");
                else log("Reply for " + pending.Id + " could not be written; it stays in processing and is reported failed (effects unknown) on the next start.");
                pending = null;
            }
            if (vegas != null)
            {
                vegas.ProjectOpened -= OnProjectChanged; vegas.ProjectClosed -= OnProjectChanged;
                vegas.RenderProgress -= OnRenderProgress;
            }
            if (!Protocol.DeleteQuietly(Path.Combine(home, "heartbeat.json"))) log("Heartbeat cleanup: the file is held; it will go stale.");
            connectorLock.Dispose(); connectorLock = null;
            log("Stopped.");
        }

        // Every VEGAS event handler has its own exception boundary: an exception must not reach VEGAS.
        private void OnProjectChanged(object sender, EventArgs args)
        {
            try
            {
                session.ProjectChanged();
                if (IsRunning) Heartbeat(true);
            }
            catch (Exception error) { Contain("ProjectOpened/Closed handler", error); }
        }

        private void Contain(string where, Exception error)
        {
            try { log(where + ": " + error.Message); } catch (Exception) { }
        }

        // VEGAS raises progress on a worker thread while a synchronous render blocks the request. The handler only
        // records the values; Tick (UI thread) writes the heartbeat and presses Cancel (vegas_cancel_render drops cancel/<job_id>).
        private void OnRenderProgress(object sender, RenderStatusEventArgs args)
        {
            try
            {
                double percent = Convert.ToDouble(args.PercentComplete);
                long since;
                lock (progressLock) { progressPercent = percent; progressThread = System.Threading.Thread.CurrentThread.ManagedThreadId; since = lastServiceMs; }
                // Safety net: if Tick does not run while project.Render blocks the UI thread, act from this thread as before.
                string job = session.JobId; long now = clock.ElapsedMilliseconds;
                if (IsRunning && IsBusy && session.Action == "render" && job != null)
                {
                    bool cancel = session.ActiveRender != null && File.Exists(CancelPath(job));
                    bool due = heartbeatMs < 0 || now - heartbeatMs >= 2000;
                    if (HandlerMustAct(now, since, cancel, due))
                    {
                        if (handlerPathLoggedJob != job) { handlerPathLoggedJob = job; log("Tick is not running during render; using the handler thread."); }
                        ServiceRender(true);
                    }
                }
            }
            catch (Exception error) { Contain("RenderProgress handler", error); }
        }

        // Pure decision: the handler thread acts itself only when work is due and Tick has been silent for over 1.5 s.
        internal static bool HandlerMustAct(long nowMs, long lastTickServiceMs, bool cancelPending, bool heartbeatDue)
        {
            return (cancelPending || heartbeatDue) && nowMs - lastTickServiceMs > 1500;
        }

        // Once per Tick while a CutBridge render runs (UI thread), or from the RenderProgress handler as the fallback.
        private void ServiceRender(bool fromHandler)
        {
            if (!System.Threading.Monitor.TryEnter(serviceLock)) return;
            try
            {
                double percent; int thread;
                lock (progressLock) { percent = progressPercent; thread = progressThread; if (!fromHandler) lastServiceMs = clock.ElapsedMilliseconds; }
                if (!fromHandler && session.JobId != null && tickPathLoggedJob != session.JobId)
                { tickPathLoggedJob = session.JobId; log("Render service path: Tick (UI thread)."); }
                if (percent >= 0) renderPercent = percent;
                // Measurement probe (REL-19): which thread raises the event, once per job.
                if (thread != 0 && session.JobId != null && threadLoggedJob != session.JobId)
                {
                    threadLoggedJob = session.JobId;
                    log("Probe: RenderProgress raised on thread " + thread + "; connector UI thread " + uiThreadId + (thread == uiThreadId ? " (same)." : " (DIFFERENT)."));
                }
                RenderArgs active = session.ActiveRender;
                if (active != null && session.JobId != null && File.Exists(CancelPath(session.JobId))
                    && (lastCancelMs < 0 || clock.ElapsedMilliseconds - lastCancelMs > 2000))
                {
                    lastCancelMs = clock.ElapsedMilliseconds; active.CancelRender = true;
                    log(PressRenderCancel() ? "Pressed Cancel in the VEGAS main window (" + session.JobId + "): " + pressedInfo + "."
                        : "Cancel requested, but the VEGAS main window shows no render progress with a Cancel button (" + session.JobId + "); nothing pressed.");
                }
                if (fromHandler && IsRunning) Heartbeat(false);
            }
            catch (Exception error) { Contain("render service", error); }
            finally { System.Threading.Monitor.Exit(serviceLock); }
        }

        // Main window handle, or Zero when there is no host (tests) or it cannot be read.
        private IntPtr MainWindowHandle()
        {
            try { return vegas == null || vegas.MainWindow == null ? IntPtr.Zero : vegas.MainWindow.Handle; }
            catch (Exception) { return IntPtr.Zero; }
        }

        // The seam supplies a title that is taken as the main window's; the real read checks the window class too.
        private string ReadMainTitle()
        {
            if (MainWindowTitle != null) return MainWindowTitle();
            IntPtr main = MainWindowHandle();
            if (main == IntPtr.Zero) return null;
            StringBuilder title = new StringBuilder(256), cls = new StringBuilder(64);
            GetWindowText(main, title, 256); GetClassName(main, cls, 64);
            return cls.ToString().StartsWith("Vegas.Class", StringComparison.OrdinalIgnoreCase) ? title.ToString() : null;
        }

        // UI thread, from Tick when no CutBridge job runs: is VEGAS busy with its own render or load?
        // Returns true when the state changed (the heartbeat is then forced).
        private bool PollExternalBusy()
        {
            string kind = null, title = null; double percent = -1; bool loading;
            try { title = ReadMainTitle(); } catch (Exception error) { Contain("main window title", error); }
            if (title != null && Protocol.IsMainWindowProgress("Vegas.Class", title, out percent, out loading)) kind = loading ? "operation" : "render";
            bool changed = kind != externalKind;
            externalKind = kind; externalPercent = kind == "render" ? percent : -1;
            if (changed) log(kind == null ? "VEGAS is no longer busy outside CutBridge." : "VEGAS is busy outside CutBridge (" + kind + "): requests wait.");
            return changed;
        }

        // RenderArgs.CancelRender has no effect once project.Render runs (measured: a 38 s render completed after it was set).
        // The progress dialog VEGAS shows is the supported way out, so press its Cancel button.
        private delegate bool EnumProc(IntPtr window, IntPtr parameter);
        [DllImport("user32.dll")] private static extern bool EnumWindows(EnumProc callback, IntPtr parameter);
        [DllImport("user32.dll")] private static extern bool EnumChildWindows(IntPtr parent, EnumProc callback, IntPtr parameter);
        [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern int GetWindowText(IntPtr window, StringBuilder text, int max);
        [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern int GetClassName(IntPtr window, StringBuilder text, int max);
        [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(IntPtr window, out uint process);
        [DllImport("user32.dll")] private static extern bool IsWindowVisible(IntPtr window);
        [DllImport("user32.dll")] private static extern bool IsWindowEnabled(IntPtr window);
        [DllImport("user32.dll")] private static extern int GetDlgCtrlID(IntPtr window);
        [DllImport("user32.dll")] private static extern IntPtr SendMessage(IntPtr window, uint message, IntPtr wParam, IntPtr lParam);

        // REL-15: Cancel is pressed only in the VEGAS main window, and only while its title shows progress
        // ("<N>% - ..."). Other windows (Preferences, File Open, Render As, #32770) are listed once per job, never touched.
        private bool PressRenderCancel()
        {
            bool probe = probedJob != session.JobId; probedJob = session.JobId; pressedInfo = null;
            IntPtr main = MainWindowHandle();
            if (main == IntPtr.Zero) return false;
            StringBuilder mainTitle = new StringBuilder(256), mainClass = new StringBuilder(64);
            GetWindowText(main, mainTitle, 256); GetClassName(main, mainClass, 64);
            if (probe)
            {
                uint self = (uint)Process.GetCurrentProcess().Id; StringBuilder seen = new StringBuilder(); int count = 0;
                EnumWindows(delegate(IntPtr top, IntPtr unused)
                {
                    uint owner; GetWindowThreadProcessId(top, out owner);
                    if (owner != self || !IsWindowVisible(top) || count++ >= 12) return true;
                    StringBuilder t = new StringBuilder(80), c = new StringBuilder(40);
                    GetWindowText(top, t, 80); GetClassName(top, c, 40);
                    seen.Append(" [" + c + " '" + t + "']");
                    return true;
                }, IntPtr.Zero);
                log("Probe: main window class='" + mainClass + "' title='" + mainTitle + "'; visible windows:" + seen);
            }
            double percent; bool loading;
            if (!Protocol.IsMainWindowProgress(mainClass.ToString(), mainTitle.ToString(), out percent, out loading)) return false;
            bool pressed = false;
            EnumChildWindows(main, delegate(IntPtr child, IntPtr unused2)
            {
                StringBuilder cls = new StringBuilder(64), text = new StringBuilder(64);
                GetClassName(child, cls, 64); GetWindowText(child, text, 64);
                if (cls.ToString().IndexOf("button", StringComparison.OrdinalIgnoreCase) >= 0 && IsWindowVisible(child)
                    && text.ToString().Replace("&", "").Trim().Equals("Cancel", StringComparison.OrdinalIgnoreCase))
                {
                    pressedInfo = "control id " + GetDlgCtrlID(child) + " in '" + mainTitle + "'";
                    SendMessage(child, 0x00F5, IntPtr.Zero, IntPtr.Zero); pressed = true;
                }
                return !pressed;
            }, IntPtr.Zero);
            return pressed;
        }

        private string CancelPath(string id) { return Path.Combine(home, "cancel", id); }

        // Terminal replies older than a week, orphaned temporary files and stale cancel signals are removed;
        // running replies never are. At start every cancel signal goes; later only day-old ones (a queued
        // job may own a fresh one). A pass is time-boxed so a huge mailbox cannot hold the UI thread.
        private void PruneMailbox(bool startup)
        {
            Stopwatch budget = Stopwatch.StartNew();
            DateTime tempCutoff = DateTime.UtcNow.AddHours(-1), cancelCutoff = DateTime.UtcNow.AddDays(-1);
            foreach (string file in Directory.GetFiles(Path.Combine(home, "cancel")))
                if (startup || File.GetLastWriteTimeUtc(file) < cancelCutoff) Protocol.DeleteQuietly(file);
            foreach (string folder in new string[] { home, Path.Combine(home, "requests"), Path.Combine(home, "responses"), Path.Combine(home, "sessions") })
            {
                if (!Directory.Exists(folder)) continue;
                foreach (string file in Directory.GetFiles(folder, "*.tmp"))
                    if (file.EndsWith(".tmp", StringComparison.OrdinalIgnoreCase) && File.GetLastWriteTimeUtc(file) < tempCutoff) Protocol.DeleteQuietly(file);
            }
            DateTime cutoff = DateTime.UtcNow.AddDays(-7);
            foreach (FileInfo info in new DirectoryInfo(Path.Combine(home, "responses")).GetFiles())
            {
                if (budget.ElapsedMilliseconds > 3000) { log("Mailbox pruning paused after 3 s; it resumes later."); break; }
                string file = info.FullName;
                if (!Protocol.IsRequestFile(file) || info.LastWriteTimeUtc > cutoff) continue;
                // Housekeeping only: a file that cannot be read now is kept, and never blocks the start.
                try { if (HasTerminalResponse(Path.GetFileNameWithoutExtension(file))) Protocol.DeleteQuietly(file); }
                catch (IOException) { }
                catch (UnauthorizedAccessException) { }
            }
        }

        private void Heartbeat(bool force)
        {
            long now = clock.ElapsedMilliseconds;
            if (!force && heartbeatMs >= 0 && now - heartbeatMs < 2000) return;
            try { WriteHeartbeat(force); heartbeatMs = now; }
            // Liveness is advisory: a failed write must never stop the connector or abort a job.
            catch (IOException error) { heartbeatMs = now; log("Heartbeat write skipped: " + error.Message); }
            catch (UnauthorizedAccessException error) { heartbeatMs = now; log("Heartbeat write skipped: " + error.Message); }
        }

        private static string BuildSha()
        {
            if (buildSha == null)
            {
                try
                {
                    using (FileStream stream = new FileStream(Assembly.GetExecutingAssembly().Location, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
                    using (SHA256 sha = SHA256.Create())
                    {
                        StringBuilder text = new StringBuilder();
                        foreach (byte item in sha.ComputeHash(stream)) text.Append(item.ToString("x2"));
                        buildSha = text.ToString();
                    }
                }
                catch (Exception) { buildSha = ""; }
            }
            return buildSha.Length == 0 ? null : buildSha;
        }

        private void WriteHeartbeat(bool force)
        {
            bool external = !IsBusy && externalKind != null;
            bool rendering = IsBusy ? session.Action == "render" : externalKind == "render";
            bool busy = IsBusy || external;
            string action = IsBusy ? session.Action : external ? (externalKind == "render" ? "vegas_ui" : "vegas_operation") : null;
            double percent = IsBusy ? renderPercent : externalPercent;
            if (force && homeFromSidecar) sidecarHome = Protocol.SidecarHome(documents);
            Dictionary<string, object> beat = new Dictionary<string, object>
            {
                { "connector", "VEGAS" }, { "version", Protocol.Version }, { "updated_utc", DateTime.UtcNow.ToString("o") },
                { "busy", busy }, { "state", rendering ? "rendering" : busy ? "busy" : "ready" },
                { "job_id", IsBusy ? session.JobId : null }, { "action", action },
                { "job_started_utc", IsBusy ? jobStartedUtc.ToString("o") : null },
                { "render_percent", rendering && percent >= 0 ? (object)percent : null },
                { "project_token", session.ProjectToken }, { "interrupted_jobs", recoveredInterrupted.ToArray() },
                { "interrupted_detail", recoveredDetail.ToArray() },
                { "process_id", Process.GetCurrentProcess().Id }, { "home", home },
                { "home_source", homeFromSidecar ? "sidecar" : "environment" }, { "sidecar_home", homeFromSidecar ? sidecarHome : null },
                { "build_sha256", BuildSha() }, { "reply_pending", pending == null ? null : pending.Id },
                { "last_scan_utc", lastScanUtc == DateTime.MinValue ? null : lastScanUtc.ToString("o") },
                { "request_count", requestCount }, { "last_request_id", lastRequestId }, { "last_claim_error", lastClaimError },
                { "all_files", allFiles }, { "all_entries", allEntries }, { "requests_directory_exists", requestsDirectoryExists },
                { "request_probe_exists", requestProbeExists }
            };
            string path = Path.Combine(home, "heartbeat.json");
            if (force) Protocol.WriteAtomic(path, beat); else Protocol.WriteAdvisory(path, beat);
        }

        private string ResponsePath(string id) { return Path.Combine(home, "responses", id + ".json"); }

        // A reply always fits MaxJsonBytes: a result that does not is replaced by a small `failed` reply that says
        // so, keeps the identifying fields, and (for an editing action) states that the edit was applied.
        private void Reply(string id, string state, object result, string error)
        {
            try { Protocol.WriteAtomic(ResponsePath(id), Protocol.Reply(id, state, result, error)); }
            catch (Protocol.OversizeException)
            {
                Dictionary<string, object> small = new Dictionary<string, object> { { "oversize", true }, { "original_state", state } };
                Dictionary<string, object> full = result as Dictionary<string, object>;
                if (full != null)
                    foreach (string key in new string[] { "action", "project_token", "revision_before", "revision_after", "timeline_changed", "interrupted", "output_path", "output_exists", "output_bytes" })
                    {
                        object value;
                        if (full.TryGetValue(key, out value) && (value == null || value is string || value is bool || value is int || value is long || value is double)) small[key] = value;
                    }
                bool edit = session.Action != null && Actions.Writes(session.Action);
                string message = state == "completed"
                    ? (edit ? "The command WAS applied, but its receipt exceeded 1 MiB and was not stored. Inspect the timeline with get_project and compare revision_before with revision_after; do not repeat the command."
                            : "The command ran, but its result exceeded 1 MiB and was not stored. Ask again for less data (a smaller limit or offset).")
                    : "The reply exceeded 1 MiB and was cut. " + (error == null ? "" : error.Length > 400 ? error.Substring(0, 400) : error);
                Protocol.WriteAtomic(ResponsePath(id), Protocol.Reply(id, "failed", small, message));
            }
        }

        private bool HasTerminalResponse(string id)
        {
            if (!File.Exists(ResponsePath(id))) return false;
            // An unreadable reply is not terminal: the request is then failed as "prior response exists"
            // instead of stopping the whole connector from the mailbox handler. Only a short prefix is read.
            try
            {
                string state = Protocol.ResponseState(ResponsePath(id));
                return state == "completed" || state == "failed";
            }
            catch (ArgumentException) { return false; }
            catch (InvalidOperationException) { return false; }
        }

        private void RecoverInterrupted()
        {
            foreach (string file in Directory.GetFiles(Path.Combine(home, "processing")))
            {
                if (!Protocol.IsRequestFile(file)) continue;
                string id = Path.GetFileNameWithoutExtension(file);
                if (!HasTerminalResponse(id))
                {
                    // Carry what the running reply recorded so the agent can compare the timeline explicitly.
                    Dictionary<string, object> diagnostic = new Dictionary<string, object> { { "interrupted", true } };
                    try
                    {
                        object prior;
                        if (File.Exists(ResponsePath(id)) && Protocol.ReadObject(ResponsePath(id)).TryGetValue("result", out prior))
                        {
                            Dictionary<string, object> running = prior as Dictionary<string, object>;
                            if (running != null) foreach (KeyValuePair<string, object> item in running) diagnostic[item.Key] = item.Value;
                        }
                    }
                    catch (Exception error) { diagnostic["diagnostic_error"] = error.Message; }
                    diagnostic["interrupted"] = true;
                    string recordedAction = RecordOutput(file, id, diagnostic);
                    string advice;
                    if (recordedAction != null && !Actions.Writes(recordedAction))
                        advice = "Connector stopped while this read-only request was processing. No edit was made; the request was not replayed. Submit it again if you still need it.";
                    else if (recordedAction == "render" || recordedAction == "save_project")
                        advice = "Connector stopped while this request was processing. The project timeline was not edited by it, but the output file is uncertain: check output_exists and output_bytes before using it; the request was not replayed.";
                    else
                        advice = "Connector stopped while this request was processing. Effects are unknown. Compare get_project revision with revision_before and inspect output files before continuing; the request was not replayed.";
                    Reply(id, "failed", diagnostic, advice);
                    recoveredInterrupted.Add(id);
                    recoveredDetail.Add(new Dictionary<string, object> { { "id", id }, { "recovered_utc", DateTime.UtcNow.ToString("o") } });
                    if (recoveredInterrupted.Count > 50) { recoveredInterrupted.RemoveAt(0); recoveredDetail.RemoveAt(0); }
                }
                Protocol.DeleteQuietly(file);
                log("Recovered interrupted request " + id + " without replay.");
            }
        }

        // An interrupted render or save: report the output path and its state, and remove the render's orphan
        // temporary file (OutputRules.RenderPartialPath). The path is checked as text before any file access.
        private string RecordOutput(string requestFile, string id, Dictionary<string, object> diagnostic)
        {
            string action = null;
            try
            {
                Dictionary<string, object> request = Protocol.ReadObject(requestFile);
                action = Protocol.String(request, "action");
                if (action != "render" && action != "save_project") return action;
                string path = Protocol.String(Protocol.Object(Protocol.Required(request, "params"), "params"), "path");
                diagnostic["output_path"] = path;
                string full = Protocol.AbsolutePath(path);
                bool exists = File.Exists(full);
                diagnostic["output_exists"] = exists;
                diagnostic["output_bytes"] = exists ? (object)new FileInfo(full).Length : null;
                if (action == "render")
                {
                    string partial = OutputRules.RenderPartialPath(full, id);
                    if (OutputRules.IsRenderPartial(partial) && File.Exists(partial)) diagnostic["partial_removed"] = Protocol.DeleteQuietly(partial);
                }
            }
            catch (Exception error) { diagnostic["output_check"] = "skipped: " + error.Message; }
            return action;
        }

        internal void Tick()
        {
            if (!IsRunning) return;
            if (IsBusy && session.Action == "render") ServiceRender(false);
            if (pending != null)
            {
                if (TryDeliver(pending)) { log("Delivered the pending reply for " + pending.Id + "."); pending = null; }
                else { Heartbeat(false); return; }
            }
            if (IsBusy) { Heartbeat(false); return; }
            // REL-16: VEGAS busy outside CutBridge (UI render or project load): claim nothing, requests stay queued.
            bool externalChanged = PollExternalBusy();
            if (externalKind != null || externalChanged) { Heartbeat(externalChanged); if (externalKind != null) return; }
            string claimedId = null, claimedPath = null;
            try
            {
                string requestDirectory = Path.Combine(home, "requests");
                requestsDirectoryExists = Directory.Exists(requestDirectory);
                requestProbeExists = File.Exists(Path.Combine(requestDirectory, "probe.txt"));
                string[] allRequestFiles = Directory.GetFiles(requestDirectory);
                allFiles = allRequestFiles.Length;
                allEntries = Directory.GetFileSystemEntries(requestDirectory).Length;
                List<string> pendingFiles = new List<string>();
                foreach (string candidate in allRequestFiles) if (Protocol.IsRequestFile(candidate)) pendingFiles.Add(candidate);
                string[] files = pendingFiles.ToArray();
                lastScanUtc = DateTime.UtcNow; requestCount = files.Length;
                Heartbeat(false);
                Array.Sort(files, StringComparer.Ordinal);
                foreach (string file in files)
                {
                    string id = Path.GetFileNameWithoutExtension(file);
                    lastRequestId = id;
                    string claimed = Path.Combine(home, "processing", id + ".json");
                    try { File.Move(file, claimed); }
                    catch (FileNotFoundException error)
                    {
                        string detail = "Claim file not found: " + error.Message + " (source exists: " + File.Exists(file) + ")";
                        if (lastClaimError != detail) log(detail);
                        lastClaimError = detail;
                        continue;
                    }
                    // A fresh request can be held briefly by a scanner; the rename did not happen, so nothing ran. Retry next tick.
                    catch (IOException error) { DeferClaim(error); break; }
                    catch (UnauthorizedAccessException error) { DeferClaim(error); break; }
                    lastClaimError = null;
                    claimedId = id; claimedPath = claimed;
                    break;
                }
                // Only a failure to list the mailbox folders stops the connector.
                if (claimedId == null && clock.ElapsedMilliseconds - lastPruneMs > 86400000L)
                {
                    lastPruneMs = clock.ElapsedMilliseconds;
                    try { PruneMailbox(false); }
                    catch (IOException error) { log("Mailbox pruning skipped: " + error.Message); }
                    catch (UnauthorizedAccessException error) { log("Mailbox pruning skipped: " + error.Message); }
                }
            }
            catch (Exception error)
            {
                log("Mailbox error; stopped to avoid unsafe retries: " + error.Message);
                IsBusy = false; Stop();
                return;
            }
            if (claimedId == null) return;
            try { ProcessRequest(claimedPath, claimedId); }
            catch (Exception error)
            {
                // Unexpected: the request stays in processing (reported failed, effects unknown, on the next start).
                // Other requests keep flowing; an I/O problem with one mailbox file never stops the connector.
                IsBusy = false; session.JobId = null;
                log("Unexpected error while handling " + claimedId + ": " + error.Message);
            }
        }

        private void DeferClaim(Exception error)
        {
            string detail = "Claim deferred: " + error.Message;
            if (lastClaimError != detail) log(detail);
            lastClaimError = detail;
        }

        private string ReadRevision()
        {
            return RevisionReader != null ? RevisionReader() : new Actions(vegas, session).Revision();
        }

        private void ProcessRequest(string path, string id)
        {
            DateTime claimedUtc = DateTime.UtcNow;
            try
            {
                if (HasTerminalResponse(id)) { Protocol.DeleteQuietly(path); log("Skipped completed request " + id + "."); return; }
                if (File.Exists(ResponsePath(id)))
                {
                    Reply(id, "failed", null, "A prior running response exists. Effects are unknown; request not replayed.");
                    Protocol.DeleteQuietly(path); return;
                }
            }
            catch (IOException error) { log("Reply for " + id + " not written yet (" + error.Message + "); request left in processing."); return; }
            catch (UnauthorizedAccessException error) { log("Reply for " + id + " not written yet (" + error.Message + "); request left in processing."); return; }
            lock (progressLock) { progressPercent = -1; progressThread = 0; lastServiceMs = clock.ElapsedMilliseconds; }
            externalKind = null; externalPercent = -1;
            IsBusy = true; renderPercent = -1; jobStartedUtc = claimedUtc;
            session.JobId = id; session.Action = null; session.RevisionBefore = null;
            string action = null;
            try
            {
                Dictionary<string, object> request = Protocol.ReadObject(path);
                DateTime expires = Protocol.Expiry(request, id);
                action = Protocol.String(request, "action");
                session.Action = action;
                session.RequestCreatedUtc = Protocol.UtcTime(Protocol.String(request, "created_utc"));
                if (session.RequestCreatedUtc.AddMilliseconds(5) < startedUtc)
                    throw new ArgumentException("The connector restarted before this request was claimed; it was not executed. Inspect get_project and submit the command again.");
                Dictionary<string, object> parameters = Protocol.Object(Protocol.Required(request, "params"), "params");
                if (session.ClampClock(DateTime.UtcNow)) log("The system clock moved backwards; project-change time reset.");
                try
                {
                    if (Actions.Changes(action)) session.RevisionBefore = ReadRevision();
                }
                catch (Exception error)
                {
                    Finish(id, path, "failed", FailureDiagnostic(action), "Could not read the timeline revision; nothing was changed. " + error.Message);
                    log("Failed " + action + " before running: " + error.Message); return;
                }
                try
                {
                    Reply(id, "running", new Dictionary<string, object>
                    {
                        { "action", action }, { "project_token", session.ProjectToken }, { "revision_before", session.RevisionBefore }
                    }, null);
                }
                catch (Exception error)
                {
                    Finish(id, path, "failed", FailureDiagnostic(action), "Could not write the running reply; nothing was executed. " + error.Message);
                    log("Failed " + action + " before running: " + error.Message); return;
                }
                Heartbeat(true); log("Running " + action + " (" + id + ").");
                // The queue expiry bounded the wait; execution has its own budget, measured from the claim.
                DateTime deadline = Protocol.ExecutionDeadline(claimedUtc, expires);
                object result;
                try
                {
                    result = Executor != null ? Executor(action, parameters, deadline)
                        : new Actions(vegas, session).Execute(action, parameters, deadline);
                }
                catch (Exception error)
                {
                    Dictionary<string, object> diagnostic = FailureDiagnostic(action);
                    bool? changed = null; object flag;
                    if (diagnostic.TryGetValue("timeline_changed", out flag) && flag is bool) changed = (bool)flag;
                    // Guard refusals leave the timeline untouched; only uncertain failures need inspection advice.
                    Finish(id, path, "failed", diagnostic, OutputRules.FailureAdvice(error.Message, Actions.Changes(action), changed, diagnostic.ContainsKey("revision_after")));
                    log("Failed " + action + ": " + error.Message); return;
                }
                Finish(id, path, "completed", result, null);
                log("Completed " + action + ".");
            }
            catch (ArgumentException error)
            {
                Finish(id, path, "failed", null, error.Message);
                log("Rejected request: " + error.Message);
            }
            catch (Exception error)
            {
                // Reached only before the action started (reading the request, the clock, the reply): nothing ran.
                Finish(id, path, "failed", null, "The request could not be processed and nothing was executed: " + error.Message);
                log("Failed request " + id + ": " + error.Message);
            }
            finally { if (IsBusy) { IsBusy = false; session.JobId = null; Heartbeat(true); } }
        }

        // Publish idle before the terminal reply: an agent that reads the reply can submit at once.
        // Never throws: a reply that cannot be written is retried by Tick, and processing/<id>.json stays until it is.
        private void Finish(string id, string path, string state, object result, string error)
        {
            IsBusy = false; session.JobId = null; Heartbeat(true);
            if (state == "completed") CompletedJobs++; else FailedJobs++;
            History.Add(new JobRecord { Action = session.Action, Started = jobStartedUtc, Ended = DateTime.UtcNow, Ok = state == "completed" });
            if (History.Count > 80) History.RemoveAt(0);
            PendingReply reply = new PendingReply { Id = id, Path = path, State = state, Result = result, Error = error, Action = session.Action };
            if (!TryDeliver(reply))
            {
                pending = reply;
                log("The " + state + " reply for " + id + " could not be written; retrying. The request stays in processing until it is.");
                Heartbeat(true);
            }
        }

        private bool TryDeliver(PendingReply reply)
        {
            string keep = session.Action; session.Action = reply.Action;
            try { Reply(reply.Id, reply.State, reply.Result, reply.Error); }
            catch (IOException) { return false; }
            catch (UnauthorizedAccessException) { return false; }
            finally { session.Action = keep; }
            if (!Protocol.DeleteQuietly(reply.Path)) log("Left " + reply.Id + " in processing (file held); its terminal reply is written.");
            if (File.Exists(CancelPath(reply.Id))) Protocol.DeleteQuietly(CancelPath(reply.Id));
            return true;
        }

        private Dictionary<string, object> FailureDiagnostic(string action)
        {
            Dictionary<string, object> result = new Dictionary<string, object>
            {
                { "action", action }, { "project_token", session.ProjectToken }, { "revision_before", session.RevisionBefore }
            };
            if (session.RevisionBefore == null) return result;
            try
            {
                string after = ReadRevision();
                result["revision_after"] = after; result["timeline_changed"] = after != session.RevisionBefore;
            }
            catch (Exception error) { result["revision_error"] = error.Message; }
            return result;
        }
    }
}
