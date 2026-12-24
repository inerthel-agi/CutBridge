using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Drawing.Text;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using System.Windows.Forms;
using ScriptPortal.Vegas;

namespace CutBridge.VegasConnector
{
    // Look: a tally. The band under the title takes the state's colour and says the state in large type, readable from
    // across the room; the rail under it shows whether work can pass from the agent to VEGAS. Everything else is quiet
    // slate. State is never shown by hue alone: the word says it, a failed job is a full-height tick, a declined one hollow.
    internal sealed class BridgeWindow : Form
    {
        // Values live in Theme (OutputRules.cs) so a test can check every text/background pair for contrast.
        private static Color Bg, Card, Hover, Well, Hair, Ink, Muted, Faint;
        private static Color Blue, BlueText, Green, Orange, Red, RedText;
        private static bool contrastMode;

        private static Color Rgb(int rgb) { return Color.FromArgb(unchecked((int)0xFF000000) | rgb); }

        private static Color Mix(Color a, Color b, double t)
        {
            return Color.FromArgb((int)(a.R + (b.R - a.R) * t), (int)(a.G + (b.G - a.G) * t), (int)(a.B + (b.B - a.B) * t));
        }

        private static void Palette(bool highContrast)
        {
            contrastMode = highContrast;
            if (highContrast)
            {
                // The user's own high-contrast colours, nothing translucent.
                Bg = Card = Hover = Well = SystemColors.Window;
                Hair = Ink = Muted = Faint = Green = Orange = Red = RedText = SystemColors.WindowText;
                Blue = SystemColors.Highlight; BlueText = SystemColors.HotTrack;
                return;
            }
            Bg = Rgb(Theme.Base); Card = Rgb(Theme.Card); Hover = Rgb(Theme.Hover); Well = Rgb(Theme.Well); Hair = Rgb(Theme.Hair);
            Ink = Rgb(Theme.Ink); Muted = Rgb(Theme.Muted); Faint = Rgb(Theme.Faint); Blue = Rgb(Theme.Blue);
            BlueText = Rgb(Theme.BlueText); Green = Rgb(Theme.Green); Orange = Rgb(Theme.Orange); Red = Rgb(Theme.Red);
            RedText = Rgb(Theme.RedText);
        }

        // The tally band's fill and ink for UiState.Tone. High contrast keeps the window colours: the word carries the state.
        private static Color BandFill(int tone)
        {
            if (contrastMode) return SystemColors.Window;
            return Rgb(tone == 0 ? Theme.ReadyBand : tone == 1 ? Theme.WorkBand : tone == 2 ? Theme.AskBand : tone == 3 ? Theme.OffBand : Theme.FailBand);
        }

        private static Color BandInk(int tone)
        {
            if (contrastMode) return SystemColors.WindowText;
            return Rgb(tone == 2 ? Theme.AskInk : tone == 3 ? Theme.Ink : Theme.BandInk);
        }

        private static readonly Dictionary<string, string> Names = new Dictionary<string, string>
        {
            { "get_project", "Read project" }, { "list_renderers", "List export presets" }, { "list_effects", "List effects" },
            { "probe_media", "Inspect media" }, { "set_project", "Change project settings" }, { "add_clips", "Add clips" },
            { "edit_event", "Edit clip" }, { "split_event", "Split clip" }, { "delete_event", "Delete clip" },
            { "set_audio", "Set audio levels" }, { "set_event_speed", "Change clip speed" }, { "set_event_motion", "Animate clip" },
            { "add_effect", "Add effect" }, { "remove_effect", "Remove effect" }, { "set_transition", "Add transition" },
            { "undo_last", "Undo last edit" }, { "save_project", "Save project" }, { "render", "Render" }
        };

        private sealed class UiState
        {
            internal bool Running, Busy, Awaiting, External, Answering;   // Answering: running and its heartbeat is recent
            internal string Action;
            internal double Percent = -1;
            internal TimeSpan Elapsed;
            internal int Done, Failed, Declined, Sessions;
            internal string ProjectName = "", ProjectDetail = "", Error = "", Agent = "", AgentModel = "", Dialog = "";
            internal List<JobRecord> History = new List<JobRecord>();
            // What the tally shows: 0 ready, 1 working, 2 waiting for the user, 3 stopped, 4 could not start.
            internal int Tone
            {
                get
                {
                    if (!Running) return Error.Length > 0 ? 4 : 3;
                    if (Awaiting || (!Busy && Dialog.Length > 0)) return 2;
                    return Busy || External ? 1 : 0;
                }
            }
        }

        private sealed class LogEntry
        {
            internal string Time, Raw, Friendly;
            internal int Level, Repeat = 1; // Level: 0 info, 1 ok, 2 warning, 3 error
            internal string Text { get { return Repeat > 1 ? Friendly + "  ×" + Repeat : Friendly; } }
            public override string ToString() { return Time + " " + Text; }
        }

        private static string Pick(params string[] names)
        {
            // One FontFamily per candidate, disposed at once (the installed-font collection leaked clones).
            foreach (string name in names)
            {
                try { using (new FontFamily(name)) return name; }
                catch (ArgumentException) { }
            }
            return names[names.Length - 1];
        }

        // Bahnschrift (DIN) for the state and the headings, as on a slate or a tally; Segoe for everything that is read.
        private static readonly string DisplayFace = Pick("Segoe UI Variable Display", "Segoe UI", "Arial");
        private static readonly string HeadFace = DisplayFace;
        private static readonly string TextFace = Pick("Segoe UI Variable Text", "Segoe UI");
        private static readonly string MonoFace = Pick("Cascadia Mono", "Consolas");
        private static Font FTitle, FState, FClock, FHead, FHint, FBody, FBold, FSmall, FMono;

        // Painted metrics are written at 96 DPI and scaled with S(); fonts are in points and follow the DPI themselves.
        private static float scale = 1F;
        private static int S(int px) { return (int)Math.Round(px * scale); }

        private static void MakeFonts(float factor)
        {
            // The Bahnschrift faces named above are already semi-bold; a fallback face needs the bold style.
            FontStyle display = DisplayFace.StartsWith("Bahnschrift", StringComparison.Ordinal) ? FontStyle.Regular : FontStyle.Bold;
            FontStyle head = HeadFace.StartsWith("Bahnschrift", StringComparison.Ordinal) ? FontStyle.Regular : FontStyle.Bold;
            FTitle = new Font(HeadFace, 13F * factor, head); FState = new Font(DisplayFace, 19F * factor, display);
            FClock = new Font(HeadFace, 19F * factor, head); FHead = new Font(HeadFace, 11F * factor, head);
            FHint = new Font(TextFace, 10.5F * factor); FBody = new Font(TextFace, 10F * factor);
            FBold = new Font(TextFace, 10F * factor, FontStyle.Bold); FSmall = new Font(TextFace, 8.5F * factor);
            FMono = new Font(MonoFace, 8.5F * factor);
        }

        static BridgeWindow()
        {
            try { using (Graphics screen = Graphics.FromHwnd(IntPtr.Zero)) scale = Math.Max(1F, screen.DpiX / 96F); } catch (Exception) { }
            Palette(SystemInformation.HighContrast); MakeFonts(1F);
        }

        // Design preview only: a 96-DPI preview process imitates a scaled display and the high-contrast look.
        internal static void PreviewScale(float factor) { scale = factor; MakeFonts(factor); }
        internal static void PreviewContrast() { Palette(true); }

        private readonly Bridge bridge;
        private readonly Vegas host;
        private TableLayoutPanel layoutRef;
        private string projectName = "", projectDetail = "";
        private string startError = "";
        private static string homeError;
        private static BridgeWindow current;
        private static string lastReport = ""; private static DateTime lastReportAt = DateTime.MinValue;
        private bool dpiLogged;
        private string layoutNote;
        private DateTime nextProject = DateTime.MinValue;
        private readonly string home;
        private readonly bool preview;
        private readonly HeaderBar header = new HeaderBar();
        private readonly TallyBand tally = new TallyBand();
        // The review sheet replaces the body only. It is created on first use; its snapshot is read on a worker thread, one read at a time, every two seconds.
        private ReviewSheet review;
        private Button reviewButton;
        private bool reviewShown;        // the sheet is open (Control.Visible would also need the window to be visible)
        private DateTime nextReview;
        private bool reviewInFlight;
        private long loggedSuperseded = -1;   // the generation whose older-state notice is already in the log
        private readonly JobTrack track = new JobTrack();
        private readonly SectionBar rendersBar = new SectionBar("Export settings"), agentBar = new SectionBar("Assistants"), logBar = new SectionBar("Activity");
        private readonly Chip everything = new Chip("Everything"), errorsOnly = new Chip("Issues"), plain = new Chip("Summary"), raw = new Chip("Details");
        private readonly Chip askFirst = new Chip("Off, ask me"), autoExport = new Chip("On"), preferGpu = new Chip("Graphics card"), preferCpu = new Chip("Processor");
        private readonly Chip keepMedia = new Chip("Keep media open", true);
        // Frame generation the user wants agents to apply to finished renders (needs RIFE): one choice of Off, 2x, 3x, 4x, 6x.
        private readonly Chip rateOff = new Chip("Off"), rate2 = new Chip("2\u00d7"), rate3 = new Chip("3\u00d7"), rate4 = new Chip("4\u00d7"), rate6 = new Chip("6\u00d7");
        private bool? shownCloseMedia = false;
        private bool? shownKeepMedia;
        private Dictionary<string, object> shownApproval;
        private readonly AgentList agents = new AgentList();
        private readonly Label emptyAgents = new Label(), agentNote = new Label();
        private LinkLabel folderLink;
        private Label footPath;
        private string shownMismatch;
        private string agentName = "", agentModel = "";
        private bool animate = AnimationsEnabled();
        private bool keyReported;
        private readonly ListBox activity = new ListBox();
        private readonly List<LogEntry> entries = new List<LogEntry>();
        private readonly Timer timer = new Timer(), motion = new Timer();
        private readonly ToolTip hints = new ToolTip();
        private DateTime nextSessions = DateTime.MinValue;
        private string sessionSignature = "";
        private int openSessions;
        private Image mark;
        private Icon appIcon;

        [DllImport("dwmapi.dll")] private static extern int DwmSetWindowAttribute(IntPtr window, int attribute, ref int value, int size);
        [DllImport("user32.dll")] private static extern bool DestroyIcon(IntPtr icon);
        [DllImport("uxtheme.dll", CharSet = CharSet.Unicode)] private static extern int SetWindowTheme(IntPtr window, string app, string ids);
        [DllImport("shcore.dll")] private static extern int GetProcessDpiAwareness(IntPtr process, out int awareness);

        // A missing or unreadable CutBridge.home must not stop the window from opening: the cause is shown in it instead.
        private static string SafeHome()
        {
            homeError = null;
            try { return Protocol.Home(); }
            catch (Exception error) { homeError = error.Message; return ""; }
        }

        internal BridgeWindow(Vegas vegas) : this(vegas, SafeHome(), false) { }

        internal BridgeWindow(Vegas vegas, string mailbox, bool isPreview)
        {
            home = mailbox; preview = isPreview; host = vegas; current = this;
            if (!preview && home.Length == 0) startError = homeError ?? "CutBridge mailbox is not configured. Run scripts/Install-Vegas.ps1 to create CutBridge.home.";
            Text = preview ? "CutBridge - Design preview" : "CutBridge";
            BackColor = Bg; ForeColor = Ink; Font = FBody;
            // Scaled by S() rather than by WinForms: fonts already follow the DPI, painted metrics do not.
            AutoScaleMode = AutoScaleMode.None;
            // Never larger than the screen it opens on (a 150 % laptop, a short secondary display).
            Rectangle area = Screen.FromPoint(Cursor.Position).WorkingArea;
            ClientSize = new Size(Math.Min(S(890), area.Width - S(40)), Math.Min(S(780), area.Height - S(80)));
            MinimumSize = new Size(Math.Min(S(720), area.Width), Math.Min(S(676), area.Height));
            StartPosition = FormStartPosition.CenterParent;
            DoubleBuffered = true;
            BuildLayout();
            if (!preview && startError.Length == 0)
            {
                try { bridge = new Bridge(vegas, Log); }
                catch (Exception error) { startError = error.Message; }
            }
            // Every handler below has an exception boundary: an error is shown in the activity log, never thrown into VEGAS.
            timer.Interval = 350;
            timer.Tick += delegate { Guard("timer", OnTimer); };
            // The clock and the running clip move smoothly; this is cheap and only runs while a job is active.
            motion.Interval = 90;
            motion.Tick += delegate { Guard("animation", OnMotion); };
            tally.Transport += delegate { Guard("start/stop", Transport); };
            Radio(everything, errorsOnly, RebuildLog);
            Radio(plain, raw, RebuildLog);
            askFirst.Toggled += delegate { Guard("auto export", delegate { if (bridge != null) bridge.AutoExport = false; ShowExportSettings(); }); };
            autoExport.Toggled += delegate { Guard("auto export", delegate { if (bridge != null) bridge.AutoExport = true; ShowExportSettings(); }); };
            preferGpu.Toggled += delegate { Guard("encoder", delegate { if (bridge != null) bridge.EncoderPreference = "gpu"; ShowExportSettings(); }); };
            preferCpu.Toggled += delegate { Guard("encoder", delegate { if (bridge != null) bridge.EncoderPreference = "cpu"; ShowExportSettings(); }); };
            rateOff.Toggled += delegate { SetRate(0); }; rate2.Toggled += delegate { SetRate(2); }; rate3.Toggled += delegate { SetRate(3); };
            rate4.Toggled += delegate { SetRate(4); }; rate6.Toggled += delegate { SetRate(6); };
            keepMedia.Toggled += delegate { Guard("keep media open", delegate { if (bridge != null) bridge.KeepMediaAlwaysOpen = keepMedia.Checked; shownKeepMedia = null; RefreshMediaWarning(); }); };
            tally.Export.Pressed += delegate { Guard("approve render", delegate { if (tally.Answers() && bridge != null) bridge.Decide(true); }); };
            tally.Refuse.Pressed += delegate { Guard("refuse render", delegate { if (tally.Answers() && bridge != null) bridge.Decide(false); }); };
            FormClosing += delegate(object sender, FormClosingEventArgs args)
            {
                try { if (bridge != null && !OutputRules.CanClosePanel(bridge.IsBusy, bridge.AwaitingRender != null)) { args.Cancel = true; Log("Wait for the current command to finish before closing."); } }
                catch (Exception error) { Report("closing", error); }
            };
            FormClosed += delegate { Guard("close", OnClosed); };
            Guard("startup", delegate { RefreshStatus(); RefreshSessions(); });
            if (layoutNote != null) Log(layoutNote);
            if (preview)
            {
                string id = " (0123456789abcdef0123456789abcdef)";
                foreach (string line in new string[] { "Connected. Commands can edit the open VEGAS project.", "Running get_project" + id + ".", "Completed get_project.",
                    "Running add_clips" + id + ".", "Completed add_clips.", "Running set_event_motion" + id + ".",
                    "Failed set_event_motion: Keyframe time 61 s is beyond the event duration (60 s)", "Running add_effect" + id + ".", "Completed add_effect.",
                    "Running render" + id + "." }) Log(line);
                Log("Preview only. No connection or editing command has been started."); if (animate) motion.Start();
            }
            else timer.Start();
        }

