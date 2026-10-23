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
        // Set when VEGAS reports a project change after LastJobId (CB-03): the latest undo entry may then be someone else's.
        internal volatile bool UndoRevoked;
        // True while project.Render runs, so a cancel signal seen during progress can stop it. Read by the progress thread.
        internal volatile bool RenderRunning;
        // Project files read by merge_project, and the open project's own file at that time: save_project never
        // overwrites them, so a merge cannot replace either original.
        internal readonly List<string> MergedSources = new List<string>();
        // Set only from the CutBridge panel (never from the mailbox, which agents can write), and reset to these defaults
        // each time VEGAS starts: off means every render waits for the user's approval in the panel.
        internal bool AutoExport;
        internal string EncoderPreference = "gpu";   // "gpu" or "cpu": what the panel asks agents to prefer
        internal int Interpolation;                  // frame-rate multiplier the panel asks agents to apply to finished renders: 0 = Off, else 2, 3, 4 or 6

        internal void ProjectChanged()
        {
            ProjectToken = Guid.NewGuid().ToString("N"); ProjectChangedUtc = DateTime.UtcNow;
            LastJobId = LastAction = LastRevisionBefore = LastRevisionAfter = null;
            MergedSources.Clear();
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
        // A render that ended at the approval step without running: refused, cancelled, timed out or stopped. Not a failure.
        internal string Declined;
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
        // Native identity of the VEGAS main window, read on the UI thread (Start, Tick): the render progress thread uses only this copy.
        private volatile IntPtr mainWindow;
        private long jobEndedMs;
        private bool mutationJustEnded;   // a mutation ended and no Tick has run since (UI thread)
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
        internal int DeclinedJobs { get; private set; }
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
        internal Session State { get { return session; } }

        private sealed class PendingReply
        {
            internal string Id, Path, State, Error, Action;
            internal object Result;
        }

        // A render held until the user answers in the panel (Auto export off). The job stays claimed, so nothing else runs.
        private sealed class Awaiting
        {
            internal string Id, Path;
            internal Dictionary<string, object> Parameters, Summary;
            internal long SinceMs;   // monotonic: a wall-clock step must not end or stretch the wait
            internal int Decision;   // 0 none yet, 1 approved, 2 refused (set by the panel, acted on by Tick)
        }
        private Awaiting awaiting;
        internal const int ApprovalTimeoutMinutes = 30;
        // Test seam: the approval card's content without VEGAS.
#pragma warning disable 0649 // assigned only by MailboxTests
        internal Func<Dictionary<string, object>, Dictionary<string, object>> SummaryReader;
#pragma warning restore 0649

        // The panel's controls. Settings are set on the UI thread and published in the heartbeat at once.
        internal bool AutoExport
        {
            get { return session.AutoExport; }
            set { if (session.AutoExport == value) return; session.AutoExport = value; log(value ? "Auto export on: renders start without asking." : "Auto export off: each render waits for your approval."); if (IsRunning) Heartbeat(true); }
        }
        internal string EncoderPreference
        {
            get { return session.EncoderPreference; }
            set { if (value != "gpu" && value != "cpu" || session.EncoderPreference == value) return; session.EncoderPreference = value; log("Encoder preference: " + (value == "gpu" ? "graphics card (GPU)." : "processor (CPU).")); if (IsRunning) Heartbeat(true); }
        }
        internal int Interpolation
        {
            get { return session.Interpolation; }
            set
            {
                if (value != 0 && value != 2 && value != 3 && value != 4 && value != 6 || session.Interpolation == value) return;
                session.Interpolation = value;
                log(value == 0 ? "Frame interpolation off." : "Frame interpolation: renders are multiplied by " + value + "x the frame rate.");
                if (IsRunning) Heartbeat(true);
            }
        }
        // "Close media files when not the active application", read on the UI thread every 5 s (null: no VEGAS or unreadable).
        // On, it puts pooled media offline while another window is active, so agent edits fail with "VEGAS cannot read media".
        private bool? closeMedia;
        private long closeMediaReadMs = -1;
        internal bool? CloseMediaOnFocusLoss { get { return closeMedia; } }

        private void ReadCloseMedia(bool force)
        {
            if (vegas == null || (!force && closeMediaReadMs >= 0 && clock.ElapsedMilliseconds - closeMediaReadMs < 5000)) return;
            bool? was = closeMedia;
            closeMedia = Actions.CloseMediaOnFocusLoss(vegas); closeMediaReadMs = clock.ElapsedMilliseconds;
            if (was != closeMedia)
            {
                // VEGAS turns the preference back on at every start (measured 2026-10-21/22). With the toggle on, it is turned
                // off whenever it comes back on; KeepMediaOpen reads it again, and a value that stays on is not retried in a loop.
                if (closeMedia == true && keepMediaAlwaysOpen) { log("VEGAS turned \"Close media files when not the active application\" on; keeping media open as you chose."); KeepMediaOpen(); return; }
                if (closeMedia == true) log("VEGAS closes media files when it is not the active application: agent edits can fail with \"cannot read media\". Turn on Keep media open.");
                if (IsRunning) Heartbeat(true);
            }
        }

        // The panel's Keep media open toggle (the user's, never an agent's), kept in <mailbox>\settings.json so it survives a
        // VEGAS restart. On: the preference is turned off now and each time VEGAS turns it back on. Off: nothing is changed.
        private bool keepMediaAlwaysOpen;
        internal bool KeepMediaAlwaysOpen
        {
            get { return keepMediaAlwaysOpen; }
            set
            {
                if (keepMediaAlwaysOpen == value) return;
                keepMediaAlwaysOpen = value;
                try { Protocol.WriteAtomic(Path.Combine(home, "settings.json"), new Dictionary<string, object> { { "keep_media_open", value } }); }
                catch (Exception error) { log("Could not save the Keep media open setting: " + error.Message + ". It applies until VEGAS closes."); }
                log(value ? "Keep media open is on: CutBridge keeps VEGAS's media files open, now and at every start." : "Keep media open is off: VEGAS's own setting applies.");
                if (value) KeepMediaOpen();
                if (IsRunning) Heartbeat(true);
            }
        }

        private void LoadSettings()
        {
            try
            {
                string path = Path.Combine(home, "settings.json");
                keepMediaAlwaysOpen = false;
                if (!File.Exists(path)) return;
                object saved;
                keepMediaAlwaysOpen = Protocol.ReadObject(path).TryGetValue("keep_media_open", out saved) && saved is bool && (bool)saved;
            }
            catch (Exception error) { log("Settings not read (" + error.Message + "); Keep media open stays off."); }
        }

        // Turns the preference off and reads it back (UI thread), for the Keep media open toggle; never called for an agent.
        internal void KeepMediaOpen()
        {
            if (vegas == null) return;
            try { Actions.SetCloseMediaOnFocusLoss(vegas, false); }
            catch (Exception error)
            {
                log("Cannot change the preference: " + error.Message + ". Untick \"Close media files when not the active application\" in Options > Preferences > General.");
                ReadCloseMedia(true); return;
            }
            ReadCloseMedia(true);
            log(closeMedia == false ? "Preference changed: VEGAS keeps media files open when another window is active."
                : closeMedia == true ? "VEGAS still reports \"Close media files when not the active application\" on. Untick it in Options > Preferences > General."
                : "The preference was sent, but VEGAS did not report it back. Check Options > Preferences > General.");
        }

        // The waiting render's card, or null. Read by the window.
        internal Dictionary<string, object> AwaitingRender { get { return awaiting == null ? null : awaiting.Summary; } }
        internal void Decide(bool approve)
        {
            if (awaiting == null || awaiting.Decision != 0) return;
            awaiting.Decision = approve ? 1 : 2;
            log(approve ? "Render approved in the panel." : "Render refused in the panel.");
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
                uiThreadId = System.Threading.Thread.CurrentThread.ManagedThreadId; mainWindow = MainWindowHandle();
                recoveredInterrupted.Clear(); recoveredDetail.Clear();
                LoadSettings();
                closeMedia = null; // read afresh, so a preference VEGAS turned back on at start is seen as a change
                ReadCloseMedia(true);
                RecoverInterrupted(); PruneMailbox(true); lastPruneMs = clock.ElapsedMilliseconds; Heartbeat(true);
                if (vegas != null)
                {
                    vegas.ProjectOpened += OnProjectChanged; vegas.ProjectClosed += OnProjectChanged;
                    vegas.RenderProgress += OnRenderProgress;
                    WatchHostChanges(true);
                }
                log("Connected to " + home + (homeFromSidecar ? " (CutBridge.home)" : " (CUTBRIDGE_HOME)") + ". Commands can edit the open VEGAS project.");
            }
            catch { Stop(); throw; }
        }

        internal void Stop()
        {
            if (awaiting != null) EndAwaiting("CutBridge was stopped in the panel before this render was approved. Nothing was rendered.", "stopped");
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
                WatchHostChanges(false);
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

        // CB-03: VEGAS 23 exposes no undo history (only Project.Undo/Redo/IsModified), so these change notifications are the
        // host's only evidence that something besides the recorded CutBridge job reached the undo stack.
        private void WatchHostChanges(bool on)
        {
            EventHandler handler = OnHostChange;
            if (on)
            {
                vegas.TrackCountChanged += handler; vegas.TrackStateChanged += handler; vegas.TrackEventCountChanged += handler;
                vegas.TrackEventStateChanged += handler; vegas.TrackEventTimeChanged += handler; vegas.TrackEventDataChanged += handler;
                vegas.ProjectPropsChanged += handler; vegas.MarkersChanged += handler; vegas.MediaPoolChanged += handler;
            }
            else
            {
                vegas.TrackCountChanged -= handler; vegas.TrackStateChanged -= handler; vegas.TrackEventCountChanged -= handler;
                vegas.TrackEventStateChanged -= handler; vegas.TrackEventTimeChanged -= handler; vegas.TrackEventDataChanged -= handler;
                vegas.ProjectPropsChanged -= handler; vegas.MarkersChanged -= handler; vegas.MediaPoolChanged -= handler;
            }
        }

        // A notification raised while a CutBridge mutation runs is its own, and so is one delivered after it ends but before
        // the next Tick: VEGAS posts some of them (measured live: 8 ms after a failed add_effect). Any later one (a manual
        // edit or selection, a media or marker change, a read job that touched the media pool, or the job's own notification
        // delivered later, such as 1.9 s after add_clips) revokes undo_last for the recorded job: refusing is safe,
        // consuming someone else's undo entry is not. ponytail: an input queued while VEGAS was frozen by the job and
        // handled in that short window is taken as the job's own; a VEGAS undo history would remove that gap.
        internal void OnHostChange(object sender, EventArgs args)
        {
            try
            {
                if ((IsBusy && session.Action != null && Actions.Changes(session.Action)) || mutationJustEnded) return;
                string job = session.LastJobId;
                if (job == null || session.UndoRevoked) return;
                session.UndoRevoked = true;
                log("VEGAS reported a project change " + (clock.ElapsedMilliseconds - jobEndedMs) + " ms after the last job ended; undo_last of " + job + " is now refused.");
            }
            catch (Exception error) { Contain("project change handler", error); }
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
                    bool cancel = session.RenderRunning && File.Exists(CancelPath(job));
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
        // CB-04: no VEGAS object is touched here. The fallback runs on VEGAS's progress thread, so it uses only managed
        // state, files, the main window handle cached by the UI thread, and bounded native messages.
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
                string job = session.JobId;
                if (session.RenderRunning && job != null && File.Exists(CancelPath(job))
                    && (lastCancelMs < 0 || clock.ElapsedMilliseconds - lastCancelMs > 2000))
                {
                    lastCancelMs = clock.ElapsedMilliseconds;
                    log(PressRenderCancel(job, fromHandler) ? "Pressed Cancel in the VEGAS main window (" + job + "): " + pressedInfo + "."
                        : pressedInfo != null ? "Cancel requested (" + job + "), nothing confirmed: " + pressedInfo + "."
                        : "Cancel requested, but the VEGAS main window shows no render progress with a Cancel button (" + job + "); nothing pressed.");
                }
                if (fromHandler && IsRunning) Heartbeat(false);
            }
            catch (Exception error) { Contain("render service", error); }
            finally { System.Threading.Monitor.Exit(serviceLock); }
        }

        // Main window handle, or Zero when there is no host (tests) or it cannot be read. A VEGAS object: UI thread only
        // (Start and Tick refresh mainWindow, the copy the render progress thread may use).
        private IntPtr MainWindowHandle()
        {
            try { return vegas == null || vegas.MainWindow == null ? IntPtr.Zero : vegas.MainWindow.Handle; }
            catch (Exception) { return IntPtr.Zero; }
        }

        // The seam supplies a title that is taken as the main window's; the real read checks the window class too.
        private string ReadMainTitle()
        {
            if (MainWindowTitle != null) return MainWindowTitle();
            IntPtr main = mainWindow;
            if (main == IntPtr.Zero) return null;
            StringBuilder cls = new StringBuilder(64);
            GetClassName(main, cls, 64);
            string title = WindowText(main, 256);
            return title != null && cls.ToString().StartsWith("Vegas.Class", StringComparison.OrdinalIgnoreCase) ? title : null;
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
        [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern int GetClassName(IntPtr window, StringBuilder text, int max);
        [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(IntPtr window, out uint process);
        [DllImport("user32.dll")] private static extern bool IsWindowVisible(IntPtr window);
        [DllImport("user32.dll")] private static extern int GetDlgCtrlID(IntPtr window);
        [DllImport("user32.dll", CharSet = CharSet.Unicode, SetLastError = true)] // SendMessageTimeoutW: WM_GETTEXT writes UTF-16
        private static extern IntPtr SendMessageTimeout(IntPtr window, uint message, IntPtr wParam, IntPtr lParam, uint flags, uint timeoutMs, out IntPtr result);
        private const uint WmGetText = 0x000D, BmClick = 0x00F5, SmtoBlockAbortIfHung = 0x0001 | 0x0002;
        private const uint TextTimeoutMs = 250, ClickTimeoutMs = 2000, SearchBudgetMs = 1500;
        private const int ErrorTimeout = 1460;

        // WM_GETTEXT, as GetWindowText sends it, but bounded (CB-04): from the render progress thread the window's owner may
        // not be pumping messages. On the owner's own thread the window procedure is called directly, as before. Null when
        // the window did not answer in time.
        internal static string WindowText(IntPtr window, int max)
        {
            IntPtr buffer = Marshal.AllocHGlobal(max * 2), copied;
            if (SendMessageTimeout(window, WmGetText, (IntPtr)max, buffer, SmtoBlockAbortIfHung, TextTimeoutMs, out copied) == IntPtr.Zero)
            {
                // ponytail: a timed-out message is still delivered later and writes into the buffer, so it is leaked
                // (max * 2 bytes per timeout, only while VEGAS is unresponsive) instead of being freed under the window's owner.
                if (Marshal.GetLastWin32Error() != ErrorTimeout) Marshal.FreeHGlobal(buffer);
                return null;
            }
            try { return Marshal.PtrToStringUni(buffer, Math.Max(0, Math.Min((int)copied, max - 1))); }
            finally { Marshal.FreeHGlobal(buffer); }
        }

        // REL-15: Cancel is pressed only in the VEGAS main window, and only while its title shows progress
        // ("<N>% - ..."). Other windows (Preferences, File Open, Render As, #32770) are listed once per job (from Tick), never
        // touched. Every message to another thread is bounded, and the search stops at the first Cancel button.
        private bool PressRenderCancel(string job, bool fromHandler)
        {
            pressedInfo = null;
            IntPtr main = mainWindow;
            if (main == IntPtr.Zero) return false;
            StringBuilder mainClass = new StringBuilder(64);
            GetClassName(main, mainClass, 64);
            string mainTitle = WindowText(main, 256);
            if (mainTitle == null) { pressedInfo = "the VEGAS main window did not answer within " + TextTimeoutMs + " ms; retried in 2 s"; return false; }
            if (!fromHandler && probedJob != job)
            {
                probedJob = job;
                uint self = (uint)Process.GetCurrentProcess().Id; StringBuilder seen = new StringBuilder(); int count = 0;
                EnumWindows(delegate(IntPtr top, IntPtr unused)
                {
                    uint owner; GetWindowThreadProcessId(top, out owner);
                    if (owner != self || !IsWindowVisible(top) || count++ >= 12) return true;
                    StringBuilder c = new StringBuilder(40);
                    GetClassName(top, c, 40);
                    seen.Append(" [" + c + " '" + (WindowText(top, 80) ?? "(no answer)") + "']");
                    return true;
                }, IntPtr.Zero);
                log("Probe: main window class='" + mainClass + "' title='" + mainTitle + "'; visible windows:" + seen);
            }
            double percent; bool loading;
            if (!Protocol.IsMainWindowProgress(mainClass.ToString(), mainTitle, out percent, out loading)) return false;
            bool pressed = false;
            Stopwatch search = Stopwatch.StartNew();
            EnumChildWindows(main, delegate(IntPtr child, IntPtr unused2)
            {
                if (search.ElapsedMilliseconds > SearchBudgetMs) { pressedInfo = "the Cancel button search exceeded " + SearchBudgetMs + " ms; retried in 2 s"; return false; }
                StringBuilder cls = new StringBuilder(64);
                GetClassName(child, cls, 64);
                if (cls.ToString().IndexOf("button", StringComparison.OrdinalIgnoreCase) < 0 || !IsWindowVisible(child)) return true;
                string text = WindowText(child, 64);
                if (text == null || !text.Replace("&", "").Trim().Equals("Cancel", StringComparison.OrdinalIgnoreCase)) return true;
                pressedInfo = "control id " + GetDlgCtrlID(child) + " in '" + mainTitle + "'";
                IntPtr ignored;
                pressed = SendMessageTimeout(child, BmClick, IntPtr.Zero, IntPtr.Zero, SmtoBlockAbortIfHung, ClickTimeoutMs, out ignored) != IntPtr.Zero;
                if (!pressed) pressedInfo += " did not acknowledge the click within " + ClickTimeoutMs + " ms (VEGAS may still process it)";
                return false;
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
            bool rendering = IsBusy ? session.Action == "render" && awaiting == null : externalKind == "render";
            bool busy = IsBusy || external;
            string action = IsBusy ? session.Action : external ? (externalKind == "render" ? "vegas_ui" : "vegas_operation") : null;
            double percent = IsBusy ? renderPercent : externalPercent;
            if (force && homeFromSidecar) sidecarHome = Protocol.SidecarHome(documents);
            Dictionary<string, object> beat = new Dictionary<string, object>
            {
                { "connector", "VEGAS" }, { "version", Protocol.Version }, { "updated_utc", DateTime.UtcNow.ToString("o") },
                { "busy", busy }, { "state", awaiting != null ? "awaiting_approval" : rendering ? "rendering" : busy ? "busy" : "ready" },
                { "export_mode", session.AutoExport ? "auto" : "approval" }, { "encoder_preference", session.EncoderPreference },
                { "interpolation", session.Interpolation == 0 ? (object)"off" : session.Interpolation },
                { "close_media_on_focus_loss", closeMedia }, { "keep_media_open", keepMediaAlwaysOpen }, { "actions", Actions.Supported },
                { "approval", awaiting == null ? null : awaiting.Summary },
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
                    object held;
                    if (recordedAction == "render" && diagnostic.TryGetValue("awaiting_approval", out held) && held is bool && (bool)held)
                        advice = "Connector stopped while this render waited for the user's approval. It never started and nothing was rendered; the request was not replayed. Submit it again if you still need it.";
                    else if (recordedAction != null && !Actions.Writes(recordedAction))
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
            mutationJustEnded = false;
            mainWindow = MainWindowHandle();
            ReadCloseMedia(false);
            if (IsBusy && session.Action == "render" && awaiting == null) ServiceRender(false);
            if (pending != null)
            {
                if (TryDeliver(pending)) { log("Delivered the pending reply for " + pending.Id + "."); pending = null; }
                else { Heartbeat(false); return; }
            }
            if (awaiting != null) { ServiceApproval(); return; }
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
                IsBusy = false; session.JobId = null; awaiting = null;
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
                if (action == "render" && !session.AutoExport) { Hold(id, path, parameters); return; }
                Heartbeat(true); log("Running " + action + " (" + id + ").");
                // The queue expiry bounded the wait; execution has its own budget, measured from the claim.
                Run(id, path, action, parameters, Protocol.ExecutionDeadline(claimedUtc, expires));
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
            finally { if (IsBusy && awaiting == null) { IsBusy = false; session.JobId = null; Heartbeat(true); } }
        }

        private void Run(string id, string path, string action, Dictionary<string, object> parameters, DateTime deadline)
        {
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

        // Auto export off: the render is validated and described, then held until the user answers in the panel. The
        // card is computed first, so a request that would be refused anyway fails now instead of asking for nothing.
        private void Hold(string id, string path, Dictionary<string, object> parameters)
        {
            Dictionary<string, object> summary;
            try { summary = SummaryReader != null ? SummaryReader(parameters) : new Actions(vegas, session).RenderSummary(parameters); }
            catch (Exception error)
            {
                Finish(id, path, "failed", FailureDiagnostic("render"), "The render was not started: " + error.Message);
                log("Failed render before approval: " + error.Message); return;
            }
            // The approved region is the one shown: a timeline made longer while the card waits does not render more.
            object start, duration;
            if (summary.TryGetValue("requested_start", out start) && start != null) parameters["start"] = start;
            if (summary.TryGetValue("requested_duration", out duration) && duration != null) parameters["duration"] = duration;
            awaiting = new Awaiting { Id = id, Path = path, Parameters = parameters, Summary = summary, SinceMs = clock.ElapsedMilliseconds };
            try
            {
                Reply(id, "running", new Dictionary<string, object>
                {
                    { "action", "render" }, { "project_token", session.ProjectToken }, { "revision_before", null }, { "awaiting_approval", true },
                    { "render", summary }, { "detail", "Auto export is off in the CutBridge panel: this render waits until the user approves or refuses it there (at most "
                        + ApprovalTimeoutMinutes + " minutes). Keep polling cutbridge_job_status slowly and tell the user it is waiting; nothing has been rendered yet." }
                }, null);
            }
            catch (Exception error) { EndAwaiting("Could not write the waiting reply; nothing was rendered. " + error.Message, "not_asked"); return; }
            Heartbeat(true); log("Render waiting for your approval: " + Convert.ToString(summary["file_name"]) + " (" + id + ").");
        }

        // Tick, while a render is held: an agent cancel, the user's answer, or the time limit ends the wait.
        private void ServiceApproval()
        {
            Heartbeat(false);
            if (File.Exists(CancelPath(awaiting.Id))) EndAwaiting("Cancelled by the agent (vegas_cancel_render) before the user approved it. Nothing was rendered.", "cancelled");
            else if (awaiting.Decision == 2) EndAwaiting("The user refused this render in the CutBridge panel. Nothing was rendered; ask the user what to change before submitting it again.", "refused");
            else if (awaiting.Decision == 1) RunApproved();
            else if (clock.ElapsedMilliseconds - awaiting.SinceMs > ApprovalTimeoutMinutes * 60000L)
                EndAwaiting("Nobody approved this render within " + ApprovalTimeoutMinutes + " minutes. Nothing was rendered; ask the user, then submit it again.", "timed_out");
        }

        private void EndAwaiting(string error, string outcome)
        {
            Awaiting held = awaiting; awaiting = null;
            // For the agent the job still ends "failed" (a terminal state it already handles); the panel counts it as declined.
            bool declined = outcome != "not_asked";
            Finish(held.Id, held.Path, "failed", new Dictionary<string, object>
            {
                { "action", "render" }, { "project_token", session.ProjectToken }, { "approval", outcome }, { "render", held.Summary }
            }, error, declined ? outcome : null);
            log((declined ? "Declined render: " : "Failed render: ") + error);
        }

        // The approval starts the execution budget: the time spent waiting for the user does not count against it. The
        // project checks still apply: a render whose project was closed or replaced while it waited is refused.
        private void RunApproved()
        {
            Awaiting held = awaiting; awaiting = null;
            DateTime now = DateTime.UtcNow;
            lock (progressLock) { progressPercent = -1; progressThread = 0; lastServiceMs = clock.ElapsedMilliseconds; }
            renderPercent = -1; jobStartedUtc = now;
            try
            {
                try
                {
                    Reply(held.Id, "running", new Dictionary<string, object>
                    {
                        { "action", "render" }, { "project_token", session.ProjectToken }, { "revision_before", null }, { "awaiting_approval", false },
                        { "approved_utc", now.ToString("o") }, { "render", held.Summary }
                    }, null);
                }
                catch (Exception error)
                {
                    Finish(held.Id, held.Path, "failed", FailureDiagnostic("render"), "Could not write the running reply; nothing was rendered. " + error.Message);
                    log("Failed render before running: " + error.Message); return;
                }
                Heartbeat(true); log("Running render (" + held.Id + ").");
                Run(held.Id, held.Path, "render", held.Parameters, Protocol.ExecutionDeadline(now, now));
            }
            finally { if (IsBusy && awaiting == null) { IsBusy = false; session.JobId = null; Heartbeat(true); } }
        }

        // Publish idle before the terminal reply: an agent that reads the reply can submit at once.
        // Never throws: a reply that cannot be written is retried by Tick, and processing/<id>.json stays until it is.
        private void Finish(string id, string path, string state, object result, string error, string declined = null)
        {
            mutationJustEnded = session.Action != null && Actions.Changes(session.Action);
            IsBusy = false; session.JobId = null; jobEndedMs = clock.ElapsedMilliseconds; Heartbeat(true);
            if (state == "completed") CompletedJobs++; else if (declined != null) DeclinedJobs++; else FailedJobs++;
            History.Add(new JobRecord { Action = session.Action, Started = jobStartedUtc, Ended = DateTime.UtcNow, Ok = state == "completed", Declined = declined });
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
