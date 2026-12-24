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
        // Grid signatures of the previous snapshot batch, to detect non-flat stale preview frames (reset on ProjectChanged).
        internal string LastSnapshotRevision;
        // The timeline's revision as a job (or the review panel) last read it. HandChanged: VEGAS reported a change since, outside a CutBridge job.
        internal string LastReadRevision { get { return lastReadRevision; } set { lastReadRevision = value; HandChanged = false; } }
        private string lastReadRevision;
        internal bool HandChanged;
        internal long HandChangedMs;
        internal readonly Dictionary<string, double> LastSnapshotFrames = new Dictionary<string, double>(StringComparer.Ordinal);
        // Take media paths by event id, with the take signature they were read under (Actions.Revision). Stale after a
        // VEGAS media pool change, a project change, or while host changes were not watched.
        internal Dictionary<long, string[]> TakePaths = new Dictionary<long, string[]>();
        internal volatile bool TakePathsStale = true;
        // Protected ranges of the open project (Protection.cs). Stale: another project may be open, so the binding is read again before use.
        internal ProtectionBinding Protection = new ProtectionBinding();
        internal volatile bool ProtectionStale = true;
        internal bool Restarted;                     // the connector was started again; the project may be the same one
        internal string Home;

        // The saved protection of the project at this path. An unsaved project has none, except after a restart of the connector: nothing
        // tells whether it is still the project that was protected, so its protection is kept and must be verified.
        internal void LoadProtection(string path)
        {
            ProtectionBinding held = Protection;
            if (!String.IsNullOrEmpty(path)) held = ProtectionStore.Load(Home, path);
            else if (Restarted && held.Rules.Count > 0 && held.ProjectPath == null) { held.State = ProtectionBinding.Unverified; held.Detail = "the connector was started again on an unsaved project"; }
            else held = new ProtectionBinding();
            Protection = held; ProtectionStale = false; Restarted = false;
        }

        internal Dictionary<string, object> ProtectionBeat()
        {
            if (!ProtectionStale) return Protection.Beat();
            return new Dictionary<string, object> { { "state", "unverified" }, { "generation", null }, { "rules", null }, { "detail", "the open project changed; its protection has not been read yet" }, { "project", null } };
        }

        // The open project was saved under another name: by an agent, or by the person in VEGAS, which tells nobody. Its protection goes
        // with it. A record that cannot be written is tried again at the next call.
        internal void FollowSavedProject(string path)
        {
            if (ProtectionStale || Protection.Rules.Count == 0 || String.IsNullOrEmpty(path)) return;
            if (Protection.ProjectPath != null && OutputRules.SamePath(Protection.ProjectPath, path)) return;
            try { ProtectionStore.Save(Home, Protection, path); Protection.ProjectPath = path; } catch (Exception) { }
        }

        internal void ProjectChanged()
        {
            ProjectToken = Guid.NewGuid().ToString("N"); ProjectChangedUtc = DateTime.UtcNow;
            ProtectionStale = true; Restarted = false; LastReadRevision = null;
            TakePathsStale = true;
            LastJobId = LastAction = LastRevisionBefore = LastRevisionAfter = null;
            LastSnapshotRevision = null; LastSnapshotFrames.Clear();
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
        internal string Id, Action, Error;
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
        private string lastRequestId;
        private string lastClaimError;
        private string sidecarHome, loggedMismatch;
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
        // Leaf lock for shared connector state read across UI and RenderProgress threads (never held across VEGAS calls, log, or I/O).
        private readonly object stateLock = new object();
        // Serializes heartbeat.json writes and Stop cleanup (never held across VEGAS calls, log, or SendMessageTimeout).
        private readonly object heartbeatLock = new object();
        private volatile bool isRunning;
        private volatile bool isBusy;
        // VEGAS busy outside CutBridge (a render or load started from the VEGAS UI), seen in the main window title.
        private string externalKind;      // null, "render" or "operation"
        private double externalPercent = -1;
        private string externalTitle;
        private string[] modalDialogs = new string[0];
        private PendingReply pending;
        private static string buildSha;
        private readonly List<string> recoveredInterrupted = new List<string>();
        private readonly List<object> recoveredDetail = new List<object>();
        internal bool IsRunning { get { return isRunning; } }
        internal bool IsBusy { get { return isBusy; } private set { lock (stateLock) isBusy = value; } }
        // Read by the window to show what the connector is doing; all are written on the UI thread.
        internal string CurrentAction { get { lock (stateLock) return isBusy ? session.Action : null; } }
        internal DateTime JobStartedUtc { get { lock (stateLock) return jobStartedUtc; } }
        internal double RenderPercent { get { lock (stateLock) return isBusy && session.Action == "render" ? renderPercent : -1; } }
        // VEGAS's own state, for the window: the first open dialog (or ""), and whether VEGAS renders or loads by itself.
        internal string OpenDialog { get { lock (stateLock) return modalDialogs.Length > 0 ? modalDialogs[0] : ""; } }
        internal bool ExternalBusy { get { lock (stateLock) return externalKind != null; } }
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
                string currentSidecar;
                lock (stateLock) currentSidecar = sidecarHome;
                if (!homeFromSidecar || currentSidecar == null || currentSidecar.Length == 0) return null;
                try { if (String.Equals(Path.GetFullPath(currentSidecar), Path.GetFullPath(home), StringComparison.OrdinalIgnoreCase)) return null; }
                catch (ArgumentException) { }
                return "CutBridge.home now names " + currentSidecar + " but this connector uses " + home + ". Restart the extension.";
            }
        }
        // Test seams (simulated mailbox tests): run an action without a VEGAS project, and read its revision.