        private void OnTimer()
        {
            if (IsDisposed) return;
            if (bridge != null) bridge.Tick();
            RefreshStatus();
            Guard("review", RefreshReview);
            if (DateTime.UtcNow >= nextSessions) { RefreshSessions(); nextSessions = DateTime.UtcNow.AddSeconds(1); }
        }

        private void OnMotion()
        {
            if (!Visible || WindowState == FormWindowState.Minimized || !animate || contrastMode) return;
            tally.Phase++;
            if (tally.SkyVisible)
                tally.Invalidate(new Rectangle(tally.Width * 42 / 100, 0, tally.Width, tally.Height));
            else if (tally.State.Busy)
            {
                track.Phase++;
                tally.Invalidate();
                if (track.Visible) track.Invalidate();
            }
        }

        // Switching views submits nothing. The tally band (Export, Refuse) and the footer stay where they are.
        private void ShowReview(bool show)
        {
            if (show) EnsureReview();
            if (review == null) return;
            reviewShown = show;
            reviewButton.Text = show ? "Settings" : "Back to edit";
            reviewButton.AccessibleName = show ? "Export settings and connections" : "Back to the edit";
            if (shownMismatch == null) footPath.Text = show ? "Ctrl+Tab   Switch sections" : "Export preferences and connected assistants";
            review.Visible = show;
            layoutRef.Visible = !show;
            if (show) { nextReview = DateTime.MinValue; RefreshReview(); review.FocusView(); }
            else reviewButton.Focus();   // focus returns to the control that opened the sheet
        }

        // Created on first use, so a fault in the sheet cannot stop the window or the connector from starting.
        private void EnsureReview()
        {
            if (review != null) return;
            ReviewSheet.UiScale = scale;
            review = new ReviewSheet(home, FBody, FBold) { Visible = false };
            review.Answered = delegate(string digest) { if (bridge != null) bridge.PanelAnswerWritten(digest); };
            Controls.Add(review);
            Controls.SetChildIndex(review, Controls.GetChildIndex(layoutRef) + 1);
            ApplyReviewPalette();
        }

        private void ApplyReviewPalette()
        {
            if (review != null) review.Animate = animate && !contrastMode;
            if (review != null) review.ApplyPalette(Bg, Ink, Muted, Well, Green, Orange, RedText, BlueText, Blue, contrastMode);
        }

        // One read in flight at a time. The read and the owner check run on a thread-pool thread; the answer is applied on the UI
        // thread. A failure is shown in the sheet, never thrown into the timer, so the connector keeps running.
        private void RefreshReview()
        {
            if (review == null || !reviewShown || reviewInFlight || DateTime.UtcNow < nextReview) return;
            nextReview = DateTime.UtcNow.AddSeconds(2);
            if (home.Length == 0) { review.Present(null, LiveNow()); return; }
            reviewInFlight = true;
            string path = Path.Combine(home, "panel", "state.json");
            string liveToken = bridge == null ? null : bridge.PanelToken;
            System.Threading.ThreadPool.QueueUserWorkItem(delegate
            {
                PanelSnapshot snapshot;
                try
                {
                    snapshot = PanelState.Read(path, DateTime.UtcNow, liveToken);
                    snapshot.OwnerAlive = PanelDecisions.OwnerAlive(snapshot.OwnerPid);
                }
                catch (Exception error) { snapshot = new PanelSnapshot { Status = PanelStatus.Malformed, Reason = "The review state could not be read (" + error.GetType().Name + ")." }; }
                try
                {
                    BeginInvoke(new Action(delegate
                    {
                        reviewInFlight = false;
                        Guard("review", delegate
                        {
                            if (review == null || !reviewShown) return;
                            if (snapshot.Superseded)   // an older state never replaces the newer one on screen
                            {
                                if (snapshot.Generation != loggedSuperseded) { loggedSuperseded = snapshot.Generation; Log(snapshot.Reason); }
                                return;
                            }
                            review.Present(snapshot, LiveNow());
                        });
                    }));
                }
                catch (Exception) { reviewInFlight = false; }   // the window is closing, or the handle is gone: nothing to show
            });
        }

        // The connector writes its heartbeat about every 2 s while it runs; a missing or old file means nothing answers, whatever IsRunning says.
        private bool HeartbeatFresh()
        {
            try { FileInfo beat = new FileInfo(Path.Combine(home, "heartbeat.json")); return beat.Exists && DateTime.UtcNow - beat.LastWriteTimeUtc < TimeSpan.FromSeconds(10); }
            catch (IOException) { return false; }
        }

        // The connector's own facts, read on the UI thread. The sheet labels them live.
        private LiveFacts LiveNow()
        {
            LiveFacts facts = new LiveFacts();
            if (bridge == null) return facts;
            // A failure here is logged and the rest of the facts still reach the sheet: a snapshot is never dropped for it.
            try
            {
                facts.Running = bridge.IsRunning; facts.Connected = facts.Running && HeartbeatFresh(); facts.Busy = bridge.IsBusy; facts.Awaiting = bridge.AwaitingRender != null;
                facts.ActionName = FriendlyAction(bridge.CurrentAction);
                facts.Percent = bridge.RenderPercent; facts.JobStartedUtc = bridge.JobStartedUtc;
                facts.Dialog = PanelState.Bounded(bridge.OpenDialog, 160) ?? ""; facts.External = bridge.ExternalBusy;
                facts.Token = bridge.PanelToken;
                try { facts.Revision = bridge.PanelRevision; }   // may read the timeline: a failure leaves the revision unknown, and nothing else
                catch (Exception error) { Report("live revision", error); }
                Dictionary<string, object> protection = bridge.PanelProtection;
                if (protection != null)
                {
                    facts.ProtectionState = FactText(protection, "state", "unknown");
                    facts.ProtectionGeneration = FactText(protection, "generation", "");
                    string rules = FactText(protection, "rules", "");
                    facts.ProtectionRules = rules.Length > 0 ? rules + " rule(s)" : "rules not read";
                    facts.ProtectionDetail = FactText(protection, "detail", "");
                }
                List<JobRecord> history = bridge.History;
                for (int index = Math.Max(0, history.Count - PanelViews.MaxJobs); index < history.Count; index++)
                {
                    JobRecord job = history[index];
                    facts.History.Add(new LiveJob { Id = job.Id ?? "", Name = FriendlyAction(job.Action), Error = PanelState.Bounded(job.Error, 300) ?? "",
                        Declined = job.Declined, Started = job.Started, Ended = job.Ended, Ok = job.Ok });
                }
            }
            catch (Exception error) { Report("live facts", error); }
            return facts;
        }

        private static string FactText(Dictionary<string, object> map, string key, string fallback)
        {
            object value;
            return map.TryGetValue(key, out value) && value != null ? PanelState.Bounded(Convert.ToString(value, System.Globalization.CultureInfo.InvariantCulture), 160) : fallback;
        }

        private void Transport() { if (bridge != null && bridge.IsRunning) StopBridge(); else StartBridge(); }

        private void OnClosed()
        {
            try { StopBridge(); } finally { timer.Stop(); motion.Stop(); timer.Dispose(); motion.Dispose(); }
        }

        // Exception boundary: runs a window-side handler and shows any error in the activity log instead of throwing.
        private void Guard(string what, Action action)
        {
            try { action(); } catch (Exception error) { Report(what, error); }
        }

        // Safe from paint and mouse handlers: the log write is posted, never done inline (a log write repaints the window).
        // The same message is shown at most once every 30 s so a repeating failure cannot flood the log.
        private static void Report(string what, Exception error)
        {
            try
            {
                BridgeWindow window = current;
                if (window == null || window.IsDisposed) return;
                string message = "Window error (" + what + "): " + error.GetType().Name + ": " + error.Message;
                if (message == lastReport && DateTime.UtcNow - lastReportAt < TimeSpan.FromSeconds(30)) return;
                lastReport = message; lastReportAt = DateTime.UtcNow;
                if (window.IsHandleCreated) window.BeginInvoke(new Action<string>(window.Log), message); else window.Log(message);
            }
            catch (Exception) { }
        }

        // ---------- drawing helpers ----------

        // Continuous-curvature corners: each corner starts earlier than a circular arc and bends more gently,
        // the squircle shape of Apple's cards and buttons. Radii are clamped so small shapes become capsules.
        private static GraphicsPath Round(RectangleF r, float radius)
        {
            GraphicsPath path = new GraphicsPath();
            float k = Math.Min(radius * 1.3F, Math.Min(r.Width, r.Height) / 2F), c = k * 0.3F;
            if (k <= 0.5F) { path.AddRectangle(r); return path; }
            path.AddBezier(r.X, r.Y + k, r.X, r.Y + c, r.X + c, r.Y, r.X + k, r.Y);
            path.AddLine(r.X + k, r.Y, r.Right - k, r.Y);
            path.AddBezier(r.Right - k, r.Y, r.Right - c, r.Y, r.Right, r.Y + c, r.Right, r.Y + k);
            path.AddLine(r.Right, r.Y + k, r.Right, r.Bottom - k);
            path.AddBezier(r.Right, r.Bottom - k, r.Right, r.Bottom - c, r.Right - c, r.Bottom, r.Right - k, r.Bottom);
            path.AddLine(r.Right - k, r.Bottom, r.X + k, r.Bottom);
            path.AddBezier(r.X + k, r.Bottom, r.X + c, r.Bottom, r.X, r.Bottom - c, r.X, r.Bottom - k);
            path.CloseFigure(); return path;
        }

        private static void FocusRing(Graphics g, RectangleF r, float radius, Color color)
        {
            g.SmoothingMode = SmoothingMode.AntiAlias;
            using (Pen ring = new Pen(color, 2F)) using (GraphicsPath path = Round(r, radius)) g.DrawPath(ring, path);
        }

        private static void Draw(Graphics g, string text, Font font, Color color, Rectangle r, TextFormatFlags align)
        {
            TextRenderer.DrawText(g, text, font, r, color, align | TextFormatFlags.NoPrefix | TextFormatFlags.EndEllipsis | TextFormatFlags.NoPadding);
        }

        // The large status shrinks to fit its line instead of ending in "...": null when it already fits, else a smaller font the caller disposes.
        private static Font FitFont(string text, Font font, int width)
        {
            int natural = TextRenderer.MeasureText(text, font, new Size(int.MaxValue, int.MaxValue), TextFormatFlags.NoPrefix | TextFormatFlags.NoPadding).Width;
            if (natural <= width || width <= 0) return null;
            return new Font(font.FontFamily, Math.Max(font.Size * 0.35F, font.Size * width / (float)natural), font.Style, GraphicsUnit.Point);
        }

        private static int Measure(string text, Font font)
        {
            return TextRenderer.MeasureText(text, font, new Size(int.MaxValue, S(40)), TextFormatFlags.NoPadding | TextFormatFlags.NoPrefix).Width;
        }

        // Green done, orange warning, red failed, grey information; the log also shows a glyph for each.
        private static Color LevelColor(int level) { return level == 3 ? Red : level == 2 ? Orange : level == 1 ? Green : Faint; }

        private static string FriendlyAction(string action)
        {
            string name;
            return action != null && Names.TryGetValue(action, out name) ? name : "Working";
        }

        // Elapsed job time as m:ss, or h:mm:ss past an hour.
        private static string Clock(TimeSpan span)
        {
            if (span < TimeSpan.Zero) span = TimeSpan.Zero;
            return span.TotalHours >= 1 ? string.Format("{0}:{1:00}:{2:00}", (int)span.TotalHours, span.Minutes, span.Seconds) : string.Format("{0}:{1:00}", span.Minutes, span.Seconds);
        }

        // ---------- controls ----------

        // Custom-painted control. Paint errors are reported to the log (never thrown); controls that take the keyboard
        // set Interactive and get a focus frame.
        private abstract class Surface : Control
        {
            protected Surface(bool interactive)
            {
                SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw, true);
                SetStyle(ControlStyles.Selectable, interactive); TabStop = interactive;
            }
            protected abstract void Render(PaintEventArgs e);
            // Where the focus ring goes: the whole control by default, the actual button for the tally.
            protected virtual RectangleF FocusBounds { get { return new RectangleF(1.5F, 1.5F, Width - 3, Height - 3); } }
            protected virtual float FocusRadius { get { return S(5); } }
            protected virtual Color FocusColor { get { return Ink; } }
            protected sealed override void OnPaint(PaintEventArgs e)
            {
                try
                {
                    Render(e);
                    if (Focused && ShowFocusCues) FocusRing(e.Graphics, FocusBounds, FocusRadius, FocusColor);
                }
                catch (Exception error) { BridgeWindow.Report("paint " + GetType().Name, error); }
            }
            protected override void OnGotFocus(EventArgs e) { Invalidate(); base.OnGotFocus(e); }
            protected override void OnLostFocus(EventArgs e) { Invalidate(); base.OnLostFocus(e); }
        }