#pragma warning disable 0649 // assigned only by MailboxTests
        internal Func<string, Dictionary<string, object>, DateTime, object> Executor;
        internal Func<string> RevisionReader;
        internal Func<string> MainWindowTitle;
        internal Func<string[]> ModalDialogReader;
#pragma warning restore 0649
        internal Session State { get { return session; } }

        private sealed class PendingReply
        {
            internal string Id, Path, State, Error, Action;
            internal object Result;
            internal byte[] Bytes;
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
            get { lock (stateLock) return session.AutoExport; }
            set { lock (stateLock) { if (session.AutoExport == value) return; session.AutoExport = value; } log(value ? "Auto export on: renders start without asking." : "Auto export off: each render waits for your approval."); if (IsRunning) Heartbeat(true); }
        }
        internal string EncoderPreference
        {
            get { lock (stateLock) return session.EncoderPreference; }
            set { lock (stateLock) { if (value != "gpu" && value != "cpu" || session.EncoderPreference == value) return; session.EncoderPreference = value; } log("Encoder preference: " + (value == "gpu" ? "graphics card (GPU)." : "processor (CPU).")); if (IsRunning) Heartbeat(true); }
        }
        internal int Interpolation
        {
            get { lock (stateLock) return session.Interpolation; }
            set
            {
                lock (stateLock)
                {
                    if (value != 0 && value != 2 && value != 3 && value != 4 && value != 6 || session.Interpolation == value) return;
                    session.Interpolation = value;
                }
                log(value == 0 ? "Frame interpolation off." : "Frame interpolation: renders are multiplied by " + value + "x the frame rate.");
                if (IsRunning) Heartbeat(true);
            }
        }
        // "Close media files when not the active application", read on the UI thread every 5 s (null: no VEGAS or unreadable).
        // On, it puts pooled media offline while another window is active, so agent edits fail with "VEGAS cannot read media".
        private bool? closeMedia;
        private long closeMediaReadMs = -1;
        internal bool? CloseMediaOnFocusLoss { get { lock (stateLock) return closeMedia; } }

        private void ReadCloseMedia(bool force)
        {
            if (vegas == null || (!force && closeMediaReadMs >= 0 && clock.ElapsedMilliseconds - closeMediaReadMs < 5000)) return;
            bool? was = closeMedia;
            bool? nowValue = Actions.CloseMediaOnFocusLoss(vegas);
            lock (stateLock) { closeMedia = nowValue; }
            closeMediaReadMs = clock.ElapsedMilliseconds;
            if (was != nowValue)
            {
                // VEGAS turns the preference back on at every start (measured 2026-10-21/22). With the toggle on, it is turned
                // off whenever it comes back on; KeepMediaOpen reads it again, and a value that stays on is not retried in a loop.
                if (nowValue == true && keepMediaAlwaysOpen) { log("VEGAS turned \"Close media files when not the active application\" on; keeping media open as you chose."); KeepMediaOpen(); return; }
                if (nowValue == true) log("VEGAS closes media files when it is not the active application: agent edits can fail with \"cannot read media\". Turn on Keep media open.");
                if (IsRunning) Heartbeat(true);
            }
        }

        // The panel's Keep media open toggle (the user's, never an agent's), kept in <mailbox>\settings.json so it survives a
        // VEGAS restart. On: the preference is turned off now and each time VEGAS turns it back on. Off: nothing is changed.
        private bool keepMediaAlwaysOpen;
        internal bool KeepMediaAlwaysOpen
        {
            get { lock (stateLock) return keepMediaAlwaysOpen; }
            set
            {
                lock (stateLock)
                {
                    if (keepMediaAlwaysOpen == value) return;
                    keepMediaAlwaysOpen = value;
                }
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
                lock (stateLock) keepMediaAlwaysOpen = false;
                if (!File.Exists(path)) return;
                object saved;
                bool keep = Protocol.ReadObject(path).TryGetValue("keep_media_open", out saved) && saved is bool && (bool)saved;
                lock (stateLock) keepMediaAlwaysOpen = keep;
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
        internal Dictionary<string, object> AwaitingRender { get { lock (stateLock) return awaiting == null ? null : awaiting.Summary; } }
        internal void Decide(bool approve)
        {
            lock (stateLock)
            {
                if (awaiting == null || awaiting.Decision != 0) return;
                awaiting.Decision = approve ? 1 : 2;
            }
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
            // A sidecar that names a missing folder, or a leftover work\bridge without its repo, means a moved CutBridge.
            if (homeFromSidecar)
            {
                string sidecarProblem = Protocol.SidecarHomeProblem(home, Directory.Exists);
                if (sidecarProblem != null) throw new DirectoryNotFoundException(sidecarProblem);
            }
            foreach (string dir in new string[] { "requests", "processing", "responses", "cancel" })
                Directory.CreateDirectory(Path.Combine(home, dir));
            connectorLock = new FileStream(Path.Combine(home, "connector.lock"), FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None);
            try
            {
                // A restart renews the project identity (the open project may have changed while stopped) and
                // marks the instant before which queued requests are refused instead of executed.
                lock (stateLock)
                {
                    isRunning = true;
                    session.ProjectChanged(); startedUtc = session.ProjectChangedUtc; pending = null;
                    session.Home = home; session.Restarted = true;
                    recoveredInterrupted.Clear(); recoveredDetail.Clear();
                    externalKind = null; externalPercent = -1; externalTitle = null;
                    modalDialogs = new string[0];
                    closeMedia = null; // read afresh, so a preference VEGAS turned back on at start is seen as a change
                }
                loggedMismatch = null;
                uiThreadId = System.Threading.Thread.CurrentThread.ManagedThreadId; mainWindow = MainWindowHandle();
                AppDomain.CurrentDomain.ProcessExit += OnProcessExit;
                LoadSettings();
                ReadCloseMedia(true);
                RefreshSidecar();
                PollModalDialogs();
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

        // Best-effort cleanup for clean CLR exits that bypass BridgeWindow.FormClosed (touches no VEGAS API, never sleeps).
        private void OnProcessExit(object sender, EventArgs args) { CleanupOnProcessExit(); }

        internal void CleanupOnProcessExit()
        {
            try
            {
                string path = Path.Combine(home, "heartbeat.json");
                if (File.Exists(path)) File.Delete(path);
            }
            catch (Exception) { }
        }

        internal void Stop()
        {
            if (AwaitingRender != null) EndAwaiting("CutBridge was stopped in the panel before this render was approved. Nothing was rendered.", "stopped");
            if (IsBusy) return;
            if (connectorLock == null) return;
            AppDomain.CurrentDomain.ProcessExit -= OnProcessExit;
            PendingReply toDeliver;
            lock (stateLock) { toDeliver = pending; pending = null; }
            if (toDeliver != null)
            {
                if (TryDeliver(toDeliver)) log("Delivered the pending reply for " + toDeliver.Id + " before stopping.");
                else log("Reply for " + toDeliver.Id + " could not be written; "
                    + (File.Exists(SpoolPath(toDeliver.Id)) ? "it is saved in processing and will be delivered on the next start." : "it stays in processing and is reported failed (effects unknown) on the next start."));
            }
            if (vegas != null)
            {
                vegas.ProjectOpened -= OnProjectChanged; vegas.ProjectClosed -= OnProjectChanged;
                vegas.RenderProgress -= OnRenderProgress;
                WatchHostChanges(false);
            }
            bool removedHeartbeat;
            lock (heartbeatLock)
            {
                lock (stateLock) isRunning = false;
                removedHeartbeat = Protocol.DeleteQuietly(Path.Combine(home, "heartbeat.json"));
            }
            if (!removedHeartbeat) log("Heartbeat cleanup: the file is held; it will go stale.");
            connectorLock.Dispose(); connectorLock = null;
            log("Stopped.");
        }

        // Every VEGAS event handler has its own exception boundary: an exception must not reach VEGAS.
        private void OnProjectChanged(object sender, EventArgs args)
        {
            try
            {
                lock (stateLock) session.ProjectChanged();
                if (IsRunning) Heartbeat(true);
            }
            catch (Exception error) { Contain("ProjectOpened/Closed handler", error); }
        }

        // CB-03: VEGAS 23 exposes no undo history (only Project.Undo/Redo/IsModified), so these change notifications are the
        // host's only evidence that something besides the recorded CutBridge job reached the undo stack.
        private void WatchHostChanges(bool on)
        {
            EventHandler handler = OnHostChange, pool = OnMediaPoolChanged;
            session.TakePathsStale = true;   // changes made while nothing watched are unknown
            if (on)
            {
                vegas.TrackCountChanged += handler; vegas.TrackStateChanged += handler; vegas.TrackEventCountChanged += handler;
                vegas.TrackEventStateChanged += handler; vegas.TrackEventTimeChanged += handler; vegas.TrackEventDataChanged += handler;
                vegas.ProjectPropsChanged += handler; vegas.MarkersChanged += handler; vegas.MediaPoolChanged += handler;
                vegas.MediaPoolChanged += pool;
            }
            else
            {
                vegas.TrackCountChanged -= handler; vegas.TrackStateChanged -= handler; vegas.TrackEventCountChanged -= handler;
                vegas.TrackEventStateChanged -= handler; vegas.TrackEventTimeChanged -= handler; vegas.TrackEventDataChanged -= handler;
                vegas.ProjectPropsChanged -= handler; vegas.MarkersChanged -= handler; vegas.MediaPoolChanged -= handler;
                vegas.MediaPoolChanged -= pool;
            }
        }

        // A replaced or relinked file can change a take's media path without changing the take, so the cached paths go.
        private void OnMediaPoolChanged(object sender, EventArgs args)
        {
            session.TakePathsStale = true;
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
                if ((IsBusy && session.Action != null && Actions.Changes(session.Action)) || mutationJustEnded || panelReading) return;
                session.HandChanged = true; session.HandChangedMs = clock.ElapsedMilliseconds;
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
                string job, action; bool running, busy; long lastBeat;
                lock (stateLock) { job = session.JobId; action = session.Action; running = isRunning; busy = isBusy; lastBeat = heartbeatMs; }
                long now = clock.ElapsedMilliseconds;
                if (running && busy && action == "render" && job != null)
                {
                    bool cancel = session.RenderRunning && File.Exists(CancelPath(job));
                    bool due = lastBeat < 0 || now - lastBeat >= 2000;
                    if (HandlerMustAct(now, since, cancel, due))
                    {
                        bool logFallback = false;
                        lock (serviceLock) { if (handlerPathLoggedJob != job) { handlerPathLoggedJob = job; logFallback = true; } }
                        if (logFallback) log("Tick is not running during render; using the handler thread.");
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
                string job;
                lock (stateLock)
                {
                    job = session.JobId;
                    if (percent >= 0) renderPercent = percent;
                }
                if (!fromHandler && job != null && tickPathLoggedJob != job)
                { tickPathLoggedJob = job; log("Render service path: Tick (UI thread)."); }
                // Measurement probe (REL-19): which thread raises the event, once per job.
                if (thread != 0 && job != null && threadLoggedJob != job)
                {
                    threadLoggedJob = job;
                    log("Probe: RenderProgress raised on thread " + thread + "; connector UI thread " + uiThreadId + (thread == uiThreadId ? " (same)." : " (DIFFERENT)."));
                }
                if (session.RenderRunning && job != null && File.Exists(CancelPath(job))
                    && (lastCancelMs < 0 || clock.ElapsedMilliseconds - lastCancelMs > 2000))
                {
                    lastCancelMs = clock.ElapsedMilliseconds;
                    log(PressRenderCancel(job, fromHandler) ? "Pressed Cancel in the VEGAS main window (" + job + "): " + pressedInfo + "."
                        : pressedInfo != null ? "Cancel requested (" + job + "), nothing confirmed: " + pressedInfo + "."
                        : "Cancel requested, but the VEGAS main window shows no render progress with a Cancel button (" + job + "); nothing pressed.");
                }
                if (fromHandler && IsRunning) Heartbeat(false, true);
            }
            catch (Exception error) { Contain("render service", error); }
            finally { System.Threading.Monitor.Exit(serviceLock); }
        }

        // Test seam (C10): exercises the RenderProgress worker-thread heartbeat path without a live VEGAS render.
        internal void ServiceRenderHeartbeatForTest() { Heartbeat(false, true, true); }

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
            bool kindChanged, forceUpdate;
            lock (stateLock)
            {
                // The title keeps its percent while a load waits on a dialog ("100% - Untitled" under Missing Media, measured
                // 2026-12-06): VEGAS is then waiting for the user, not rendering.
                if (kind == "render" && modalDialogs.Length > 0) kind = "operation";
                kindChanged = kind != externalKind;
                forceUpdate = kindChanged || (kind == "operation" && !String.Equals(title, externalTitle, StringComparison.Ordinal));
                externalKind = kind; externalPercent = kind == "render" ? percent : -1;
                externalTitle = kind != null ? title : null;
            }
            if (kindChanged) log(kind == null ? "VEGAS is no longer busy outside CutBridge." : "VEGAS is busy outside CutBridge (" + kind + ", title: '" + title + "'): requests wait.");
            return forceUpdate;
        }

        // UI thread: visible dialogs of VEGAS that block its main window (Protocol.IsModalDialogWindow): Win32 #32770
        // (Open, Low on Memory, Preferences...) and WPF ones (Missing Media in VEGAS 23).
        private string[] ReadModalDialogs()
        {
            if (ModalDialogReader != null) return ModalDialogReader() ?? new string[0];
            if (vegas == null) return new string[0];
            uint self = (uint)Process.GetCurrentProcess().Id;
            IntPtr main = mainWindow;
            bool mainEnabled = main == IntPtr.Zero || IsWindowEnabled(main);
            List<string> found = new List<string>();
            EnumWindows(delegate(IntPtr top, IntPtr unused)
            {
                if (found.Count >= 8) return false;
                if (top == main || !IsWindowVisible(top)) return true;
                uint owner; GetWindowThreadProcessId(top, out owner);
                if (owner != self) return true;
                StringBuilder cls = new StringBuilder(32);
                GetClassName(top, cls, 32);
                string name = cls.ToString();
                if (name != "#32770" && mainEnabled) return true;   // no title read for the windows of an unblocked VEGAS
                string text = WindowText(top, 128);
                if (!Protocol.IsModalDialogWindow(name, text, IsWindowEnabled(top), mainEnabled)) return true;
                found.Add(String.IsNullOrWhiteSpace(text) ? "(untitled dialog)" : text.Trim());
                return true;
            }, IntPtr.Zero);
            return found.ToArray();
        }

        private bool PollModalDialogs()
        {
            string[] current;
            try { current = ReadModalDialogs(); }
            catch (Exception error) { Contain("modal dialog check", error); return false; }
            bool changed;
            lock (stateLock)
            {
                changed = current.Length != modalDialogs.Length;
                if (!changed)
                    for (int i = 0; i < current.Length; i++)
                        if (!String.Equals(current[i], modalDialogs[i], StringComparison.Ordinal)) { changed = true; break; }
                if (changed) modalDialogs = current;
            }
            if (changed) log(current.Length == 0 ? "VEGAS dialog closed." : "VEGAS dialog open: " + String.Join(", ", current));
            return changed;
        }

        // UI thread (C2): refresh CutBridge.home so a sidecar edited while VEGAS runs is surfaced without a restart.
        private bool RefreshSidecar()
        {
            if (!homeFromSidecar) return false;
            string current = Protocol.SidecarHome(documents);
            bool changed;
            lock (stateLock)
            {
                changed = !String.Equals(current, sidecarHome, StringComparison.Ordinal);
                sidecarHome = current;
            }
            string mismatch = HomeMismatch;
            if (!String.Equals(mismatch, loggedMismatch, StringComparison.Ordinal))
            {
                loggedMismatch = mismatch;
                log(mismatch ?? "CutBridge.home now matches this connector's folder.");
            }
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
        [DllImport("user32.dll")] private static extern bool IsWindowEnabled(IntPtr window);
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

        private void Heartbeat(bool force, bool fromHandler = false, bool bypassThrottle = false)
        {
            bool locked = fromHandler ? System.Threading.Monitor.TryEnter(heartbeatLock) : true;
            if (!fromHandler) System.Threading.Monitor.Enter(heartbeatLock);
            if (!locked) return;
            string writeError = null;
            try
            {
                long now = clock.ElapsedMilliseconds;
                long lastBeat;
                lock (stateLock) lastBeat = heartbeatMs;
                if (!force && !bypassThrottle && lastBeat >= 0 && now - lastBeat < 2000) return;
                Dictionary<string, object> beat = BuildHeartbeat(force, fromHandler);
                if (beat == null) return;
                string path = Path.Combine(home, "heartbeat.json");
                try
                {
                    if (force) Protocol.WriteAtomic(path, beat); else Protocol.WriteAdvisory(path, beat);
                    lock (stateLock) heartbeatMs = now;
                }
                // Liveness is advisory: a failed write must never stop the connector or abort a job.
                catch (IOException error) { lock (stateLock) heartbeatMs = now; writeError = error.Message; }
                catch (UnauthorizedAccessException error) { lock (stateLock) heartbeatMs = now; writeError = error.Message; }
            }
            finally { System.Threading.Monitor.Exit(heartbeatLock); }
            if (writeError != null) log("Heartbeat write skipped: " + writeError);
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

        // What a client may rely on beyond the action list: protected ranges, and the 1.5 fields of a detailed get_project.
        private static readonly string[] Capabilities = { "protection", "detail2" };

        private Dictionary<string, object> BuildHeartbeat(bool force, bool fromHandler)
        {
            if (force && !fromHandler && homeFromSidecar)
            {
                string current = Protocol.SidecarHome(documents);
                lock (stateLock) sidecarHome = current;
            }
            Dictionary<string, object> beat;
            lock (stateLock)
            {
                if (fromHandler && (!isRunning || !isBusy || session.Action != "render" || awaiting != null)) return null;
                bool busyNow = isBusy;
                bool external = !busyNow && externalKind != null;
                bool rendering = busyNow ? session.Action == "render" && awaiting == null : externalKind == "render";
                bool busy = busyNow || external;
                string action = busyNow ? session.Action : external ? (externalKind == "render" ? "vegas_ui" : "vegas_operation") : null;
                double percent = busyNow ? renderPercent : externalPercent;
                string[] dialogs = new string[modalDialogs.Length];
                Array.Copy(modalDialogs, dialogs, modalDialogs.Length);
                beat = new Dictionary<string, object>
                {
                    { "connector", "VEGAS" }, { "version", Protocol.Version }, { "updated_utc", DateTime.UtcNow.ToString("o") },
                    { "busy", busy }, { "state", awaiting != null ? "awaiting_approval" : rendering ? "rendering" : busy ? "busy" : "ready" },
                    { "export_mode", session.AutoExport ? "auto" : "approval" }, { "encoder_preference", session.EncoderPreference },
                    { "interpolation", session.Interpolation == 0 ? (object)"off" : session.Interpolation },
                    { "close_media_on_focus_loss", closeMedia }, { "keep_media_open", keepMediaAlwaysOpen }, { "actions", Actions.Supported },
                    { "capabilities", Capabilities }, { "protection", session.ProtectionBeat() }, { "panel_answers", panelAnswers.ToArray() },
                    { "approval", awaiting == null ? null : awaiting.Summary },
                    { "job_id", busyNow ? session.JobId : null }, { "action", action },
                    { "external_title", external ? externalTitle : null },
                    { "modal_dialogs", dialogs },
                    { "job_started_utc", busyNow ? jobStartedUtc.ToString("o") : null },
                    { "render_percent", rendering && percent >= 0 ? (object)percent : null },
                    { "project_token", session.ProjectToken }, { "interrupted_jobs", recoveredInterrupted.ToArray() },
                    { "interrupted_detail", recoveredDetail.ToArray() },
                    { "process_id", Process.GetCurrentProcess().Id }, { "home", home },
                    { "home_source", homeFromSidecar ? "sidecar" : "environment" }, { "sidecar_home", homeFromSidecar ? sidecarHome : null },
                    { "build_sha256", null }, { "reply_pending", pending == null ? null : pending.Id },
                    { "last_scan_utc", lastScanUtc == DateTime.MinValue ? null : lastScanUtc.ToString("o") },
                    { "request_count", requestCount }, { "last_request_id", lastRequestId }, { "last_claim_error", lastClaimError }
                };
            }
            beat["build_sha256"] = BuildSha();
            return beat;
        }

        private string ResponsePath(string id) { return Path.Combine(home, "responses", id + ".json"); }
        private string SpoolPath(string id) { return Path.Combine(home, "processing", id + ".reply"); }

        // Encodes a reply so it always fits MaxJsonBytes and always serializes cleanly: an oversized or
        // unserializable result becomes a small `failed` reply that keeps identifying fields and says whether an edit ran.
        private byte[] EncodeReply(string id, string state, object result, string error, string action)
        {
            try { return Protocol.Encode(Protocol.Reply(id, state, result, error)); }
            catch (Protocol.OversizeException)
            {
                Dictionary<string, object> small = new Dictionary<string, object> { { "oversize", true }, { "original_state", state } };
                CopySafeScalars(result as Dictionary<string, object>, small);
                bool edit = action != null && Actions.Writes(action);
                string message = state == "completed"
                    ? (edit ? "The command WAS applied, but its receipt exceeded 1 MiB and was not stored. Inspect the timeline with get_project and compare revision_before with revision; do not repeat the command."
                            : "The command ran, but its result exceeded 1 MiB and was not stored. Ask again for less data: a smaller limit, or for get_project detail=false (markers, regions and captions are not paged).")
                    : "The reply exceeded 1 MiB and was cut. " + (error == null ? "" : error.Length > 400 ? error.Substring(0, 400) : error);
                return Protocol.Encode(Protocol.Reply(id, "failed", small, message));
            }
            catch (Exception serializeError)
            {
                Dictionary<string, object> small = new Dictionary<string, object> { { "original_state", state } };
                CopySafeScalars(result as Dictionary<string, object>, small);
                bool edit = action != null && Actions.Writes(action);
                string cause = serializeError.GetType().Name + ": " + serializeError.Message;
                if (cause.Length > 400) cause = cause.Substring(0, 400);
                string message = state == "completed"
                    ? (edit ? "The command WAS applied, but its receipt could not be serialized (" + cause + "). Inspect the timeline with get_project; do not repeat the command."
                            : "The command ran, but its result could not be serialized (" + cause + ").")
                    : "The reply could not be serialized (" + cause + "). " + (error == null ? "" : error.Length > 400 ? error.Substring(0, 400) : error);
                return Protocol.Encode(Protocol.Reply(id, "failed", small, message));
            }
        }

        private static void CopySafeScalars(Dictionary<string, object> full, Dictionary<string, object> target)
        {
            if (full == null) return;
            string[] keys = { "action", "project_token", "revision", "revision_before", "revision_after", "timeline_changed", "interrupted", "output_path", "output_exists", "output_bytes" };
            foreach (string key in keys)
            {
                object value;
                if (full.TryGetValue(key, out value) && (value == null || value is string || value is bool || value is int || value is long || value is double)) target[key] = value;
            }
        }

        private void Reply(string id, string state, object result, string error)
        {
            Protocol.WriteAtomicBytes(ResponsePath(id), EncodeReply(id, state, result, error, session.Action));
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

        private bool TryDeliverSpooled(string id, string requestFile)
        {
            string spool = SpoolPath(id);
            if (!File.Exists(spool)) return false;
            string state; byte[] bytes;
            try
            {
                Dictionary<string, object> saved = Protocol.ReadObject(spool);
                if (Protocol.String(saved, "id") != id) { Protocol.DeleteQuietly(spool); return false; }
                state = Protocol.String(saved, "state");
                if (state != "completed" && state != "failed") { Protocol.DeleteQuietly(spool); return false; }
                bytes = File.ReadAllBytes(spool);
            }
            catch (Exception) { Protocol.DeleteQuietly(spool); return false; }
            PendingReply replay = new PendingReply { Id = id, Path = requestFile, State = state, Bytes = bytes };
            if (TryDeliver(replay))
            {
                log("Delivered pending " + state + " reply for " + id + " from previous run.");
                return true;
            }
            lock (stateLock) if (pending == null) pending = replay;
            log("Pending " + state + " reply for " + id + " is still held; retrying.");
            return true;
        }

        private void RecoverInterrupted()
        {
            string processingDir = Path.Combine(home, "processing");
            foreach (string file in Directory.GetFiles(processingDir))
            {
                if (!Protocol.IsRequestFile(file)) continue;
                string id = Path.GetFileNameWithoutExtension(file);
                if (!HasTerminalResponse(id))
                {
                    if (TryDeliverSpooled(id, file)) continue;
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
                    lock (stateLock)
                    {
                        recoveredInterrupted.Add(id);
                        recoveredDetail.Add(new Dictionary<string, object> { { "id", id }, { "recovered_utc", DateTime.UtcNow.ToString("o") } });
                        if (recoveredInterrupted.Count > 50) { recoveredInterrupted.RemoveAt(0); recoveredDetail.RemoveAt(0); }
                    }
                }
                else if (File.Exists(SpoolPath(id))) Protocol.DeleteQuietly(SpoolPath(id));
                Protocol.DeleteQuietly(file);
                log("Recovered interrupted request " + id + " without replay.");
            }
            foreach (string spool in Directory.GetFiles(processingDir, "*.reply"))
            {
                string id = Path.GetFileNameWithoutExtension(spool);
                if (!File.Exists(Path.Combine(processingDir, id + ".json"))) Protocol.DeleteQuietly(spool);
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
            bool sidecarChanged = RefreshSidecar();
            bool dialogsChanged = PollModalDialogs();
            // A dialog can turn the title's percent into an operation: decided before this heartbeat, so that it never says
            // "ready" with the dialog open (live 2026-12-06: a request was queued in that half second).
            if (dialogsChanged && !IsBusy) PollExternalBusy();
            if (sidecarChanged || dialogsChanged) Heartbeat(true);
            if (IsBusy && CurrentAction == "render" && AwaitingRender == null) ServiceRender(false);
            PendingReply currentPending;
            lock (stateLock) currentPending = pending;
            if (currentPending != null)
            {
                if (TryDeliver(currentPending))
                {
                    log("Delivered the pending reply for " + currentPending.Id + ".");
                    lock (stateLock) pending = null;
                    Heartbeat(true);
                }
                else { Heartbeat(false); return; }
            }
            if (AwaitingRender != null) { ServiceApproval(); return; }
            if (IsBusy) { Heartbeat(false); return; }
            // REL-16: VEGAS busy outside CutBridge (UI render or project load): claim nothing, requests stay queued.
            bool externalChanged = PollExternalBusy();
            if (externalKind != null || externalChanged) { Heartbeat(externalChanged); if (externalKind != null) return; }
            if (session.ProtectionStale && vegas != null)
            {
                try { session.LoadProtection(vegas.Project.FilePath); Heartbeat(true); }
                catch (Exception error) { Contain("protection of the open project", error); }
            }
            else if (vegas != null && session.Protection.Rules.Count > 0)
            {
                try { session.FollowSavedProject(vegas.Project.FilePath); }
                catch (Exception error) { Contain("protection of the saved project", error); }
            }
            string claimedId = null, claimedPath = null;
            try
            {
                string requestDirectory = Path.Combine(home, "requests");
                List<string> pendingFiles = new List<string>();
                foreach (string candidate in Directory.GetFiles(requestDirectory, "*.json")) if (Protocol.IsRequestFile(candidate)) pendingFiles.Add(candidate);
                string[] files = pendingFiles.ToArray();
                lock (stateLock) { lastScanUtc = DateTime.UtcNow; requestCount = files.Length; }
                Heartbeat(false);
                Array.Sort(files, StringComparer.Ordinal);
                foreach (string file in files)
                {
                    string id = Path.GetFileNameWithoutExtension(file);
                    lock (stateLock) lastRequestId = id;
                    string claimed = Path.Combine(home, "processing", id + ".json");
                    if (File.Exists(claimed)) { SettleExistingProcessing(file, claimed, id); continue; }
                    try { File.Move(file, claimed); }
                    catch (FileNotFoundException error)
                    {
                        string detail = "Claim file not found: " + error.Message + " (source exists: " + File.Exists(file) + ")";
                        if (lastClaimError != detail) log(detail);
                        lock (stateLock) lastClaimError = detail;
                        continue;
                    }
                    // An existing processing/<id>.json must not starve subsequent requests; only a held source defers.
                    catch (IOException error)
                    {
                        if (File.Exists(claimed)) { SettleExistingProcessing(file, claimed, id); continue; }
                        DeferClaim(error); break;
                    }
                    catch (UnauthorizedAccessException error) { DeferClaim(error); break; }
                    lock (stateLock) lastClaimError = null;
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
                // Unexpected: write a best-effort failed reply so the job does not hang in `running` until restart.
                lock (stateLock) { isBusy = false; session.JobId = null; awaiting = null; }
                Heartbeat(true);
                log("Unexpected error while handling " + claimedId + ": " + error.Message);
                try
                {
                    if (!HasTerminalResponse(claimedId))
                    {
                        byte[] fallback = EncodeReply(claimedId, "failed", null,
                            "Unexpected connector error while handling this request (" + error.Message + "). Effects may be unknown; inspect get_project before continuing and do not replay automatically.", null);
                        Protocol.WriteAtomicBytes(ResponsePath(claimedId), fallback);
                    }
                    Protocol.DeleteQuietly(claimedPath);
                }
                catch (Exception replyError) { log("Could not write fallback failure for " + claimedId + ": " + replyError.Message); }
            }
        }

        // C8: an existing processing/<id>.json collides with File.Move and would starve the queue if deferred with break.
        private void SettleExistingProcessing(string requestFile, string processingFile, string id)
        {
            try
            {
                if (HasTerminalResponse(id))
                {
                    Protocol.DeleteQuietly(requestFile);
                    Protocol.DeleteQuietly(processingFile);
                    log("Skipped duplicate request " + id + " (processing file and terminal reply already exist).");
                    return;
                }
                byte[] failed = EncodeReply(id, "failed", null, "A prior processing file already exists for this request ID. Effects are unknown; request not replayed.", null);
                Protocol.WriteAtomicBytes(ResponsePath(id), failed);
                Protocol.DeleteQuietly(requestFile);
                Protocol.DeleteQuietly(processingFile);
                log("Failed duplicate request " + id + " (orphan processing file existed); not replayed.");
            }
            catch (IOException error) { log("Could not settle duplicate request " + id + " (" + error.Message + "); skipped for now."); }
            catch (UnauthorizedAccessException error) { log("Could not settle duplicate request " + id + " (" + error.Message + "); skipped for now."); }
        }

        private void DeferClaim(Exception error)
        {
            string detail = "Claim deferred: " + error.Message;
            if (lastClaimError != detail) log(detail);
            lock (stateLock) lastClaimError = detail;
        }

        // The review gate's live values: the open project's token and the timeline's revision. A change made by hand makes the last read
        // old: the next look reads the timeline once, when VEGAS is idle and the changes have been quiet for a second. Until then no
        // revision is claimed, so nothing shown for the old one can be answered.
        internal string PanelToken { get { return session.ProjectToken; } }
        internal string PanelRevision
        {
            get
            {
                string last = session.LastReadRevision;
                if (last == null || !session.HandChanged) return last;
                if (IsBusy || ExternalBusy || clock.ElapsedMilliseconds - session.HandChangedMs < 1000) return null;
                session.LastReadRevision = null;   // a read that fails leaves none, never the old one
                panelReading = true;
                try { session.LastReadRevision = ReadRevision(); } finally { panelReading = false; }
                return session.LastReadRevision;
            }
        }
        private bool panelReading;

        // The answers this window wrote, by the SHA-256 of their file: the server takes a file as the person's only when it is in this list,
        // so a file written by something else is not read as a click. Kept for this VEGAS session only.
        private readonly List<string> panelAnswers = new List<string>();
        internal void PanelAnswerWritten(string digest)
        {
            lock (stateLock) { panelAnswers.Add(digest); if (panelAnswers.Count > 32) panelAnswers.RemoveAt(0); }
            if (IsRunning) Heartbeat(true);
        }
        internal Dictionary<string, object> PanelProtection { get { return session.ProtectionBeat(); } }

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
            lock (stateLock)
            {
                externalKind = null; externalPercent = -1; externalTitle = null;
                isBusy = true; renderPercent = -1; jobStartedUtc = claimedUtc;
                session.JobId = id; session.Action = null; session.RevisionBefore = null;
            }
            string action = null;
            try
            {
                Dictionary<string, object> request = Protocol.ReadObject(path);
                DateTime expires = Protocol.Expiry(request, id);
                action = Protocol.String(request, "action");
                lock (stateLock) session.Action = action;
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
            finally { bool clear; lock (stateLock) { clear = isBusy && awaiting == null; if (clear) { isBusy = false; session.JobId = null; } } if (clear) Heartbeat(true); }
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
                ActionFailureException partial = error as ActionFailureException;
                // After an undo was requested VEGAS must not be read (a read after Project.Undo() hung it): no revision_after here.
                bool skipRead = partial != null && partial.SkipRevisionRead;
                Dictionary<string, object> diagnostic = skipRead
                    ? new Dictionary<string, object> { { "action", action }, { "project_token", session.ProjectToken }, { "revision_before", session.RevisionBefore } }
                    : FailureDiagnostic(action);
                if (partial != null && partial.Details != null)
                    foreach (KeyValuePair<string, object> item in partial.Details)
                        if (!diagnostic.ContainsKey(item.Key)) diagnostic[item.Key] = item.Value;
                bool? changed = null; object flag;
                if (diagnostic.TryGetValue("timeline_changed", out flag) && flag is bool) changed = (bool)flag;
                // Guard refusals leave the timeline untouched; only uncertain failures need inspection advice.
                string message = skipRead ? error.Message
                    : OutputRules.FailureAdvice(error.Message, Actions.Changes(action), changed, diagnostic.ContainsKey("revision_after"));
                Finish(id, path, "failed", diagnostic, message);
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
            lock (stateLock) awaiting = new Awaiting { Id = id, Path = path, Parameters = parameters, Summary = summary, SinceMs = clock.ElapsedMilliseconds };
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
            Awaiting held;
            lock (stateLock) { held = awaiting; awaiting = null; }
            if (held == null) return;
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
            Awaiting held;
            lock (stateLock) { held = awaiting; awaiting = null; }
            if (held == null) return;
            DateTime now = DateTime.UtcNow;
            lock (progressLock) { progressPercent = -1; progressThread = 0; lastServiceMs = clock.ElapsedMilliseconds; }
            lock (stateLock) { renderPercent = -1; jobStartedUtc = now; }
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
            finally { bool clear; lock (stateLock) { clear = isBusy && awaiting == null; if (clear) { isBusy = false; session.JobId = null; } } if (clear) Heartbeat(true); }
        }

        // Publish idle before the terminal reply: an agent that reads the reply can submit at once.
        // Never throws: a reply that cannot be written is spooled and retried by Tick, and processing/<id>.json stays until it is.
        private void Finish(string id, string path, string state, object result, string error, string declined = null)
        {
            string action;
            lock (stateLock)
            {
                action = session.Action;
                mutationJustEnded = action != null && Actions.Changes(action);
                isBusy = false; session.JobId = null; jobEndedMs = clock.ElapsedMilliseconds;
            }
            Heartbeat(true);
            byte[] encoded = EncodeReply(id, state, result, error, action);
            bool finalOk = state == "completed" && !EncodingFailed(encoded);
            if (finalOk) CompletedJobs++; else if (declined != null) DeclinedJobs++; else FailedJobs++;
            History.Add(new JobRecord { Id = id, Error = error, Action = action, Started = jobStartedUtc, Ended = DateTime.UtcNow, Ok = finalOk, Declined = declined });
            if (History.Count > 80) History.RemoveAt(0);
            PendingReply reply = new PendingReply { Id = id, Path = path, State = finalOk ? "completed" : "failed", Result = result, Error = error, Action = action, Bytes = encoded };
            if (!TryDeliver(reply))
            {
                try { Protocol.WriteAtomicBytes(SpoolPath(id), encoded); }
                catch (IOException) { }
                catch (UnauthorizedAccessException) { }
                lock (stateLock) pending = reply;
                log("The " + reply.State + " reply for " + id + " could not be written; retrying. The request stays in processing until it is.");
                Heartbeat(true);
            }
        }

        private static bool EncodingFailed(byte[] encoded)
        {
            string head = Encoding.UTF8.GetString(encoded, 0, Math.Min(encoded.Length, 96));
            return head.Contains("\"state\":\"failed\"");
        }

        private bool TryDeliver(PendingReply reply)
        {
            try { Protocol.WriteAtomicBytes(ResponsePath(reply.Id), reply.Bytes); }
            catch (IOException) { return false; }
            catch (UnauthorizedAccessException) { return false; }
            if (File.Exists(SpoolPath(reply.Id))) Protocol.DeleteQuietly(SpoolPath(reply.Id));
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