        // The title strip: the name and the version, on the window's own slate.
        private sealed class HeaderBar : Surface
        {
            internal HeaderBar() : base(false) { }
            protected override void Render(PaintEventArgs e)
            {
                Graphics g = e.Graphics; g.Clear(Well);
                // The title takes the width the version label leaves; at 320 px and 200 % it shrinks instead of ending as "C".
                if (Width > S(280))
                {
                    using (SolidBrush aqua = new SolidBrush(Green))
                    using (SolidBrush pink = new SolidBrush(Blue))
                    {
                        g.FillRectangle(aqua, S(24), S(15), S(15), S(7));
                        g.FillRectangle(pink, S(41), S(15), S(7), S(7));
                        g.FillRectangle(pink, S(24), S(24), S(7), S(7));
                        g.FillRectangle(aqua, S(33), S(24), S(15), S(7));
                    }
                }
                int titleWidth = Math.Max(S(40), Width - S(56) - Measure(Protocol.Version, FHead) - S(16));
                Font fitted = FitFont("CutBridge", FTitle, titleWidth);
                Draw(g, "CutBridge", fitted ?? FTitle, Ink, new Rectangle(Width > S(280) ? S(56) : S(12), S(1), titleWidth, Height - S(4)), TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
                if (fitted != null) fitted.Dispose();
                Draw(g, (Width > S(420) ? "VEGAS   /   " : "") + Protocol.Version, FMono, Muted, new Rectangle(Width - S(160), S(1), S(136), Height - S(4)), TextFormatFlags.Right | TextFormatFlags.VerticalCenter);
            }
        }

        // The tally: a full-width band in the state's colour, the state in large type, the Start/Stop button, the link
        // between the agent and VEGAS and, while a render waits for the user, what will be written and the two answers.
        private sealed class TallyBand : Surface
        {
            internal UiState State = new UiState();
            internal int Phase;
            internal Dictionary<string, object> Summary; // the render that waits for an answer, or null
            internal readonly PillButton Export = new PillButton("Export", true), Refuse = new PillButton("Refuse", false);
            internal event EventHandler Transport;
            private bool hover;
            internal static int BaseHeight { get { return S(136); } }
            internal static int ApprovalHeight { get { return S(204); } }

            internal TallyBand() : base(true)
            {
                AccessibleRole = AccessibleRole.PushButton; AccessibleName = "Start CutBridge";
                Export.Visible = Refuse.Visible = false; Controls.Add(Export); Controls.Add(Refuse);
            }
            internal bool CanTransport { get { return OutputRules.CanStopConnector(State.Running, State.Busy, State.Awaiting); } }

            private readonly System.Diagnostics.Stopwatch quiet = new System.Diagnostics.Stopwatch();
            // Called when a card appears, then at every refresh: the buttons look inactive until they answer.
            internal void Arm(bool appeared)
            {
                if (appeared) quiet.Restart();
                bool armed = OutputRules.ApprovalArmed(quiet.ElapsedMilliseconds);
                if (Export.Armed == armed) return;
                Export.Armed = Refuse.Armed = armed; Invalidate(true);
            }
            // Whether a press counts. An early one answers nothing and starts the wait again.
            internal bool Answers()
            {
                if (OutputRules.ApprovalArmed(quiet.ElapsedMilliseconds)) return true;
                quiet.Restart(); return false;
            }
            protected override void OnKeyDown(KeyEventArgs e)
            {
                if ((e.KeyCode == Keys.Space || e.KeyCode == Keys.Return) && CanTransport && Transport != null) { e.Handled = true; Transport(this, EventArgs.Empty); }
                base.OnKeyDown(e);
            }

            // Below 480 px the button sits on the hint row, so the large status keeps the full width (it was cut to "R..." beside the clock).
            private Rectangle Button { get { return new Rectangle(Width - S(24) - S(104), Width < S(480) ? S(51) : S(14), S(104), S(34)); } }
            protected override RectangleF FocusBounds { get { Rectangle b = Button; return new RectangleF(b.X - S(4), b.Y - S(4), b.Width + S(8), b.Height + S(8)); } }
            protected override float FocusRadius { get { return S(8); } }
            protected override Color FocusColor { get { return BandInk(State.Tone); } }

            protected override void OnResize(EventArgs e)
            {
                Export.Location = new Point(S(21), Height - S(15) - Export.Height);
                Refuse.Location = new Point(Export.Right + S(4), Export.Top);
                base.OnResize(e);
            }
            protected override void OnMouseMove(MouseEventArgs e)
            {
                bool over = Button.Contains(e.Location) && CanTransport;
                if (over != hover) { hover = over; Cursor = over ? Cursors.Hand : Cursors.Default; Invalidate(); }
                base.OnMouseMove(e);
            }
            protected override void OnMouseLeave(EventArgs e) { hover = false; Cursor = Cursors.Default; Invalidate(); base.OnMouseLeave(e); }
            protected override void OnMouseClick(MouseEventArgs e)
            {
                if (e.Button == MouseButtons.Left && Button.Contains(e.Location) && CanTransport && Transport != null) { Focus(); Transport(this, EventArgs.Empty); }
                base.OnMouseClick(e);
            }

            private string Value(string key)
            {
                object v;
                return Summary != null && Summary.TryGetValue(key, out v) && v != null ? Convert.ToString(v, System.Globalization.CultureInfo.InvariantCulture) : "";
            }
            private string Seconds(string key)
            {
                object v;
                return Summary != null && Summary.TryGetValue(key, out v) && v != null
                    ? Convert.ToDouble(v, System.Globalization.CultureInfo.InvariantCulture).ToString("0.#", System.Globalization.CultureInfo.InvariantCulture) : "?";
            }
            private long? Number(string key)
            {
                object v;
                return Summary != null && Summary.TryGetValue(key, out v) && v != null ? (long?)Convert.ToInt64(v, System.Globalization.CultureInfo.InvariantCulture) : null;
            }

            protected override void Render(PaintEventArgs e)
            {
                Graphics g = e.Graphics; UiState s = State; Rectangle r = ClientRectangle;
                int tone = s.Tone; Color fill = BandFill(tone), ink = BandInk(tone);
                if (tone == 0 && !contrastMode) ink = Ink;
                bool busy = s.Running && s.Busy && !s.Awaiting, rendering = busy && s.Percent >= 0;
                // While rendering the band itself is the progress bar: the part done is brighter than the rest.
                Color rest = rendering && !contrastMode ? Rgb(Theme.WorkRest) : fill;
                g.Clear(rest); g.SmoothingMode = SmoothingMode.AntiAlias;
                if (SkyVisible) NightSky(g);
                if (rendering)
                {
                    int done = (int)Math.Round(r.Width * Math.Min(100, s.Percent) / 100.0);
                    // High contrast has one background colour, so there the progress is a bar along the bottom edge.
                    using (SolidBrush brush = new SolidBrush(contrastMode ? ink : fill))
                        g.FillRectangle(brush, contrastMode ? new Rectangle(0, BaseHeight - S(6), done, S(6)) : new Rectangle(0, 0, done, r.Height));
                }
                if (contrastMode) using (Pen edge = new Pen(ink)) { g.DrawLine(edge, 0, 0, r.Width, 0); g.DrawLine(edge, 0, r.Height - 1, r.Width, r.Height - 1); }

                int left = S(24); Rectangle b = Button;
                string word = !s.Running ? (s.Error.Length > 0 ? "Could not start" : "Stopped")
                    : s.Awaiting ? "Render waiting for you"
                    : busy ? (rendering ? "Rendering " + Math.Round(s.Percent) + " %" : FriendlyAction(s.Action))
                    : !s.Answering ? "Not answering"
                    : s.Dialog.Length > 0 ? "VEGAS needs an answer" : s.External ? "VEGAS is busy" : "Ready to edit";
                // A start failure replaces the generic hint: the cause is what the user needs to read.
                string hint = !s.Running ? (s.Error.Length > 0 ? s.Error : "Press Start so agents can edit the open project.")
                    : s.Awaiting ? (s.Agent.Length > 0 ? s.Agent : "An agent") + " asks to export this file. Check it, then export or refuse."
                    : busy ? (rendering ? "Writing the file. Keep this window open." : "Working in VEGAS. Keep this window open.")
                    : s.Dialog.Length > 0 ? "The dialog \u201c" + s.Dialog + "\u201d is open in VEGAS. Answer it there; agents wait until it is closed."
                    : !s.Answering ? "No heartbeat from VEGAS for over 10 s. Check that VEGAS is open and responsive; agents cannot be sure it answers."
                    : s.External ? "VEGAS is rendering or loading on its own. Agents wait until it is done."
                    : s.Sessions > 0 ? "Tell your assistant what to change in this project." : "Open your assistant and ask it to connect to VEGAS.";
                bool narrow = r.Width < S(480);
                int wordRight = narrow ? r.Width - left : b.X - S(16);
                if (busy && !narrow)
                {
                    Draw(g, Clock(s.Elapsed), FClock, ink, new Rectangle(wordRight - S(96), b.Y, S(96), b.Height), TextFormatFlags.Right | TextFormatFlags.VerticalCenter);
                    wordRight -= S(104);
                }
                Rectangle wordBox = new Rectangle(left - S(2), S(7), wordRight - left, S(42));
                using (Font fitted = FitFont(word, FState, wordRight - left))   // at 320 px and 150 % the word shrinks rather than reading "Rendering..."
                    Draw(g, word, fitted ?? FState, ink, wordBox, TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
                // Narrow: the clock leads the hint line, which stops short of the button on its row.
                Draw(g, busy && narrow ? Clock(s.Elapsed) + "  " + hint : hint, FHint, ink,
                    new Rectangle(left, S(50), (narrow ? b.X - S(16) : tone == 0 && Width >= S(650) ? r.Width / 2 : r.Width - left) - left, S(38)), TextFormatFlags.Left | TextFormatFlags.Top | TextFormatFlags.WordBreak);

                // Start, Stop, or Working while a command runs (it cannot be stopped then).
                bool disabled = !CanTransport;
                using (GraphicsPath path = Round(b, S(14))) using (SolidBrush face = new SolidBrush(tone == 0 && !contrastMode ? (hover ? Hover : Card) : disabled ? Mix(ink, rest, 0.5) : hover ? Mix(ink, rest, 0.18) : ink)) g.FillPath(face, path);
                Draw(g, !s.Running ? "Start" : disabled ? "Working" : "Disconnect", FBold, tone == 0 && !contrastMode ? Ink : rest, b, TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter);

                // The link: the agent on the left, the VEGAS project on the right, and the rail between them.
                string agent = s.Agent.Length > 0 ? s.Agent : "No assistant connected";
                string agentMeta = s.Agent.Length > 0 ? s.AgentModel : s.Running ? "Waiting for a connection" : "CutBridge is stopped";
                string project = s.ProjectName.Length > 0 ? s.ProjectName : "VEGAS";
                int top = S(87), span = r.Width - 2 * left;
                int leftWidth = Math.Min(span * 35 / 100, Math.Max(Measure(agent, FBold), Measure(agentMeta, FSmall)));
                int rightWidth = Math.Min(span * 40 / 100, Math.Max(Measure(project, FBold), Measure(s.ProjectDetail, FSmall)));
                Draw(g, agent, FBold, ink, new Rectangle(left, top, leftWidth, S(20)), TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
                Draw(g, agentMeta, FSmall, ink, new Rectangle(left, top + S(20), leftWidth, S(18)), TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
                Draw(g, project, FBold, ink, new Rectangle(r.Width - left - rightWidth, top, rightWidth, S(20)), TextFormatFlags.Right | TextFormatFlags.VerticalCenter);
                Draw(g, s.ProjectDetail, FSmall, ink, new Rectangle(r.Width - left - rightWidth, top + S(20), rightWidth, S(18)), TextFormatFlags.Right | TextFormatFlags.VerticalCenter);
                if (busy) DrawRail(g, s, busy, left + leftWidth + S(14), r.Width - left - rightWidth - S(14), top + S(19), rest, ink);

                if (Summary == null) return;
                // The render that waits: the file, four facts, and a line that says what to look at before answering.
                int y = BaseHeight, width = r.Width - 2 * left;
                using (Pen rule = new Pen(ink, S(2))) g.DrawLine(rule, left, y, r.Width - left, y);
                Draw(g, Value("file_name"), FTitle, ink, new Rectangle(left, y + S(10), width, S(26)), TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
                Draw(g, (Value("replaces_existing") == "True" ? "Replaces the existing file. " : "") + "Template: " + Value("template"), FSmall, ink,
                    new Rectangle(left, y + S(36), width, S(18)), TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
                string level = Value("bitrate_level");
                long? bps = Number("bitrate_bps"), estimate = Number("estimated_bytes"), free = Number("free_bytes");
                bool gpu = Value("encoder") == "gpu", mismatch = Value("matches_preference") == "False";
                bool tight = estimate != null && free != null && estimate.Value * 1.2 > free.Value;
                string[][] facts = {
                    new[] { "Picture", Value("resolution") + ", " + Value("width") + "\u00d7" + Value("height") + ", " + Value("fps") + " fps" },
                    new[] { "Encoder", (gpu ? "Graphics card" : "Processor") + (mismatch ? ", not your preference" : ", your preference") },
                    new[] { "Bitrate", bps == null ? "Not stated" : (level.Length == 0 ? "" : char.ToUpperInvariant(level[0]) + level.Substring(1) + ", ") + (bps.Value / 1e6).ToString("0.#", System.Globalization.CultureInfo.InvariantCulture) + " Mbps" },
                    new[] { "Size and length", (estimate == null ? "Size unknown" : "About " + OutputRules.Bytes(estimate)) + " for " + Seconds("duration") + " s, " + OutputRules.Bytes(free) + " free" } };
                for (int i = 0; i < facts.Length; i++)
                {
                    Rectangle cell = new Rectangle(left + (i % 2) * (width / 2), y + S(62) + (i / 2) * S(40), width / 2 - S(12), S(40));
                    Draw(g, facts[i][0], FSmall, ink, new Rectangle(cell.X, cell.Y, cell.Width, S(16)), TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
                    Draw(g, facts[i][1], FBold, ink, new Rectangle(cell.X, cell.Y + S(16), cell.Width, S(20)), TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
                }
                object heavyList; string heavy = "";
                if (Summary.TryGetValue("heavy_effects", out heavyList) && heavyList is System.Collections.IEnumerable)
                    foreach (object name in (System.Collections.IEnumerable)heavyList) heavy += (heavy.Length > 0 ? ", " : "") + name;
                object preflightValue;
                Dictionary<string, object> preflight = Summary.TryGetValue("preflight", out preflightValue) ? preflightValue as Dictionary<string, object> : null;
                string flagged = OutputRules.PreflightCardNote(preflight);
                string slow = heavy.Length > 0 ? "Very slow effects in this project: " + heavy + ". The render may take hours or stall." : null;
                string note = flagged != null ? flagged + (slow != null ? " " + slow : "")
                    : slow ?? (tight ? "The disk may be too small for this file." : Export.Armed ? "Nothing is written until you export." : "Read the request: the buttons answer in a moment.");
                // A warning is bold: on the band, weight says what colour cannot.
                Draw(g, note, flagged != null || slow != null || tight ? FBold : FSmall, ink,
                    new Rectangle(Refuse.Right + S(12), Refuse.Top, Math.Max(0, r.Width - left - Refuse.Right - S(12)), Refuse.Height), TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
            }

            // Solid when work can pass, dashed while no agent is connected, faded and labelled when CutBridge is stopped, and
            // interrupted by a label while a render or a VEGAS dialog waits for the user.
            // The night sky is decorative. Only the idle window paints it, behind the project summary.
            internal bool SkyVisible { get { return Width >= S(650) && State.Tone == 0 && State.Answering && !contrastMode; } }
            private void NightSky(Graphics g)
            {
                GraphicsState saved = g.Save();
                try
                {
                    float width = Math.Min(Width * .57F, S(620));
                    g.TranslateTransform(Width - width, 0);
                    g.ScaleTransform(width / 480F, BaseHeight / 136F);
                    double t = Phase * .028;
                    using (LinearGradientBrush sky = new LinearGradientBrush(new Rectangle(0, -1, 480, 115), Well, Rgb(0x235172), 90F))
                    using (SolidBrush light = new SolidBrush(Ink))
                    {
                        g.FillRectangle(sky, 0, 0, 480, 114);
                        for (int i = 0; i < 104; i++)
                        {
                            float x = (float)((i * 197 + t * (i % 3 + 1)) % 480);
                            float y = (i * 71 + i * i * 19) % 80;
                            float size = i % 8 == 0 ? 1.8F : 1F;
                            light.Color = Color.FromArgb(130 + (int)(95 * Math.Sin(t * 2 + i)), Ink);
                            g.FillEllipse(light, x, y, size, size);
                        }
                        // A translucent curtain with an undulating lower edge, lit from below.
                        for (int layer = 0; layer < 2; layer++)
                        {
                            Color hue = layer == 0 ? Blue : Green;
                            using (LinearGradientBrush glow = new LinearGradientBrush(new Rectangle(0, 0, 1, 80),
                                Color.FromArgb(0, hue), Color.FromArgb(180, hue), 90F))
                            using (Pen ray = new Pen(glow, 2.4F))
                            {
                                for (int x = 20; x < 475; x += 2)
                                {
                                    double a = x * .027 + t + layer * 1.8;
                                    float y = (float)(44 + layer * 9 + 12 * Math.Sin(a) + 7 * Math.Cos(.063 * x - t * .7)
                                        + 4 * Math.Sin(a * 2.7 + t));
                                    float dx = (float)(14 * Math.Cos(a * .55) - 18);
                                    g.DrawLine(ray, x + dx, 1, x, y);
                                }
                            }
                        }
                        for (int i = 8; i > 0; i--)
                        {
                            light.Color = Color.FromArgb(16, Ink);
                            float r = 10 + i * 2;
                            g.FillEllipse(light, 301 - r, 41 - r, 2 * r, 2 * r);
                        }
                        light.Color = Rgb(0xFFF2DB);
                        g.FillEllipse(light, 291, 31, 20, 20);
                        // Two ridgelines with folded, moonlit faces.
                        for (int layer = 0; layer < 2; layer++)
                        {
                            int[] peaks = layer == 0 ? new[] {64,44,75,58,77,49,82,63,76,45,71,53,64} :
                                new[] {78,60,90,67,84,71,97,88,106,79,92,67,82};
                            for (int j = 0; j < peaks.Length - 1; j++)
                            {
                                int x = j * 40, y = peaks[j], next = peaks[j + 1];
                                light.Color = layer == 0 ? Rgb(0x173550) : Rgb(0x0B2639);
                                g.FillPolygon(light, new[] { new Point(x,y), new Point(x+41,next), new Point(x+41,136), new Point(x,136) });
                                if (next < y)
                                {
                                    light.Color = layer == 0 ? Rgb(0x6C9CA9) : Rgb(0x225465);
                                    g.FillPolygon(light, new[] { new Point(x+40,next), new Point(x+34,next+10), new Point(x+36,next+11),
                                        new Point(x+19,next+23), new Point(x+25,next+12), new Point(x,y) });
                                }
                            }
                        }
                        for (int i = 0; i < 105; i++)
                        {
                            int x = 5 * i, h = 6 + (i * 97 % 21) + Math.Abs(50 - i) / 3;
                            light.Color = Well;
                            for (int j = 0; j < 3; j++)
                            {
                                int y = 124 - h + j * h / 5, w = (j + 2) * h / 15;
                                g.FillPolygon(light, new[] { new Point(x,y), new Point(x-w,y+h/2), new Point(x+w,y+h/2) });
                            }
                        }
                    }
                    using (LinearGradientBrush fade = new LinearGradientBrush(new Rectangle(0, 0, 481, 1), Well, Color.Transparent, 0F))
                    {
                        fade.InterpolationColors = new ColorBlend { Colors = new Color[] { Well, Color.FromArgb(245, Well), Color.Transparent, Color.Transparent, Color.FromArgb(155, Well) },
                            Positions = new float[] { 0, .13F, .44F, .66F, 1 } };
                        g.FillRectangle(fade, -1, -1, 482, 138);
                    }
                    using (LinearGradientBrush fade = new LinearGradientBrush(new Rectangle(0, 0, 1, 137), Well, Well, 90F))
                    {
                        fade.InterpolationColors = new ColorBlend { Colors = new Color[] { Well, Color.Transparent, Color.Transparent, Color.FromArgb(210, Well), Well },
                            Positions = new float[] { 0, .23F, .51F, .81F, 1 } };
                        g.FillRectangle(fade, -1, -1, 482, 138);
                    }
                }
                finally { g.Restore(saved); }
            }

            private void DrawRail(Graphics g, UiState s, bool busy, int x0, int x1, int y, Color back, Color ink)
            {
                int d = S(8);
                if (x1 - x0 < S(60)) return;
                bool dialog = s.Running && !s.Awaiting && !s.Busy && s.Dialog.Length > 0;
                string label = !s.Running ? "not linked" : s.Awaiting ? "your approval" : dialog ? s.Dialog : "";
                bool idle = s.Running && label.Length == 0 && s.Agent.Length == 0;
                using (Pen pen = new Pen(s.Running ? ink : Mix(ink, back, 0.5), S(2)))
                {
                    if (idle) pen.DashPattern = new float[] { 3F, 3F };
                    g.DrawLine(pen, x0 + d, y, x1 - d, y);
                }
                using (SolidBrush dot = new SolidBrush(ink))
                {
                    if (idle) using (Pen ring = new Pen(ink, S(2))) g.DrawEllipse(ring, x0 + 1, y - d / 2F + 1, d - 2, d - 2);
                    else g.FillEllipse(dot, x0, y - d / 2F, d, d);
                    g.FillEllipse(dot, x1 - d, y - d / 2F, d, d);
                    // A dot travels along the rail while a job runs; with animations off it rests at the agent's end.
                    if (busy) g.FillEllipse(dot, x0 + d + (Phase * S(7)) % Math.Max(1, x1 - x0 - 3 * d), y - d / 2F, d, d);
                }
                if (label.Length == 0) return;
                int width = Math.Min(Measure(label, FBold), x1 - x0 - S(70));
                // A dialog sits at the VEGAS end of the rail; the other labels sit in the middle.
                int x = dialog ? x1 - d - S(22) - width : (x0 + x1 - width) / 2;
                using (SolidBrush erase = new SolidBrush(back)) g.FillRectangle(erase, x - S(8), y - S(10), width + S(16), S(20));
                Draw(g, label, FBold, ink, new Rectangle(x, y - S(10), width, S(20)), TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter);
            }
        }

        // Recent jobs as ticks on a tape, newest on the right: a short tick is a finished job, a full-height one failed,
        // a hollow one was declined, and the job that runs pulses at the end.
        private sealed class JobTrack : Surface
        {
            internal JobTrack() : base(false) { }
            internal UiState State = new UiState();
            internal int Phase;
            internal ToolTip Hints;
            private int lastHover = -2;
            private static int Slot { get { return S(4); } }
            private static int Gap { get { return S(1); } }

            private Rectangle LaneRect { get { return new Rectangle(0, S(28), Width, S(30)); } }
            private int Capacity { get { return Math.Max(1, (LaneRect.Width - S(8)) / (Slot + Gap)); } }

            private List<JobRecord> VisibleJobs()
            {
                List<JobRecord> list = new List<JobRecord>(State.History);
                int room = Capacity - (State.Running && State.Busy ? 1 : 0);
                int skip = Math.Max(0, list.Count - room);
                return list.GetRange(skip, list.Count - skip);
            }

            protected override void OnMouseMove(MouseEventArgs e)
            {
                try { Hover(e); } catch (Exception error) { BridgeWindow.Report("job track hover", error); }
                base.OnMouseMove(e);
            }

            private void Hover(MouseEventArgs e)
            {
                List<JobRecord> list = VisibleJobs(); Rectangle lane = LaneRect;
                int total = list.Count + (State.Running && State.Busy ? 1 : 0);
                int right = lane.Right - S(4);
                int index = -1;
                for (int i = 0; i < total; i++)
                {
                    int x = right - (total - i) * (Slot + Gap);
                    if (e.X >= x && e.X < x + Slot + Gap && e.Y >= lane.Y && e.Y <= lane.Bottom) index = i;
                }
                if (index != lastHover)
                {
                    lastHover = index;
                    string tip = "";
                    if (index >= 0 && index < list.Count)
                        tip = FriendlyAction(list[index].Action) + (list[index].Ok ? ", done" : list[index].Declined != null ? ", declined (" + DeclinedWords(list[index].Declined) + ")" : ", failed") + " in " + Math.Max(0.1, (list[index].Ended - list[index].Started).TotalSeconds).ToString("0.0", System.Globalization.CultureInfo.InvariantCulture) + " s";
                    else if (index == list.Count && State.Busy) tip = FriendlyAction(State.Action) + ", running";
                    if (Hints != null) Hints.SetToolTip(this, tip);
                }
            }

            protected override void Render(PaintEventArgs e)
            {
                Graphics g = e.Graphics; g.Clear(Bg); g.SmoothingMode = SmoothingMode.AntiAlias;
                List<JobRecord> list = VisibleJobs(); bool running = State.Running && State.Busy;
                int all = State.Done + State.Failed + State.Declined;
                Draw(g, "Jobs", FHead, Ink, new Rectangle(0, 0, S(80), S(24)), TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
                if (list.Count < all)
                    Draw(g, "last " + list.Count + " of " + all + ", newest on the right", FSmall, Muted, new Rectangle(S(80), 0, Width - S(80), S(24)), TextFormatFlags.Right | TextFormatFlags.VerticalCenter);

                Rectangle lane = LaneRect;
                using (GraphicsPath path = Round(new RectangleF(lane.X + 0.5F, lane.Y + 0.5F, lane.Width - 1, lane.Height - 1), S(3)))
                {
                    using (SolidBrush brush = new SolidBrush(Well)) g.FillPath(brush, path);
                    if (contrastMode) using (Pen edge = new Pen(Hair)) g.DrawPath(edge, path);
                }
                int total = list.Count + (running ? 1 : 0), end = lane.Right - S(4), bottom = lane.Bottom - S(4), full = lane.Height - S(8), half = full * 55 / 100;
                g.SmoothingMode = SmoothingMode.None;
                for (int i = 0; i < total; i++)
                {
                    int x = end - (total - i) * (Slot + Gap);
                    if (running && i == total - 1)
                    {
                        // The running job breathes; with animations off it is simply the bright tick at the end.
                        int alpha = contrastMode ? 255 : 150 + (int)(105 * Math.Abs(Math.Sin(Phase * 0.25)));
                        using (SolidBrush body = new SolidBrush(Color.FromArgb(alpha, State.Awaiting ? Orange : Blue))) g.FillRectangle(body, x, bottom - full, Slot, full);
                    }
                    else if (list[i].Ok) using (SolidBrush body = new SolidBrush(Faint)) g.FillRectangle(body, x, bottom - half, Slot, half);
                    else if (list[i].Declined != null) using (Pen outline = new Pen(Orange)) g.DrawRectangle(outline, x, bottom - full, Slot - 1, full - 1);
                    else using (SolidBrush body = new SolidBrush(Red)) g.FillRectangle(body, x, bottom - full, Slot, full);
                }
                if (total == 0) Draw(g, "No job yet. Commands from your agent appear here.", FSmall, Muted, new Rectangle(lane.X + S(10), lane.Y, lane.Width - S(20), lane.Height), TextFormatFlags.Left | TextFormatFlags.VerticalCenter);

                // The counts in words; a number is coloured only when it is not zero, and reads without the colour.
                int at = 0, line = lane.Bottom + S(6);
                foreach (object[] part in new object[][] {
                    new object[] { State.Done.ToString(), Ink, FBold }, new object[] { " done, ", Muted, FBody },
                    new object[] { State.Failed.ToString(), State.Failed > 0 ? RedText : Ink, FBold }, new object[] { " failed, ", Muted, FBody },
                    new object[] { State.Declined.ToString(), State.Declined > 0 ? Orange : Ink, FBold }, new object[] { " declined", Muted, FBody } })
                {
                    int width = Measure((string)part[0], (Font)part[2]);
                    Draw(g, (string)part[0], (Font)part[2], (Color)part[1], new Rectangle(at, line, width + S(2), S(20)), TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
                    at += width;
                }
            }
        }

        private static string DeclinedWords(string outcome)
        {
            switch (outcome)
            {
                case "refused": return "refused in the panel";
                case "cancelled": return "cancelled by the agent";
                case "timed_out": return "no answer in 30 min";
                case "stopped": return "CutBridge stopped";
                default: return outcome;
            }
        }

        // A row of the body: a section heading, or the label of one setting, with its controls at the right.
        private sealed class SectionBar : Surface
        {
            internal string Title, RightText = "", Note = "";
            internal Color RightColor = Muted, NoteColor = Muted;
            private readonly bool heading;
            internal SectionBar(string title, bool heading = true) : base(false) { Title = title; this.heading = heading; }
            protected override void Render(PaintEventArgs e)
            {
                Graphics g = e.Graphics; g.Clear(Bg);
                Font font = heading ? FHead : FBody;
                Draw(g, Title, font, heading ? Ink : Muted, new Rectangle(0, 0, Width, Height), TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
                if (Note.Length > 0)
                {
                    // A short state line after the title, up to the first control on the right.
                    int x = Measure(Title, font) + S(12), right = Width;
                    foreach (Control c in Controls) right = Math.Min(right, c.Left);
                    Draw(g, Note, FSmall, NoteColor, new Rectangle(x, S(1), Math.Max(0, right - x - S(8)), Height), TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
                }
                if (RightText.Length > 0) Draw(g, RightText, FSmall, RightColor, new Rectangle(Width / 3, S(1), Width - Width / 3, Height), TextFormatFlags.Right | TextFormatFlags.VerticalCenter);
            }
            protected override void OnResize(EventArgs e)
            {
                int x = Width;
                for (int i = Controls.Count - 1; i >= 0; i--) { Control c = Controls[i]; x -= c.Width; c.Location = new Point(x, (Height - c.Height) / 2); x -= S(8); }
                base.OnResize(e);
            }
        }

        // The choices of one setting, side by side in a well.
        private sealed class Segments : Surface
        {
            internal Segments(params Chip[] chips) : base(false)
            {
                int x = S(2);
                foreach (Chip chip in chips) { chip.Location = new Point(x, S(2)); Controls.Add(chip); x += chip.Width; }
                Size = new Size(x + S(2), S(28));
            }
            protected override void Render(PaintEventArgs e)
            {
                Graphics g = e.Graphics; g.Clear(Bg); g.SmoothingMode = SmoothingMode.AntiAlias;
                using (GraphicsPath path = Round(new RectangleF(0.5F, 0.5F, Width - 1, Height - 1), S(5)))
                {
                    using (SolidBrush fill = new SolidBrush(Well)) g.FillPath(fill, path);
                    if (contrastMode) using (Pen edge = new Pen(Hair)) g.DrawPath(edge, path);
                }
            }
        }

        // One choice in a Segments well, or (isSwitch) an on/off switch for a setting that stands alone.
        private sealed class Chip : Surface
        {
            private bool isChecked;
            // Screen readers read the state from the accessible object: a CheckButton role alone left every chip unchecked for
            // them (measured through MSAA on 2026-11-12: GPU and Off were selected, their state lacked Checked).
            internal bool Checked
            {
                get { return isChecked; }
                set
                {
                    if (isChecked == value) return;
                    isChecked = value;
                    if (Visible && IsHandleCreated && !contrastMode && AnimationsEnabled())
                    {
                        if (slide == null)
                        {
                            slide = new System.Windows.Forms.Timer { Interval = 16 };
                            slide.Tick += delegate
                            {
                                double target = Checked ? 1 : 0;
                                if (!Visible || contrastMode || Math.Abs(target - amount) < .02)
                                {
                                    amount = target;
                                    slide.Stop();
                                }
                                else amount += (target - amount) * .32;
                                Invalidate();
                            };
                        }
                        slide.Start();
                    }
                    else amount = value ? 1 : 0;
                    Invalidate();
                    if (IsHandleCreated) AccessibilityNotifyClients(AccessibleEvents.StateChange, -1);
                }
            }
            protected override AccessibleObject CreateAccessibilityInstance() { return new ChipAccessible(this); }
            private sealed class ChipAccessible : ControlAccessibleObject
            {
                internal ChipAccessible(Chip owner) : base(owner) { }
                public override AccessibleStates State
                {
                    get { return ((Chip)Owner).Checked ? base.State | AccessibleStates.Checked : base.State; }
                }
            }
            internal bool Warn;     // drawn in orange: something needs the user's attention
            internal event EventHandler Toggled;
            private readonly string caption; private readonly bool isSwitch; private bool hover;
            private System.Windows.Forms.Timer slide;
            private double amount;
            protected override void Dispose(bool disposing)
            {
                if (disposing && slide != null) slide.Dispose();
                base.Dispose(disposing);
            }
            internal Chip(string text, bool isSwitch = false) : base(true)
            {
                caption = text; this.isSwitch = isSwitch;
                Size = isSwitch ? new Size(S(44), S(26)) : new Size(Measure(text, FSmall) + S(18), S(24)); Cursor = Cursors.Hand;
                AccessibleRole = AccessibleRole.CheckButton; AccessibleName = text;
            }
            protected override float FocusRadius { get { return isSwitch ? Height : S(4); } }
            protected override void OnKeyDown(KeyEventArgs e)
            {
                if (e.KeyCode == Keys.Space || e.KeyCode == Keys.Return) { e.Handled = true; OnClick(EventArgs.Empty); }
                base.OnKeyDown(e);
            }
            protected override void OnMouseEnter(EventArgs e) { hover = true; Invalidate(); base.OnMouseEnter(e); }
            protected override void OnMouseLeave(EventArgs e) { hover = false; Invalidate(); base.OnMouseLeave(e); }
            protected override void OnClick(EventArgs e) { Checked = !Checked; if (Toggled != null) Toggled(this, EventArgs.Empty); base.OnClick(e); }
            protected override void Render(PaintEventArgs e)
            {
                Graphics g = e.Graphics; g.SmoothingMode = SmoothingMode.AntiAlias;
                if (isSwitch)
                {
                    // On: a filled track with the knob at the right. Off: an outlined track with the knob at the left.
                    g.Clear(Bg);
                    RectangleF body = new RectangleF(S(4) + 0.5F, S(4) + 0.5F, Width - S(8) - 1, Height - S(8) - 1);
                    Color accent = Warn ? Orange : Green; float knob = body.Height - S(6);
                    using (GraphicsPath path = Round(body, body.Height))
                    {
                        using (SolidBrush fill = new SolidBrush(Mix(Well, accent, amount))) g.FillPath(fill, path);
                        if (!Checked || contrastMode) using (Pen pen = new Pen(Warn ? Orange : Checked ? Ink : hover ? Muted : Faint)) g.DrawPath(pen, path);
                    }
                    using (SolidBrush dot = new SolidBrush(Checked ? Well : Warn ? Orange : hover ? Ink : Muted))
                        g.FillEllipse(dot, body.X + S(3) + (float)amount * (body.Width - S(6) - knob), body.Y + S(3), knob, knob);
                    return;
                }
                g.Clear(Well);
                Color face = contrastMode ? Ink : Card;
                if (amount > 0 || hover)
                    using (GraphicsPath path = Round(new RectangleF(0.5F, 0.5F, Width - 1, Height - 1), S(8)))
                    {
                        using (SolidBrush fill = new SolidBrush(Mix(hover ? Hover : Well, face, amount))) g.FillPath(fill, path);
                        if (Checked) using (Pen pen = new Pen(Hair)) g.DrawPath(pen, path);
                    }
                Draw(g, caption, FSmall, Checked ? (contrastMode ? Bg : Ink) : hover ? Ink : Muted, ClientRectangle, TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter);
            }
        }

        // An answer on the tally band while a render waits: Primary is filled with the band's ink, the other is outlined.
        private sealed class PillButton : Surface
        {
            internal bool Primary, Armed;
            internal event EventHandler Pressed;
            private readonly string caption; private bool hover;
            internal PillButton(string text, bool primary) : base(true)
            {
                caption = text; Primary = primary; Cursor = Cursors.Hand;
                // The face is inset by 3 so the focus ring, in the same ink, shows around it.
                Size = new Size(Math.Max(S(102), Measure(text, FBold) + S(46)), S(40));
                AccessibleRole = AccessibleRole.PushButton; AccessibleName = text;
            }
            protected override float FocusRadius { get { return S(7); } }
            protected override Color FocusColor { get { return BandInk(2); } }
            protected override void OnKeyDown(KeyEventArgs e)
            {
                if (e.KeyCode == Keys.Space || e.KeyCode == Keys.Return) { e.Handled = true; Press(); }
                base.OnKeyDown(e);
            }
            protected override void OnMouseEnter(EventArgs e) { hover = true; Invalidate(); base.OnMouseEnter(e); }
            protected override void OnMouseLeave(EventArgs e) { hover = false; Invalidate(); base.OnMouseLeave(e); }
            protected override void OnMouseClick(MouseEventArgs e) { if (e.Button == MouseButtons.Left) { Focus(); Press(); } base.OnMouseClick(e); }
            private void Press() { if (Pressed != null) Pressed(this, EventArgs.Empty); }
            protected override void Render(PaintEventArgs e)
            {
                Graphics g = e.Graphics; Color back = BandFill(2), ink = BandInk(2);
                g.Clear(back); g.SmoothingMode = SmoothingMode.AntiAlias;
                using (GraphicsPath path = Round(new RectangleF(S(3) + 1F, S(3) + 1F, Width - S(6) - 2, Height - S(6) - 2), S(5)))
                {
                    if (Primary && Armed) using (SolidBrush brush = new SolidBrush(hover ? Mix(ink, back, 0.2) : ink)) g.FillPath(brush, path);
                    else
                    {
                        if (hover && Armed) using (SolidBrush brush = new SolidBrush(Mix(back, ink, 0.12))) g.FillPath(brush, path);
                        using (Pen pen = new Pen(ink, S(2))) g.DrawPath(pen, path);
                    }
                }
                Draw(g, caption, FBold, Primary && Armed ? back : ink, ClientRectangle, TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter);
            }
        }

        private sealed class AgentList : Surface
        {
            internal readonly List<AgentSession> Items = new List<AgentSession>();
            internal static int RowHeight { get { return S(48); } }
            internal ToolTip Hints;
            private int offset, hover = -1;
            internal AgentList() : base(true) { }
            protected override bool IsInputKey(Keys key) { return key == Keys.Up || key == Keys.Down || key == Keys.PageUp || key == Keys.PageDown || base.IsInputKey(key); }
            protected override void OnKeyDown(KeyEventArgs e)
            {
                int step = e.KeyCode == Keys.Down ? RowHeight : e.KeyCode == Keys.Up ? -RowHeight : e.KeyCode == Keys.PageDown ? Height : e.KeyCode == Keys.PageUp ? -Height : 0;
                if (step != 0) { offset += step; Clamp(); Invalidate(); e.Handled = true; }
                base.OnKeyDown(e);
            }
            private void Clamp() { offset = Math.Max(0, Math.Min(offset, Items.Count * RowHeight - Height)); }
            protected override void Render(PaintEventArgs e)
            {
                Graphics g = e.Graphics; g.Clear(Bg);
                for (int i = 0; i < Items.Count; i++)
                {
                    Rectangle row = new Rectangle(0, i * RowHeight - offset, Width, RowHeight);
                    if (row.Bottom < 0 || row.Top > Height) continue;
                    DrawRow(g, Items[i], row, i == hover);
                }
            }
            private static void DrawRow(Graphics g, AgentSession s, Rectangle b, bool hovered)
            {
                g.SmoothingMode = SmoothingMode.AntiAlias;
                Rectangle avatar = new Rectangle(b.X + S(2), b.Y + S(9), S(30), S(30));
                using (GraphicsPath path = Round(new RectangleF(avatar.X + 0.5F, avatar.Y + 0.5F, avatar.Width - 1, avatar.Height - 1), S(5)))
                {
                    using (SolidBrush fill = new SolidBrush(hovered ? BridgeWindow.Hover : Card)) g.FillPath(fill, path);
                    // An open session has a green edge; a closed one has none (and its state line says so).
                    if (s.Online || contrastMode) using (Pen ring = new Pen(s.Online ? Green : Faint)) g.DrawPath(ring, path);
                }
                Color glyph = s.Online ? Ink : Muted;
                string mark = AgentSessions.BrandMark(s);
                // The client mark when it can be drawn; any parse or GDI+ failure falls back to the letter avatar.
                if (mark == null || !SvgIcons.Fill(g, mark, new RectangleF(avatar.X + S(7), avatar.Y + S(7), avatar.Width - S(14), avatar.Height - S(14)), glyph))
                    Draw(g, s.Client.Length > 0 ? s.Client.Substring(0, 1).ToUpperInvariant() : "?", FBold, glyph, avatar, TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter);
                string model = s.ModelSource == "Not reported" ? "Connected app" : s.Model + ", " + (s.ModelSource == "Configured" ? "set in config" : "declared by the agent");
                int text = b.X + S(42), stateWidth = Measure(s.State, FSmall) + S(4), timeWidth = Measure(s.Activity, FSmall) + S(4);
                Draw(g, s.Client, FBold, Ink, new Rectangle(text, b.Y + S(6), b.Right - text - stateWidth - S(8), S(18)), TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
                Draw(g, s.State, FSmall, s.Online ? Green : Muted, new Rectangle(b.Right - stateWidth, b.Y + S(6), stateWidth, S(18)), TextFormatFlags.Right | TextFormatFlags.VerticalCenter);
                Draw(g, model, FSmall, Muted, new Rectangle(text, b.Y + S(24), b.Right - text - timeWidth - S(8), S(18)), TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
                Draw(g, s.Activity, FSmall, Muted, new Rectangle(b.Right - timeWidth, b.Y + S(24), timeWidth, S(18)), TextFormatFlags.Right | TextFormatFlags.VerticalCenter);
            }
            protected override void OnMouseWheel(MouseEventArgs e) { offset -= Math.Sign(e.Delta) * RowHeight; Clamp(); Invalidate(); base.OnMouseWheel(e); }
            protected override void OnResize(EventArgs e) { Clamp(); base.OnResize(e); }
            protected override void OnMouseMove(MouseEventArgs e)
            {
                try { Hover(e); } catch (Exception error) { BridgeWindow.Report("agent list hover", error); }
                base.OnMouseMove(e);
            }
            private void Hover(MouseEventArgs e)
            {
                int row = e.Y >= 0 && (e.Y + offset) / RowHeight < Items.Count ? (e.Y + offset) / RowHeight : -1;
                if (row != hover)
                {
                    hover = row; Invalidate();
                    if (Hints != null) Hints.SetToolTip(this, row >= 0 ? Items[row].Detail + "\nSessions of this app: " + Items[row].Count + " (the latest call is shown)\nLast tool: " + Items[row].LastTool : "");
                }
            }
            protected override void OnMouseLeave(EventArgs e) { hover = -1; Invalidate(); base.OnMouseLeave(e); }
            internal void Reload(List<AgentSession> sessions) { Items.Clear(); Items.AddRange(sessions); Clamp(); hover = -1; Invalidate(); }
        }

        // The well behind the activity log (a plain WinForms list sits inside it).
        private sealed class Frame : System.Windows.Forms.Panel
        {
            internal Frame() { DoubleBuffered = true; ResizeRedraw = true; }
            protected override void OnPaintBackground(PaintEventArgs e)
            {
                Graphics g = e.Graphics; g.Clear(Bg); g.SmoothingMode = SmoothingMode.AntiAlias;
                using (GraphicsPath path = Round(new RectangleF(0.5F, 0.5F, Width - 1, Height - 1), S(3)))
                {
                    using (SolidBrush fill = new SolidBrush(Well)) g.FillPath(fill, path);
                    if (contrastMode) using (Pen edge = new Pen(Hair)) g.DrawPath(edge, path);
                }
            }
        }

        // ---------- layout ----------

        // One column of rows; -1 is the row that takes the height that is left.
        private static TableLayoutPanel Stack(params int[] rows)
        {
            TableLayoutPanel panel = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 1, RowCount = rows.Length };
            panel.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
            foreach (int height in rows) panel.RowStyles.Add(height < 0 ? new RowStyle(SizeType.Percent, 100) : new RowStyle(SizeType.Absolute, S(height)));
            return panel;
        }

        private static SectionBar Setting(string label, Control control)
        {
            SectionBar row = new SectionBar(label, false) { Dock = DockStyle.Fill, Margin = Padding.Empty };
            row.Controls.Add(control);
            return row;
        }

        // Two chips that work as one choice: clicking either selects it and clears the other.
        private void Radio(Chip first, Chip second, Action changed)
        {
            first.Checked = true;
            first.Toggled += delegate { Guard("choice", delegate { first.Checked = true; second.Checked = false; changed(); }); };
            second.Toggled += delegate { Guard("choice", delegate { second.Checked = true; first.Checked = false; changed(); }); };
        }

        private void BuildLayout()
        {
            tally.State = track.State = new UiState();
            track.Hints = hints; agents.Hints = hints;
            // Body: jobs and activity on the left, settings and agents on the right, a hairline between the two.
            TableLayoutPanel body = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 2, RowCount = 1, Padding = new Padding(S(24), S(14), S(24), S(10)) };
            layoutRef = body;
            body.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 60)); body.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 40));
            body.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
            // Left rows: jobs, activity bar, log. Right rows: Renders, four settings, a gap, Agents, the agent list.
            TableLayoutPanel left = Stack(92, 36, -1), right = Stack(30, 32, 32, 32, 32, 14, 30, -1);
            left.Margin = new Padding(0, 0, S(20), 0); right.Margin = new Padding(S(20), 0, 0, 0);
            body.Controls.Add(left, 0, 0); body.Controls.Add(right, 1, 0);
            body.Paint += delegate(object sender, PaintEventArgs e) { using (Pen pen = new Pen(Hair)) e.Graphics.DrawLine(pen, right.Left - S(20), S(14), right.Left - S(20), body.Height - S(10)); };
            body.Resize += delegate { body.Invalidate(); };
            Controls.Add(body);

            TableLayoutPanel foot = new TableLayoutPanel { Dock = DockStyle.Bottom, Height = S(44), ColumnCount = 3, Padding = new Padding(S(24), 1, S(24), 0) };
            foot.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100)); foot.ColumnStyles.Add(new ColumnStyle(SizeType.Absolute, S(90))); foot.ColumnStyles.Add(new ColumnStyle(SizeType.Absolute, S(110)));
            foot.Paint += delegate(object sender, PaintEventArgs e) { using (Pen pen = new Pen(Hair)) e.Graphics.DrawLine(pen, 0, 0, foot.Width, 0); };
            footPath = new Label { Text = home.Length > 0 ? "Ctrl+Tab   Switch sections" : "Shared folder not configured", Font = FSmall, Dock = DockStyle.Fill, TextAlign = ContentAlignment.MiddleLeft, AutoEllipsis = true, Margin = Padding.Empty };
            hints.SetToolTip(footPath, "Shared folder between the agent and VEGAS: " + home);
            LinkLabel folder = folderLink = new LinkLabel
            {
                Text = "Bridge folder", Font = FSmall, LinkBehavior = LinkBehavior.AlwaysUnderline, Dock = DockStyle.Fill, TextAlign = ContentAlignment.MiddleRight,
                AccessibleName = "Open the shared folder", Margin = Padding.Empty
            };
            folder.LinkClicked += delegate { OpenFolder(); };
            foot.Controls.Add(footPath, 0, 0);
            reviewButton = new Button { Text = "Back to edit", AutoSize = true, Font = FBold, Dock = DockStyle.Fill, Margin = Padding.Empty, AccessibleName = "Show the review panel" };
            reviewButton.Margin = new Padding(0, S(5), 0, S(5));
            ReviewSheet.SoftEdge(reviewButton, S(11));
            reviewButton.Click += delegate { Guard("review", delegate { ShowReview(!reviewShown); }); };
            foot.Controls.Add(reviewButton, 1, 0); foot.Controls.Add(folder, 2, 0);
            hints.SetToolTip(folder, "Shared folder between the agent and VEGAS: " + home);
            // A narrow or scaled-up dock has no room for the path: it goes, and the two controls share the width instead of being cut.
            foot.Resize += delegate
            {
                bool narrow = foot.Width < S(328);
                if (footPath.Visible == !narrow && foot.Padding.Left == (narrow ? S(8) : S(24))) return;
                footPath.Visible = !narrow;
                foot.Padding = new Padding(narrow ? S(8) : S(24), 1, narrow ? S(8) : S(24), 0);
                foot.ColumnStyles[0] = narrow ? new ColumnStyle(SizeType.Absolute, 0) : new ColumnStyle(SizeType.Percent, 100);
                foot.ColumnStyles[1] = narrow ? new ColumnStyle(SizeType.Percent, 45) : new ColumnStyle(SizeType.Absolute, S(90));
                foot.ColumnStyles[2] = narrow ? new ColumnStyle(SizeType.Percent, 55) : new ColumnStyle(SizeType.Absolute, S(110));
            };
            Controls.Add(foot);
            // Docked after the body, in this order, so the title takes the top edge first and the tally the edge under it.
            tally.Dock = DockStyle.Top; tally.Height = TallyBand.BaseHeight; Controls.Add(tally);
            header.Dock = DockStyle.Top; header.Height = S(46); Controls.Add(header);

            try
            {
              using (Stream resource = Assembly.GetExecutingAssembly().GetManifestResourceStream("CutBridge.Logo.png"))
              {
                if (resource != null)
                {
                    using (Image image = Image.FromStream(resource)) mark = new Bitmap(image);
                    using (Bitmap tiny = new Bitmap(mark, new Size(32, 32)))
                    {
                        IntPtr handle = tiny.GetHicon();
                        try { using (Icon borrowed = Icon.FromHandle(handle)) appIcon = (Icon)borrowed.Clone(); }
                        finally { DestroyIcon(handle); }
                    }
                    Icon = appIcon;
                }
              }
            }
            catch (Exception error) { layoutNote = "Logo not loaded: " + error.Message; }

            track.Dock = DockStyle.Fill; track.Margin = Padding.Empty; left.Controls.Add(track, 0, 0);
            logBar.Dock = DockStyle.Fill; logBar.Margin = Padding.Empty;
            logBar.Controls.Add(new Segments(everything, errorsOnly)); logBar.Controls.Add(new Segments(plain, raw));
            left.Controls.Add(logBar, 0, 1);
            // The list sits inside the well, away from its rounded corners.
            Frame logFrame = new Frame { Dock = DockStyle.Fill, Padding = new Padding(S(2), S(6), S(2), S(6)), Margin = Padding.Empty };
            activity.Dock = DockStyle.Fill; activity.BorderStyle = BorderStyle.None;
            activity.DrawMode = DrawMode.OwnerDrawFixed; activity.ItemHeight = S(24); activity.IntegralHeight = false; activity.SelectionMode = SelectionMode.None;
            activity.AccessibleName = "Connector activity log"; activity.DrawItem += DrawLog;
            activity.DoubleClick += delegate
            {
                int index = activity.IndexFromPoint(activity.PointToClient(Cursor.Position));
                if (index >= 0) { try { LogEntry entry = (LogEntry)activity.Items[index]; Clipboard.SetText(entry.Time + "  " + entry.Raw); } catch (Exception) { } }
            };
            // A line too long for the column is read in full in its tooltip.
            int hinted = -2;
            activity.MouseMove += delegate(object sender, MouseEventArgs e)
            {
                Guard("log hint", delegate
                {
                    int index = activity.IndexFromPoint(e.Location);
                    if (index == hinted) return;
                    hinted = index;
                    LogEntry entry = index >= 0 && index < activity.Items.Count ? activity.Items[index] as LogEntry : null;
                    hints.SetToolTip(activity, entry == null ? "" : (raw.Checked ? entry.Raw : entry.Text) + " (double-click to copy this line)");
                });
            };
            hints.SetToolTip(raw, "Show each line as logged, job IDs included.");
            logFrame.Controls.Add(activity); left.Controls.Add(logFrame, 0, 2);

            rendersBar.Dock = DockStyle.Fill; rendersBar.Margin = Padding.Empty; right.Controls.Add(rendersBar, 0, 0);
            right.Controls.Add(Setting("Auto export", new Segments(askFirst, autoExport)), 0, 1);
            right.Controls.Add(Setting("Encoder", new Segments(preferGpu, preferCpu)), 0, 2);
            right.Controls.Add(Setting("Frame rate", new Segments(rateOff, rate2, rate3, rate4, rate6)), 0, 3);
            right.Controls.Add(Setting("Keep media open", keepMedia), 0, 4);
            // A short caption says little to a screen reader: each choice also names its setting.
            askFirst.AccessibleName = "Auto export off, ask me"; autoExport.AccessibleName = "Auto export on";
            preferGpu.AccessibleName = "Encoder: graphics card"; preferCpu.AccessibleName = "Encoder: processor";
            foreach (Chip rate in new Chip[] { rateOff, rate2, rate3, rate4, rate6 }) rate.AccessibleName = "Frame rate " + rate.AccessibleName;
            hints.SetToolTip(keepMedia, "On: CutBridge keeps VEGAS's \"Close media files when not the active application\" (Options > Preferences > General) off, now and at every start. With it on, media goes offline and snapshots fail while VEGAS is in the background. Orange: the preference is on now.");
            hints.SetToolTip(askFirst, "Auto export off: every render the agent asks for waits in this window for your approval.");
            hints.SetToolTip(autoExport, "Auto export on: renders start at once, without asking.");
            hints.SetToolTip(preferGpu, "Ask agents to pick render templates that encode on the graphics card (NVENC, QSV, AMF).");
            hints.SetToolTip(preferCpu, "Ask agents to pick render templates that encode on the processor.");
            hints.SetToolTip(rateOff, "Agents leave a render at the frame rate it was made in.");
            string multiply = "Ask agents to run frame generation on a finished render (RIFE on the graphics card), multiplying its frame rate by ";
            hints.SetToolTip(rate2, multiply + "2 (60 becomes 120)."); hints.SetToolTip(rate3, multiply + "3 (60 becomes 180)."); hints.SetToolTip(rate4, multiply + "4 (60 becomes 240).");
            hints.SetToolTip(rate6, multiply + "6 (60 becomes 360). RIFE is a separate program you install; see docs/agent-usage.md.");
            ShowExportSettings();

            agentBar.Dock = DockStyle.Fill; agentBar.Margin = Padding.Empty; right.Controls.Add(agentBar, 0, 6);
            System.Windows.Forms.Panel agentPanel = new System.Windows.Forms.Panel { Dock = DockStyle.Fill, Margin = Padding.Empty };
            agents.Dock = DockStyle.Fill; agents.AccessibleName = "MCP sessions and reported models";
            emptyAgents.Text = "Open your editing assistant and connect CutBridge to get started.";
            emptyAgents.TextAlign = ContentAlignment.TopLeft; emptyAgents.Dock = DockStyle.Fill; emptyAgents.Margin = Padding.Empty; emptyAgents.Padding = new Padding(0, S(4), 0, 0);
            // The note sits at the foot of the list in both states: command-line reads are not listed, so they leave no trace here.
            agentNote.Text = "Only connected apps appear here.";
            agentNote.AutoSize = true; agentNote.Dock = DockStyle.Bottom; agentNote.Margin = Padding.Empty; agentNote.Padding = new Padding(0, S(4), 0, 0);
            agentPanel.Controls.Add(agents); agentPanel.Controls.Add(emptyAgents); emptyAgents.BringToFront();
            agentPanel.Controls.Add(agentNote); agentNote.BringToFront();
            right.Controls.Add(agentPanel, 0, 7);
            ApplyColors();
        }

        // Colours of the stock WinForms controls; repeated when high contrast is switched on or off.
        private void ApplyColors()
        {
            BackColor = Bg; ForeColor = Ink;
            if (layoutRef != null) layoutRef.BackColor = Bg;
            emptyAgents.ForeColor = Muted; emptyAgents.BackColor = Bg;
            agentNote.ForeColor = Muted; agentNote.BackColor = Bg;
            activity.BackColor = Well; activity.ForeColor = Ink;
            if (reviewButton != null)
            {
                reviewButton.FlatStyle = contrastMode ? FlatStyle.Standard : FlatStyle.Flat;
                reviewButton.FlatAppearance.BorderSize = 0;
                reviewButton.BackColor = contrastMode ? Bg : Green; reviewButton.ForeColor = contrastMode ? Ink : Well;
                reviewButton.FlatAppearance.MouseOverBackColor = contrastMode ? Bg : Mix(Green, Ink, .23);
            }
            if (footPath != null) footPath.ForeColor = shownMismatch != null ? Orange : Muted;
            if (folderLink != null) { folderLink.LinkColor = Ink; folderLink.ActiveLinkColor = BlueText; folderLink.VisitedLinkColor = Ink; folderLink.DisabledLinkColor = Faint; }
            agentBar.RightColor = openSessions > 0 ? Green : Muted;
            ApplyReviewPalette();
        }

        [DllImport("user32.dll")] private static extern bool SystemParametersInfo(int action, int parameter, ref bool value, int update);
        private const int WmSettingChange = 0x1A, WmThemeChanged = 0x31A, WmDwmCompositionChanged = 0x31E;

        private static int Bgr(Color color) { return color.R | (color.G << 8) | (color.B << 16); }

        // Windows' "Animation effects" switch (SPI_GETCLIENTAREAANIMATION). Off stops the travelling dot and the pulse.
        private static bool AnimationsEnabled()
        {
            try { bool on = true; return !SystemParametersInfo(0x1042, 0, ref on, 0) || on; }
            catch (Exception) { return true; }
        }

        // A dark title bar in the window's own slate, so the caption and the panel read as one surface. Every call is
        // cosmetic and may fail on older Windows.
        private void ApplyBackdrop()
        {
            try
            {
                int dark = 1, round = 2, white = 0xFFFFFF, border = Bgr(Hair), caption = Bgr(Bg);
                DwmSetWindowAttribute(Handle, 20, ref dark, 4); DwmSetWindowAttribute(Handle, 33, ref round, 4);
                if (!contrastMode)
                {
                    DwmSetWindowAttribute(Handle, 34, ref border, 4); DwmSetWindowAttribute(Handle, 35, ref caption, 4); DwmSetWindowAttribute(Handle, 36, ref white, 4);
                }
                SetWindowTheme(activity.Handle, contrastMode || Bg.GetBrightness() >= 0.5F ? null : "DarkMode_Explorer", null);
            }
            catch (Exception) { }
        }

        protected override void OnHandleCreated(EventArgs args)
        {
            base.OnHandleCreated(args);
            Guard("window look", ApplyBackdrop);
        }

        protected override void WndProc(ref Message m)
        {
            base.WndProc(ref m);
            // Transparency, high contrast or animation settings changed: follow them without a restart.
            if ((m.Msg == WmSettingChange || m.Msg == WmThemeChanged || m.Msg == WmDwmCompositionChanged) && IsHandleCreated && !IsDisposed)
                Guard("appearance", delegate
                {
                    animate = AnimationsEnabled();
                    if (review != null) review.Animate = animate && !SystemInformation.HighContrast;
                    if (!preview && SystemInformation.HighContrast != contrastMode) { Palette(SystemInformation.HighContrast); ApplyColors(); Invalidate(true); }
                    ApplyBackdrop();
                });
        }

        // ---------- keyboard ----------
        // VEGAS shows this window from its own message loop, which may never run the WinForms dialog-key
        // preprocessing (so Tab does nothing). Key messages still reach the focused control's WndProc, and every
        // control forwards them to ProcessKeyPreview on its parent chain, so Tab is handled here without relying on
        // ProcessDialogKey. The same code also runs when the standard dialog path is active (ProcessTabKey below).

        [DllImport("user32.dll")] private static extern IntPtr SendMessage(IntPtr window, int message, IntPtr wParam, IntPtr lParam);
        private const int WmKeyDown = 0x100, WmChangeUiState = 0x127;

        // Visual order, top to bottom, left to right.
        // While the review sheet is open its own stops sit between the tally and the footer; hidden controls are skipped by MoveFocus.
        private Control[] FocusOrder()
        {
            List<Control> order = new List<Control> { tally, tally.Export, tally.Refuse };
            if (reviewShown && review != null) order.AddRange(review.Stops());
            order.AddRange(new Control[] { everything, errorsOnly, plain, raw, askFirst, autoExport, preferGpu, preferCpu,
                rateOff, rate2, rate3, rate4, rate6, keepMedia, agents, reviewButton, folderLink });
            return order.ToArray();
        }

        // Ctrl+Tab and Ctrl+Shift+Tab: the six views, while the review sheet is open.
        internal void CycleReview(bool forward) { if (review != null && reviewShown) review.Cycle(forward); }

        private void MoveFocus(bool forward)
        {
            Control[] order = FocusOrder(); int count = order.Length, at = -1;
            for (int i = 0; i < count; i++) if (order[i] != null && order[i].Focused) at = i;
            for (int step = 1; step <= count; step++)
            {
                int index = at < 0 ? (forward ? step - 1 : count - step) : ((at + (forward ? step : -step)) % count + count) % count;
                Control target = order[index];
                if (target == null || !target.Visible || !target.Enabled || !target.CanFocus) continue;
                // Show focus cues: Windows hides them until the keyboard is used, and nothing else has told it so here.
                try { SendMessage(Handle, WmChangeUiState, (IntPtr)((1 << 16) | 2), IntPtr.Zero); } catch (Exception) { }
                if (!ContainsFocus) Activate();
                ActiveControl = target;
                if (!target.Focused) target.Focus();
                return;
            }
        }

        private void OpenFolder()
        {
            try { if (home.Length > 0 && Directory.Exists(home)) Process.Start("explorer.exe", "\"" + home + "\""); }
            catch (Exception error) { Log("Cannot open folder: " + error.Message); }
        }

        protected override bool ProcessTabKey(bool forward)
        {
            try { MoveFocus(forward); } catch (Exception error) { Report("keyboard", error); }
            return true;
        }

        protected override bool ProcessKeyPreview(ref Message m)
        {
            try
            {
                if (m.Msg == WmKeyDown)
                {
                    Keys key = (Keys)(m.WParam.ToInt64() & 0xFFFF);
                    if (!keyReported) { keyReported = true; Log("Keyboard: the window receives key presses (" + key + ")."); } // measurement for VEGAS (see docs)
                    if (key == Keys.Tab && reviewShown && (ModifierKeys & (Keys.Control | Keys.Alt)) == Keys.Control) { CycleReview((ModifierKeys & Keys.Shift) == 0); return true; }
                    if (key == Keys.Tab && (ModifierKeys & (Keys.Control | Keys.Alt)) == 0) { MoveFocus((ModifierKeys & Keys.Shift) == 0); return true; }
                    if ((key == Keys.Space || key == Keys.Return) && folderLink != null && folderLink.Focused) { OpenFolder(); return true; }
                }
            }
            catch (Exception error) { Report("keyboard", error); }
            return base.ProcessKeyPreview(ref m);
        }

        protected override void OnShown(EventArgs args)
        {
            base.OnShown(args);
            Guard("keyboard focus", delegate { Activate(); ShowReview(true); });
            if (!dpiLogged) { dpiLogged = true; Guard("DPI probe", delegate { Log(DpiProbe()); }); }
        }

        // Measurement only (UX-08): nothing here changes the layout. Lets a VEGAS session read the real DPI behaviour.
        private string DpiProbe()
        {
            string awareness;
            try
            {
                int value;
                int result = GetProcessDpiAwareness(IntPtr.Zero, out value); // IntPtr.Zero = this process
                awareness = result != 0 ? "error 0x" + result.ToString("X8") : value == 0 ? "Unaware" : value == 1 ? "SystemAware" : value == 2 ? "PerMonitorAware" : "unknown " + value;
            }
            catch (DllNotFoundException) { awareness = "unavailable (older Windows)"; }
            catch (EntryPointNotFoundException) { awareness = "unavailable (older Windows)"; }
            catch (Exception error) { awareness = "failed: " + error.Message; }
            string graphics = "?", device = "n/a";
            try { using (Graphics g = CreateGraphics()) graphics = g.DpiX.ToString("0.#", System.Globalization.CultureInfo.InvariantCulture); } catch (Exception) { }
            try
            {
                System.Reflection.PropertyInfo property = typeof(Control).GetProperty("DeviceDpi"); // .NET Framework 4.7+
                if (property != null) device = Convert.ToString(property.GetValue(this, null), System.Globalization.CultureInfo.InvariantCulture);
            }
            catch (Exception) { }
            System.Globalization.CultureInfo invariant = System.Globalization.CultureInfo.InvariantCulture;
            return "DPI probe: awareness=" + awareness + ", graphicsDpi=" + graphics + ", DeviceDpi=" + device
                + ", AutoScaleDimensions=" + AutoScaleDimensions.Width.ToString("0.##", invariant) + "x" + AutoScaleDimensions.Height.ToString("0.##", invariant)
                + ", current=" + CurrentAutoScaleDimensions.Width.ToString("0.##", invariant) + "x" + CurrentAutoScaleDimensions.Height.ToString("0.##", invariant)
                + ", font=" + Font.SizeInPoints.ToString("0.##", invariant) + "pt, client=" + ClientSize.Width + "x" + ClientSize.Height;
        }

        // ---------- rows ----------

        private void DrawLog(object sender, DrawItemEventArgs args)
        {
            try { DrawLogItem(args); } catch (Exception error) { Report("activity paint", error); }
        }

        private void DrawLogItem(DrawItemEventArgs args)
        {
            if (args.Index < 0 || args.Index >= activity.Items.Count) return;
            LogEntry entry = (LogEntry)activity.Items[args.Index]; Graphics g = args.Graphics; Rectangle b = args.Bounds;
            using (SolidBrush brush = new SolidBrush(Well)) g.FillRectangle(brush, b);
            Draw(g, entry.Time, FSmall, Muted, new Rectangle(b.X + S(10), b.Y, S(56), b.Height), TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
            // The level is a glyph as well as a colour: a cross for an error, a mark for a warning, a tick for a success.
            Draw(g, entry.Level == 3 ? "\u00d7" : entry.Level == 2 ? "!" : entry.Level == 1 ? "\u2713" : "\u00b7", FBold, LevelColor(entry.Level),
                new Rectangle(b.X + S(68), b.Y, S(16), b.Height), TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter);
            Draw(g, raw.Checked ? entry.Raw : entry.Text, raw.Checked ? FMono : FBody, entry.Level == 3 ? RedText : entry.Level == 0 ? Muted : Ink,
                new Rectangle(b.X + S(90), b.Y, b.Width - S(98), b.Height), TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
        }

        // ---------- state ----------

        private UiState BuildState()
        {
            if (preview)
            {
                UiState sample = new UiState { Running = true, Answering = true, Busy = true, Action = "render", Percent = 62, Elapsed = TimeSpan.FromSeconds(41), Done = 128, Failed = 2, Sessions = Math.Max(1, openSessions),
                    ProjectName = "example-project", ProjectDetail = "1920\u00d71080, 59.94 fps, 229 events",
                    Agent = agentName.Length > 0 ? agentName : "Example agent", AgentModel = agentName.Length > 0 ? agentModel : "example-model" };
                DateTime now = DateTime.UtcNow; string[] kinds = { "get_project", "add_clips", "set_event_speed", "set_event_motion", "add_effect", "set_transition", "set_audio", "add_clips", "edit_event", "save_project", "get_project", "add_effect", "render", "get_project", "set_audio" };
                for (int i = 0; i < kinds.Length; i++) sample.History.Add(new JobRecord { Action = kinds[i], Started = now.AddSeconds(-90 + i * 5), Ended = now.AddSeconds(-88 + i * 5), Ok = i != 6 && i != 11 && i != 12, Declined = i == 12 ? "refused" : null });
                sample.Failed = 2; sample.Declined = 1;
                // CUTBRIDGE_PREVIEW_STATE=idle|approval|dialog|stopped|failed shows the other tally states in the design preview.
                string wanted = Environment.GetEnvironmentVariable("CUTBRIDGE_PREVIEW_STATE");
                if (wanted == "idle") { sample.Busy = false; sample.Percent = -1; }
                else if (wanted == "approval") { sample.Awaiting = true; sample.Percent = -1; sample.Elapsed = TimeSpan.FromSeconds(12); }
                else if (wanted == "dialog") { sample.Busy = false; sample.Percent = -1; sample.Dialog = "Missing Media"; }
                else if (wanted == "stopped" || wanted == "failed")
                {
                    sample.Running = false; sample.Busy = false; sample.Percent = -1; sample.Agent = "";
                    if (wanted == "failed") sample.Error = "Cannot write to D:\\Projects\\CutBridge\\work\\bridge. Choose another folder.";
                }
                return sample;
            }
            UiState state = new UiState { Sessions = openSessions, ProjectName = projectName, ProjectDetail = projectDetail, Error = startError, Agent = agentName, AgentModel = agentModel };
            if (bridge == null) return state;
            state.Running = bridge.IsRunning; state.Answering = state.Running && HeartbeatFresh(); state.Busy = bridge.IsBusy; state.Action = bridge.CurrentAction;
            state.Percent = bridge.RenderPercent; state.Done = bridge.CompletedJobs; state.Failed = bridge.FailedJobs;
            state.Awaiting = bridge.AwaitingRender != null; state.Declined = bridge.DeclinedJobs;
            state.Dialog = bridge.OpenDialog; state.External = bridge.ExternalBusy;
            state.History = bridge.History;
            if (state.Busy) state.Elapsed = DateTime.UtcNow - bridge.JobStartedUtc;
            return state;
        }

        internal void StartBridge()
        {
            if (preview) return;
            try
            {
                if (bridge == null) throw new InvalidOperationException(startError.Length > 0 ? startError : "CutBridge is not available.");
                bridge.Start(); startError = ""; timer.Start();
            }
            catch (Exception error) { startError = Explain(error); Log("Cannot start: " + startError); }
            Guard("refresh", delegate { RefreshStatus(); RefreshSessions(); });
        }

        // Plain-language cause for a start failure; the original message is the fallback.
        private string Explain(Exception error)
        {
            try
            {
                if (error is UnauthorizedAccessException) return "Cannot write to " + home + ". Choose another folder.";
                int code = System.Runtime.InteropServices.Marshal.GetHRForException(error) & 0xFFFF;
                if (error is IOException && (code == 32 || code == 33)) return "Another VEGAS instance is already connected to " + home + LockOwner() + ".";
            }
            catch (Exception) { }
            return error.Message;
        }

        private string LockOwner()
        {
            try
            {
                string text = File.ReadAllText(Path.Combine(home, "heartbeat.json"));
                Match pid = Regex.Match(text, "\"process_id\"\\s*:\\s*(\\d+)"), stamp = Regex.Match(text, "\"updated_utc\"\\s*:\\s*\"([^\"]+)\"");
                string result = pid.Success ? " (process " + pid.Groups[1].Value + ", this is " + Process.GetCurrentProcess().Id + ")" : "";
                DateTime when;
                if (stamp.Success && DateTime.TryParse(stamp.Groups[1].Value, System.Globalization.CultureInfo.InvariantCulture, System.Globalization.DateTimeStyles.RoundtripKind, out when))
                    result += ", heartbeat " + Math.Max(0, (int)(DateTime.UtcNow - when.ToUniversalTime()).TotalSeconds) + " s ago";
                return result;
            }
            catch (Exception) { return ""; }
        }

        private void StopBridge()
        {
            if (bridge != null && !OutputRules.CanStopConnector(bridge.IsRunning, bridge.IsBusy, bridge.AwaitingRender != null)) return;
            if (bridge != null) bridge.Stop();
            RefreshStatus();
        }

        private void RefreshStatus()
        {
            RefreshProject();
            UiState state = BuildState();
            tally.State = state; track.State = state;
            tally.AccessibleName = state.Running ? (!OutputRules.CanStopConnector(state.Running, state.Busy, state.Awaiting) ? "CutBridge is working" : "Disconnect CutBridge") : "Start CutBridge";
            // Reduced motion: no animation timer; the clock still advances with this 350 ms refresh.
            motion.Interval = tally.SkyVisible ? 50 : 90;
            // The sky is drawn on VEGAS's own interface thread (5 to 10 ms a frame): it stands still while the person works or plays in VEGAS.
            motion.Enabled = animate && !contrastMode && (state.Busy || tally.SkyVisible && ActiveForm == this) && Visible && WindowState != FormWindowState.Minimized;
            tally.Invalidate(); track.Invalidate();
            ShowApproval(preview ? PreviewApproval() : bridge == null ? null : bridge.AwaitingRender);
            RefreshMediaWarning();
            RefreshHomeMismatch();
        }

        // Surfaces Bridge.HomeMismatch in the panel footer whenever CutBridge.home diverges from the watched mailbox.
        private void RefreshHomeMismatch()
        {
            if (footPath == null) return;
            string mismatch = preview || bridge == null ? null : bridge.HomeMismatch;
            if (String.Equals(mismatch, shownMismatch, StringComparison.Ordinal)) return;
            shownMismatch = mismatch;
            if (mismatch != null)
            {
                footPath.Text = "Folder mismatch: " + mismatch;
                footPath.ForeColor = Orange;
                hints.SetToolTip(footPath, mismatch);
            }
            else
            {
                footPath.Text = home.Length > 0 ? "Ctrl+Tab   Switch sections" : "Shared folder not configured";
                footPath.ForeColor = Muted;
                hints.SetToolTip(footPath, "Shared folder between the agent and VEGAS: " + home);
            }
        }

        // The Keep media open toggle shows the saved choice, and turns orange while VEGAS closes media on focus loss (read by the
        // bridge every 5 s).
        private void RefreshMediaWarning()
        {
            bool? close = preview ? Environment.GetEnvironmentVariable("CUTBRIDGE_PREVIEW_MEDIA") == "1" : bridge == null ? (bool?)null : bridge.CloseMediaOnFocusLoss;
            bool keep = !preview && bridge != null && bridge.KeepMediaAlwaysOpen;
            if (!OutputRules.ShouldRefreshMediaChip(close, shownCloseMedia, keep, shownKeepMedia)) return;
            shownCloseMedia = close;
            shownKeepMedia = keep;
            keepMedia.Checked = keep;
            keepMedia.Warn = close == true;
            keepMedia.Invalidate();
            ShowExportSettings();
        }

        // The answers appear in the tally (flashing panel + VEGAS on the taskbar with a system chime, without stealing focus) when a render starts waiting, and clear when it is answered.
        private void ShowApproval(Dictionary<string, object> summary)
        {
            if (summary == shownApproval) { if (summary != null) tally.Arm(false); return; }
            if (summary != null) tally.Arm(true);
            int attention = OutputRules.ApprovalAttentionChange(shownApproval != null, summary != null, preview);
            shownApproval = summary; tally.Summary = summary; tally.Export.Visible = tally.Refuse.Visible = summary != null;
            tally.Height = TallyBand.BaseHeight + (summary != null ? TallyBand.ApprovalHeight : 0);
            Grow(summary != null ? TallyBand.ApprovalHeight : 0);
            tally.Invalidate();
            if (attention > 0 && IsHandleCreated) Guard("attention", Flash);
            else if (attention < 0 && IsHandleCreated) Guard("attention", StopFlash);
        }

        private int grown;

        // The card adds its height to the window while it is shown, when the screen has room, so the log keeps its lines.
        private void Grow(int wanted)
        {
            if (WindowState != FormWindowState.Normal) { if (wanted == 0) grown = 0; return; }
            int room = Screen.FromControl(this).WorkingArea.Bottom - Bottom;
            int delta = wanted > 0 ? Math.Max(0, Math.Min(wanted, room)) - grown : -grown;
            if (delta == 0) return;
            grown += delta; Height += delta;
        }

        [DllImport("user32.dll")] private static extern bool FlashWindowEx(ref FlashInfo info);
        [StructLayout(LayoutKind.Sequential)] private struct FlashInfo { internal uint Size; internal IntPtr Window; internal uint Flags, Count, Timeout; }

        private IntPtr VegasMainWindowHandle()
        {
            try { return host == null || host.MainWindow == null ? IntPtr.Zero : host.MainWindow.Handle; }
            catch (Exception) { return IntPtr.Zero; }
        }

        private static void FlashHandle(IntPtr window, uint flags)
        {
            if (window == IntPtr.Zero) return;
            FlashInfo info = new FlashInfo { Size = (uint)Marshal.SizeOf(typeof(FlashInfo)), Window = window, Flags = flags };
            FlashWindowEx(ref info);
        }

        // Taskbar attention + system chime without stealing focus: flash panel and VEGAS until brought to front.
        private void Flash()
        {
            const uint startFlags = 3 | 12; // FLASHW_ALL | FLASHW_TIMERNOFG
            FlashHandle(Handle, startFlags);
            IntPtr vegasWindow = VegasMainWindowHandle();
            if (vegasWindow != IntPtr.Zero && vegasWindow != Handle) FlashHandle(vegasWindow, startFlags);
            try { System.Media.SystemSounds.Exclamation.Play(); } catch (Exception) { }
        }

        private void StopFlash()
        {
            FlashHandle(Handle, 0); // FLASHW_STOP
            IntPtr vegasWindow = VegasMainWindowHandle();
            if (vegasWindow != IntPtr.Zero && vegasWindow != Handle) FlashHandle(vegasWindow, 0);
        }

        // The choices follow the bridge settings (defaults while the bridge is absent).
        private void ShowExportSettings()
        {
            bool auto = bridge != null && bridge.AutoExport;
            string encoder = bridge != null ? bridge.EncoderPreference : "gpu";
            askFirst.Checked = !auto; autoExport.Checked = auto; preferGpu.Checked = encoder == "gpu"; preferCpu.Checked = encoder == "cpu";
            ShowRateSettings();
        }

        private void SetRate(int value)
        {
            Guard("frame rate", delegate { if (bridge != null) bridge.Interpolation = value; ShowRateSettings(); });
        }

        // The frame-rate choice follows the bridge setting (Off while the bridge is absent). The line beside "Renders" says
        // what the user must know: media that VEGAS closes in the background, or the program a frame-rate choice needs.
        private void ShowRateSettings()
        {
            int rate = bridge != null ? bridge.Interpolation : 0;
            rateOff.Checked = rate == 0; rate2.Checked = rate == 2; rate3.Checked = rate == 3; rate4.Checked = rate == 4; rate6.Checked = rate == 6;
            bool closes = shownCloseMedia == true;
            rendersBar.Note = closes ? "VEGAS closes media in the background" : rate == 0 ? "" : "\u00d7" + rate + " needs RIFE";
            rendersBar.NoteColor = closes ? Orange : Muted; rendersBar.Invalidate();
        }

        private Dictionary<string, object> previewApproval;
        private Dictionary<string, object> PreviewApproval()
        {
            if (Environment.GetEnvironmentVariable("CUTBRIDGE_PREVIEW_STATE") != "approval") return null;
            if (previewApproval == null)
                previewApproval = new Dictionary<string, object>
                {
                    { "file_name", "bf2042-gameplay-wm.mp4" }, { "template", "AVC (H.264)  \u00b7  Internet UHD 2160p 59.94 fps (NVENC)" }, { "width", 3840 }, { "height", 2160 },
                    { "fps", 59.94 }, { "resolution", "4K UHD" }, { "encoder", "gpu" }, { "matches_preference", true }, { "bitrate_bps", 80000000L },
                    { "bitrate_level", "high" }, { "duration", 121.2 }, { "estimated_bytes", 1212000000L }, { "free_bytes", 412000000000L }, { "replaces_existing", false }
                };
            return previewApproval;
        }

        // Read on the UI thread only while idle: reading the project during a render would contend with VEGAS.
        private void RefreshProject()
        {
            if (preview || host == null || bridge == null || bridge.IsBusy || DateTime.UtcNow < nextProject) return;
            nextProject = DateTime.UtcNow.AddSeconds(2);
            try
            {
                Project project = host.Project; int events = 0;
                foreach (Track trackItem in project.Tracks) events += trackItem.Events.Count;
                projectName = string.IsNullOrEmpty(project.FilePath) ? "Untitled project" : Path.GetFileNameWithoutExtension(project.FilePath);
                projectDetail = project.Video.Width + "\u00d7" + project.Video.Height + ", "
                    + project.Video.FrameRate.ToString("0.##", System.Globalization.CultureInfo.InvariantCulture) + " fps, " + events + (events == 1 ? " event" : " events");
            }
            catch (Exception) { projectName = projectDetail = ""; }
        }

        internal void RefreshSessions()
        {
            // An empty home (not configured) must not be read as a relative folder.
            List<AgentSession> sessions = home.Length == 0 ? new List<AgentSession>() : AgentSessions.Group(AgentSessions.Read(home, DateTime.UtcNow));
            int connected = 0; StringBuilder signature = new StringBuilder();
            AgentSession first = null;
            foreach (AgentSession session in sessions)
            {
                if (session.Online) { connected++; if (first == null) first = session; }
                signature.Append(session.Id).Append(session.Count).Append(session.Client).Append(session.Model).Append(session.ModelSource).Append(session.State).Append(session.Activity).Append(session.LastTool);
            }
            openSessions = connected;
            // The agent's end of the tally's link: the first connected app, and how many more there are.
            agentName = first == null ? "" : first.Client + (connected > 1 ? " and " + (connected - 1) + " more" : "");
            agentModel = first == null ? "" : first.ModelSource == "Not reported" ? "Editing assistant" : first.Model;
            bool scroll = agents.Height > 0 && sessions.Count * AgentList.RowHeight > agents.Height;
            agentBar.RightText = sessions.Count == 0 ? "" : connected + " connected" + (scroll ? ", scroll for more" : ""); agentBar.RightColor = connected > 0 ? Green : Muted; agentBar.Invalidate();
            // Only one of the two is shown: the note while there is no session, the list otherwise.
            emptyAgents.Visible = sessions.Count == 0; agents.Visible = sessions.Count > 0;
            if (sessionSignature == signature.ToString()) return;
            sessionSignature = signature.ToString();
            agents.Reload(sessions);
        }

        // ---------- log ----------

        // May be called from a VEGAS event thread: marshalled to the UI thread, and never throws into the caller.
        internal void Log(string text)
        {
            try
            {
                if (IsDisposed) return;
                if (IsHandleCreated && InvokeRequired) { BeginInvoke(new Action<string>(Log), text); return; }
                string now = DateTime.Now.ToString("HH:mm:ss");
                LogEntry last = entries.Count > 0 ? entries[entries.Count - 1] : null;
                if (last != null && last.Raw == text) { last.Repeat++; last.Time = now; } // a repeated line must not push the others out
                else
                {
                    entries.Add(new LogEntry { Time = now, Raw = text, Level = Classify(text), Friendly = Summarize(text) });
                    if (entries.Count > 150)
                    {
                        // Drop the oldest information first; errors and warnings of level 3 are kept as long as possible.
                        int drop = 0;
                        for (int i = 0; i < entries.Count - 1; i++) if (entries[i].Level < 3) { drop = i; break; }
                        entries.RemoveAt(drop);
                    }
                }
                RebuildLog();
                RefreshStatus();
            }
            catch (Exception) { }
        }

        private void RebuildLog()
        {
            int visible = Math.Max(1, activity.ClientSize.Height / activity.ItemHeight);
            bool follow = activity.Items.Count == 0 || activity.TopIndex + visible >= activity.Items.Count; // keep the place of a user who scrolled up
            int top = activity.TopIndex;
            activity.BeginUpdate();
            try
            {
                activity.Items.Clear();
                foreach (LogEntry entry in entries) if ((!errorsOnly.Checked || entry.Level >= 2) && (raw.Checked || entry.Level != 0)) activity.Items.Add(entry);
                activity.TopIndex = follow ? Math.Max(0, activity.Items.Count - visible) : Math.Min(top, Math.Max(0, activity.Items.Count - 1));
            }
            finally { activity.EndUpdate(); }
        }

        private static int Classify(string text)
        {
            if (text.StartsWith("Completed", StringComparison.Ordinal) || text.StartsWith("Connected", StringComparison.Ordinal) || text.StartsWith("Pressed Cancel", StringComparison.Ordinal)) return 1;
            if (text.StartsWith("Failed", StringComparison.Ordinal) || text.StartsWith("Rejected", StringComparison.Ordinal)
                || text.StartsWith("Cannot", StringComparison.Ordinal) || text.StartsWith("Mailbox error", StringComparison.Ordinal)
                || text.StartsWith("Window error", StringComparison.Ordinal) || text.StartsWith("Recovered interrupted", StringComparison.Ordinal)) return 3;
            if (text.StartsWith("Running", StringComparison.Ordinal) || text.StartsWith("DPI probe", StringComparison.Ordinal)
                || text.StartsWith("Window: ", StringComparison.Ordinal) || text.StartsWith("Keyboard: ", StringComparison.Ordinal)) return 0;
            return 2;
        }

        // Plain wording by default; the Raw chip shows the line as logged, job IDs included.
        private static string Summarize(string text)
        {
            string compact = Regex.Replace(text, @"\s*\([0-9a-f]{32}\)", "");
            Match match = Regex.Match(compact, @"^(Running|Completed|Failed) ([a-z_]+)(.*)$", RegexOptions.Singleline);
            if (compact.StartsWith("Connected to ")) return "Connected to VEGAS";
            if (!match.Success) return compact;
            string name; if (!Names.TryGetValue(match.Groups[2].Value, out name)) return compact;
            string rest = match.Groups[3].Value.Trim().TrimEnd('.');
            switch (match.Groups[1].Value)
            {
                case "Running": return name + "…";
                case "Completed": return name + " done";
                default: return name + " failed" + (rest.StartsWith(":", StringComparison.Ordinal) ? rest : "");
            }
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing)
            {
                if (current == this) current = null;
                try { if (bridge != null && bridge.IsRunning) bridge.Stop(); } catch (Exception) { }
                timer.Stop(); timer.Dispose(); motion.Stop(); motion.Dispose(); hints.Dispose();
                if (mark != null) mark.Dispose(); if (appIcon != null) appIcon.Dispose();
            }
            base.Dispose(disposing);
        }
    }
}
