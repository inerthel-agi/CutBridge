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
using System.Windows.Forms;
using ScriptPortal.Vegas;

namespace CutBridge.VegasConnector
{
    // Look: an editor's console. Graphite panels separated by hairlines, a timecode readout, and a job track
    // that shows each command as a clip on a lane, the way the editor it serves shows footage.
    internal sealed class BridgeWindow : Form
    {
        // Pure OLED: true black, white, and grays. State is shown by shape (solid, hollow, hatched), never by hue.
        private static readonly Color Bg = Color.FromArgb(0, 0, 0);
        private static readonly Color Panel1 = Color.FromArgb(0, 0, 0);
        private static readonly Color Panel2 = Color.FromArgb(18, 18, 18);
        private static readonly Color Lane = Color.FromArgb(0, 0, 0);
        private static readonly Color Hair = Color.FromArgb(46, 46, 46);
        private static readonly Color Ink = Color.FromArgb(255, 255, 255);
        private static readonly Color Muted = Color.FromArgb(168, 168, 168);
        // Dim is for secondary text: at least 5:1 on black. Off is for disabled controls only.
        private static readonly Color Dim = Color.FromArgb(128, 128, 128);
        private static readonly Color Off = Color.FromArgb(84, 84, 84);
        private static readonly Color Mint = Ink, Amber = Ink, Red = Ink;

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
            internal bool Running, Busy;
            internal string Action;
            internal double Percent = -1;
            internal TimeSpan Elapsed;
            internal int Done, Failed, Sessions;
            internal string ProjectLine = "", ProjectName = "", ProjectDetail = "", Error = "";
            internal List<JobRecord> History = new List<JobRecord>();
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

        private static readonly string DisplayFace = Pick("Segoe UI Variable Display", "Segoe UI Semibold");
        private static readonly string TextFace = Pick("Segoe UI Variable Text", "Segoe UI");
        private static readonly string MonoFace = Pick("Cascadia Mono", "Consolas");
        private static readonly Font FTitle = new Font(DisplayFace, 15F, FontStyle.Bold);
        private static readonly Font FHero = new Font(DisplayFace, 27F, FontStyle.Bold);
        private static readonly Font FClock = new Font(MonoFace, 30F, FontStyle.Regular);
        private static readonly Font FBody = new Font(TextFace, 9.5F);
        private static readonly Font FBold = new Font(TextFace, 9.5F, FontStyle.Bold);
        private static readonly Font FSmall = new Font(TextFace, 8.5F);
        private static readonly Font FCaps = new Font(TextFace, 7.5F, FontStyle.Bold);
        private static readonly Font FMono = new Font(MonoFace, 8.5F);

        private readonly Bridge bridge;
        private readonly Vegas host;
        private TableLayoutPanel layoutRef;
        private string projectLine = "", projectName = "", projectDetail = "";
        private string startError = "";
        private static string homeError;
        private static BridgeWindow current;
        private static string lastReport = ""; private static DateTime lastReportAt = DateTime.MinValue;
        private bool dpiLogged;
        private string layoutNote;
        private DateTime nextProject = DateTime.MinValue;
        private readonly string home;
        private readonly bool preview;
        private readonly HeroPanel hero = new HeroPanel();
        private readonly JobTrack track = new JobTrack();
        private readonly SectionBar agentBar = new SectionBar("AGENTS"), logBar = new SectionBar("ACTIVITY");
        private readonly Chip errorsOnly = new Chip("Warnings and errors"), raw = new Chip("Raw");
        private readonly AgentList agents = new AgentList();
        private readonly Label emptyAgents = new Label();
        private LinkLabel folderLink;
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
            AutoScaleMode = AutoScaleMode.Font;
            ClientSize = new Size(780, 760);
            MinimumSize = new Size(720, 690);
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
            hero.Transport += delegate { Guard("start/stop", Transport); };
            errorsOnly.Toggled += delegate { Guard("filter", RebuildLog); };
            raw.Toggled += delegate { Guard("raw view", activity.Invalidate); };
            FormClosing += delegate(object sender, FormClosingEventArgs args)
            {
                try { if (bridge != null && bridge.IsBusy) { args.Cancel = true; Log("Wait for the current command to finish before closing."); } }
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
                Log("Preview only. No connection or editing command has been started."); motion.Start();
            }
            else timer.Start();
        }

        private void OnTimer()
        {
            if (IsDisposed) return;
            if (bridge != null) bridge.Tick();
            RefreshStatus();
            if (DateTime.UtcNow >= nextSessions) { RefreshSessions(); nextSessions = DateTime.UtcNow.AddSeconds(1); }
        }

        private void OnMotion() { hero.Phase++; track.Phase++; hero.Invalidate(); track.Invalidate(); }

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

        private static GraphicsPath Round(RectangleF r, float radius)
        {
            GraphicsPath path = new GraphicsPath(); float d = radius * 2;
            path.AddArc(r.X, r.Y, d, d, 180, 90); path.AddArc(r.Right - d, r.Y, d, d, 270, 90);
            path.AddArc(r.Right - d, r.Bottom - d, d, d, 0, 90); path.AddArc(r.X, r.Bottom - d, d, d, 90, 90);
            path.CloseFigure(); return path;
        }

        private static void Box(Graphics g, Rectangle r, Color fill, float radius)
        {
            g.SmoothingMode = SmoothingMode.AntiAlias;
            using (GraphicsPath path = Round(new RectangleF(r.X + 0.5F, r.Y + 0.5F, r.Width - 1, r.Height - 1), radius))
            using (SolidBrush brush = new SolidBrush(fill)) using (Pen pen = new Pen(Hair))
            { g.FillPath(brush, path); g.DrawPath(pen, path); }
        }

        private static void Draw(Graphics g, string text, Font font, Color color, Rectangle r, TextFormatFlags align)
        {
            TextRenderer.DrawText(g, text, font, r, color, align | TextFormatFlags.NoPrefix | TextFormatFlags.EndEllipsis | TextFormatFlags.NoPadding);
        }

        // Letter-spaced capitals: hair spaces between the letters give the small-caps label of editing software.
        private static string Track(string text) { return string.Join(" ", Array.ConvertAll(text.ToUpperInvariant().ToCharArray(), delegate(char c) { return c.ToString(); })); }

        private static void Dot(Graphics g, float x, float y, float size, Color color, bool halo)
        {
            g.SmoothingMode = SmoothingMode.AntiAlias;
            if (halo) using (SolidBrush glow = new SolidBrush(Color.FromArgb(46, color))) g.FillEllipse(glow, x - 4, y - 4, size + 8, size + 8);
            using (SolidBrush brush = new SolidBrush(color)) g.FillEllipse(brush, x, y, size, size);
        }

        private static Color LevelColor(int level) { return level == 3 ? Ink : level == 2 ? Muted : level == 1 ? Dim : Color.FromArgb(60, 60, 60); }

        private static string FriendlyAction(string action)
        {
            string name;
            return action != null && Names.TryGetValue(action, out name) ? name : "Working";
        }

        private static string Clock(TimeSpan span)
        {
            if (span < TimeSpan.Zero) span = TimeSpan.Zero;
            return span.TotalHours >= 1 ? string.Format("{0}:{1:00}:{2:00}", (int)span.TotalHours, span.Minutes, span.Seconds) : string.Format("{0:00}:{1:00}", span.Minutes, span.Seconds);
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
            protected sealed override void OnPaint(PaintEventArgs e)
            {
                try
                {
                    Render(e);
                    if (Focused && ShowFocusCues) ControlPaint.DrawFocusRectangle(e.Graphics, Rectangle.Inflate(ClientRectangle, -3, -3), Ink, Bg);
                }
                catch (Exception error) { BridgeWindow.Report("paint " + GetType().Name, error); }
            }
            protected override void OnGotFocus(EventArgs e) { Invalidate(); base.OnGotFocus(e); }
            protected override void OnLostFocus(EventArgs e) { Invalidate(); base.OnLostFocus(e); }
        }

        private sealed class HeroPanel : Surface
        {
            internal UiState State = new UiState();
            internal int Phase;
            internal event EventHandler Transport;
            private bool hover;
            internal HeroPanel() : base(true) { AccessibleRole = AccessibleRole.PushButton; AccessibleName = "Start CutBridge"; }
            internal bool CanTransport { get { return !(State.Running && State.Busy); } }
            protected override void OnKeyDown(KeyEventArgs e)
            {
                if ((e.KeyCode == Keys.Space || e.KeyCode == Keys.Return) && CanTransport && Transport != null) { e.Handled = true; Transport(this, EventArgs.Empty); }
                base.OnKeyDown(e);
            }

            private Rectangle Button { get { return new Rectangle(Width - 104, (Height - 64) / 2 - 8, 64, 64); } }

            protected override void OnMouseMove(MouseEventArgs e)
            {
                bool over = Button.Contains(e.Location) && !(State.Running && State.Busy);
                if (over != hover) { hover = over; Cursor = over ? Cursors.Hand : Cursors.Default; Invalidate(); }
                base.OnMouseMove(e);
            }
            protected override void OnMouseLeave(EventArgs e) { hover = false; Cursor = Cursors.Default; Invalidate(); base.OnMouseLeave(e); }
            protected override void OnMouseClick(MouseEventArgs e)
            {
                if (e.Button == MouseButtons.Left && Button.Contains(e.Location) && !(State.Running && State.Busy) && Transport != null) { Focus(); Transport(this, EventArgs.Empty); }
                base.OnMouseClick(e);
            }

            protected override void Render(PaintEventArgs e)
            {
                Graphics g = e.Graphics; g.Clear(Bg); g.SmoothingMode = SmoothingMode.AntiAlias;
                Rectangle r = ClientRectangle;
                Box(g, r, Panel1, 8);
                // Ruler ticks along the bottom edge, like a timeline.
                using (Pen tick = new Pen(Color.FromArgb(26, 255, 255, 255)))
                    for (int x = 14, n = 0; x < r.Width - 14; x += 10, n++) g.DrawLine(tick, x, r.Bottom - 2, x, r.Bottom - (n % 6 == 0 ? 11 : 6));
                UiState s = State;
                Color accent = !s.Running ? Dim : s.Busy ? Amber : Mint;
                string label = !s.Running ? "STOPPED" : s.Busy ? FriendlyAction(s.Action) : "CONNECTED";
                using (GraphicsPath edge = Round(new RectangleF(1, 16, 4, Height - 34), 2)) using (SolidBrush bar = new SolidBrush(Color.FromArgb(s.Running ? 230 : 90, accent))) g.FillPath(bar, edge);
                Dot(g, 28, 27, 8, accent, s.Running);
                Draw(g, Track(label), FCaps, accent, new Rectangle(46, 22, Width - 200, 18), TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
                if (s.Running && s.Busy)
                {
                    Draw(g, Clock(s.Elapsed), FClock, Ink, new Rectangle(26, 38, 240, 48), TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
                    Draw(g, s.Percent >= 0 ? Math.Round(s.Percent) + "% rendered" : "Working. Do not close this window.", FSmall, Muted,
                        new Rectangle(28, 88, Width - 200, 18), TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
                }
                else
                {
                    Draw(g, s.Running ? "Ready" : "Offline", FHero, s.Running ? Ink : Muted, new Rectangle(26, 36, 400, 46), TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
                    // A start failure replaces the generic hint: the cause is what the user needs to read.
                    if (!s.Running && s.Error.Length > 0)
                        Draw(g, s.Error, FSmall, Ink, new Rectangle(28, 84, Width - 200, 34), TextFormatFlags.Left | TextFormatFlags.Top | TextFormatFlags.WordBreak);
                    else
                        Draw(g, s.Running ? "Waiting for an agent. Nothing is running." : "Press start so agents can edit the open project.", FSmall, Muted,
                            new Rectangle(28, 84, Width - 200, 18), TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
                }
                if (s.ProjectLine.Length > 0 && !(s.Running && s.Busy) && !(!s.Running && s.Error.Length > 0)) // the error needs the room
                {
                    // The detail (size, fps, events) keeps its room; only the project name is shortened with an ellipsis.
                    string name = s.ProjectName.Length > 0 || s.ProjectDetail.Length > 0 ? s.ProjectName : s.ProjectLine, detail = s.ProjectDetail;
                    int room = Math.Max(40, Width - 200 - 24);
                    int detailWidth = detail.Length > 0 ? Math.Min(room - 40, TextRenderer.MeasureText(detail, FMono, new Size(int.MaxValue, 22), TextFormatFlags.NoPadding | TextFormatFlags.NoPrefix).Width) : 0;
                    int nameWidth = Math.Min(room - detailWidth, TextRenderer.MeasureText(name, FMono, new Size(int.MaxValue, 22), TextFormatFlags.NoPadding | TextFormatFlags.NoPrefix).Width);
                    Rectangle pill = new Rectangle(28, Height - 40, nameWidth + detailWidth + 24, 22);
                    using (GraphicsPath path = Round(new RectangleF(pill.X + 0.5F, pill.Y + 0.5F, pill.Width - 1, pill.Height - 1), 11))
                    {
                        using (SolidBrush fill = new SolidBrush(Color.FromArgb(120, Lane))) g.FillPath(fill, path);
                        using (Pen pen = new Pen(Hair)) g.DrawPath(pen, path);
                    }
                    Draw(g, name, FMono, Muted, new Rectangle(pill.X + 12, pill.Y, nameWidth, pill.Height), TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
                    if (detailWidth > 0) Draw(g, detail, FMono, Muted, new Rectangle(pill.X + 12 + nameWidth, pill.Y, detailWidth, pill.Height), TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
                }
                if (s.Running && s.Busy && s.Percent >= 0)
                {
                    Rectangle bar = new Rectangle(28, Height - 26, Width - 28 - 150, 4);
                    using (GraphicsPath path = Round(bar, 2)) using (SolidBrush brush = new SolidBrush(Hair)) g.FillPath(brush, path);
                    int fill = (int)Math.Round(bar.Width * Math.Min(100, s.Percent) / 100.0);
                    if (fill > 4) using (GraphicsPath path = Round(new Rectangle(bar.X, bar.Y, fill, bar.Height), 2)) using (SolidBrush brush = new SolidBrush(Amber)) g.FillPath(brush, path);
                }
                // Transport button: a play triangle to connect, a stop square to disconnect, a spinning arc while busy.
                Rectangle b = Button; bool disabled = s.Running && s.Busy;
                Color ring = disabled ? Muted : Ink;
                using (SolidBrush well = new SolidBrush(hover ? Ink : Bg)) g.FillEllipse(well, b);
                using (Pen pen = new Pen(ring, 2F))
                {
                    if (disabled) g.DrawArc(pen, b.X + 1, b.Y + 1, b.Width - 2, b.Height - 2, (Phase * 14) % 360, 110);
                    else g.DrawEllipse(pen, b.X + 1, b.Y + 1, b.Width - 2, b.Height - 2);
                }
                using (SolidBrush icon = new SolidBrush(hover ? Bg : disabled ? Off : ring))
                {
                    if (!s.Running) g.FillPolygon(icon, new PointF[] { new PointF(b.X + 25, b.Y + 20), new PointF(b.X + 25, b.Y + 44), new PointF(b.X + 46, b.Y + 32) });
                    else g.FillRectangle(icon, b.X + 22, b.Y + 22, 20, 20);
                }
                Draw(g, Track(!s.Running ? "Start" : disabled ? "Working" : "Stop"), FCaps, disabled ? Off : Muted, new Rectangle(b.X - 12, b.Bottom + 8, b.Width + 24, 16), TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter);
            }
        }

        // Recent jobs as clips on a lane, newest at the playhead on the right.
        private sealed class JobTrack : Surface
        {
            internal JobTrack() : base(false) { }
            internal UiState State = new UiState();
            internal int Phase;
            private const int Slot = 15, Gap = 3;
            internal ToolTip Hints;
            private int lastHover = -2;

            private Rectangle LaneRect { get { return new Rectangle(16, 42, Width - 32, Height - 42 - 16); } }
            private int Capacity { get { return Math.Max(1, (LaneRect.Width - 20) / (Slot + Gap)); } }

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
                int right = lane.Right - 12;
                int index = -1;
                for (int i = 0; i < total; i++)
                {
                    int x = right - (total - i) * (Slot + Gap) + Gap;
                    if (e.X >= x && e.X < x + Slot && e.Y >= lane.Y && e.Y <= lane.Bottom) index = i;
                }
                if (index != lastHover)
                {
                    lastHover = index;
                    string tip = "";
                    if (index >= 0 && index < list.Count)
                        tip = FriendlyAction(list[index].Action) + (list[index].Ok ? "  completed" : "  failed") + "  in  " + Math.Max(0.1, (list[index].Ended - list[index].Started).TotalSeconds).ToString("0.0", System.Globalization.CultureInfo.InvariantCulture) + " s";
                    else if (index == list.Count && State.Busy) tip = FriendlyAction(State.Action) + "  running";
                    if (Hints != null) Hints.SetToolTip(this, tip);
                }
            }

            protected override void Render(PaintEventArgs e)
            {
                Graphics g = e.Graphics; g.Clear(Bg); g.SmoothingMode = SmoothingMode.AntiAlias;
                Box(g, ClientRectangle, Panel1, 8);
                Draw(g, Track("Job track"), FCaps, Muted, new Rectangle(18, 14, 200, 18), TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
                Draw(g, State.Failed + " failed", FMono, State.Failed > 0 ? Red : Dim, new Rectangle(Width - 120, 14, 102, 18), TextFormatFlags.Right | TextFormatFlags.VerticalCenter);
                Draw(g, State.Done + " done", FMono, Mint, new Rectangle(Width - 240, 14, 112, 18), TextFormatFlags.Right | TextFormatFlags.VerticalCenter);

                Rectangle lane = LaneRect;
                using (GraphicsPath path = Round(lane, 5)) using (SolidBrush brush = new SolidBrush(Lane)) g.FillPath(brush, path);
                using (Pen tick = new Pen(Color.FromArgb(22, 255, 255, 255)))
                    for (int x = lane.X + 10; x < lane.Right - 6; x += 9) g.DrawLine(tick, x, lane.Y + 3, x, lane.Y + (((x - lane.X) / 9) % 5 == 0 ? 9 : 6));

                List<JobRecord> list = VisibleJobs(); bool running = State.Running && State.Busy;
                int total = list.Count + (running ? 1 : 0), right = lane.Right - 12, top = lane.Y + 14, height = lane.Height - 22;
                for (int i = 0; i < total; i++)
                {
                    int x = right - (total - i) * (Slot + Gap) + Gap;
                    Rectangle clip = new Rectangle(x, top, Slot, height);
                    bool live = running && i == total - 1;
                    using (GraphicsPath path = Round(clip, 3))
                    {
                        if (live)
                        {
                            using (SolidBrush body = new SolidBrush(Color.FromArgb(255, 52, 52, 52))) g.FillPath(body, path);
                            g.SetClip(path, CombineMode.Intersect);
                            using (Pen stripe = new Pen(Color.FromArgb(230, 255, 255, 255), 3F))
                                for (int s = -height; s < Slot + height; s += 9) g.DrawLine(stripe, clip.X + s + (Phase * 2) % 9, clip.Bottom, clip.X + s + height + (Phase * 2) % 9, clip.Y);
                            g.ResetClip();
                        }
                        else if (list[i].Ok)
                        {
                            using (SolidBrush body = new SolidBrush(Ink)) g.FillPath(body, path);
                        }
                        else
                        {
                            g.SetClip(path, CombineMode.Intersect);
                            using (Pen hatch = new Pen(Color.FromArgb(150, 255, 255, 255), 1F))
                                for (int s = -height; s < Slot + height; s += 5) g.DrawLine(hatch, clip.X + s, clip.Bottom, clip.X + s + height, clip.Y);
                            g.ResetClip();
                            using (Pen outline = new Pen(Ink, 1.6F)) g.DrawPath(outline, path);
                        }
                    }
                }
                if (total == 0) Draw(g, "No job yet. Commands from your agent appear here.", FSmall, Dim, new Rectangle(lane.X + 14, lane.Y + 12, lane.Width - 28, lane.Height - 20), TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
                // Playhead.
                using (Pen head = new Pen(Color.FromArgb(150, Ink), 1F)) g.DrawLine(head, lane.Right - 6, lane.Y + 2, lane.Right - 6, lane.Bottom - 2);
                using (SolidBrush cap = new SolidBrush(Ink)) g.FillPolygon(cap, new PointF[] { new PointF(lane.Right - 10, lane.Y), new PointF(lane.Right - 2, lane.Y), new PointF(lane.Right - 6, lane.Y + 6) });
            }
        }

        private sealed class SectionBar : Surface
        {
            internal string Title, RightText = "";
            internal Color RightColor = Mint;
            internal SectionBar(string title) : base(false) { Title = title; }
            protected override void Render(PaintEventArgs e)
            {
                e.Graphics.Clear(Bg);
                Draw(e.Graphics, Track(Title), FCaps, Muted, new Rectangle(4, 0, 200, Height - 4), TextFormatFlags.Left | TextFormatFlags.Bottom);
                if (RightText.Length > 0) Draw(e.Graphics, RightText, FSmall, RightColor, new Rectangle(Width - 260, 0, 256, Height - 4), TextFormatFlags.Right | TextFormatFlags.Bottom);
            }
            protected override void OnResize(EventArgs e)
            {
                int x = Width - 4;
                for (int i = Controls.Count - 1; i >= 0; i--) { Control c = Controls[i]; x -= c.Width; c.Location = new Point(x, Height - c.Height - 2); x -= 8; }
                base.OnResize(e);
            }
        }

        private sealed class Chip : Surface
        {
            internal bool Checked;
            internal event EventHandler Toggled;
            private readonly string caption; private bool hover;
            internal Chip(string text) : base(true)
            {
                caption = text; Size = new Size(TextRenderer.MeasureText(text, FSmall).Width + 22, 22); Cursor = Cursors.Hand;
                AccessibleRole = AccessibleRole.CheckButton; AccessibleName = text;
            }
            protected override void OnKeyDown(KeyEventArgs e)
            {
                if (e.KeyCode == Keys.Space || e.KeyCode == Keys.Return) { e.Handled = true; OnClick(EventArgs.Empty); }
                base.OnKeyDown(e);
            }
            protected override void OnMouseEnter(EventArgs e) { hover = true; Invalidate(); base.OnMouseEnter(e); }
            protected override void OnMouseLeave(EventArgs e) { hover = false; Invalidate(); base.OnMouseLeave(e); }
            protected override void OnClick(EventArgs e) { Checked = !Checked; Invalidate(); if (Toggled != null) Toggled(this, EventArgs.Empty); base.OnClick(e); }
            protected override void Render(PaintEventArgs e)
            {
                Graphics g = e.Graphics; g.Clear(Bg); g.SmoothingMode = SmoothingMode.AntiAlias;
                using (GraphicsPath path = Round(new RectangleF(0.5F, 0.5F, Width - 1, Height - 1), 11))
                {
                    using (SolidBrush fill = new SolidBrush(Checked ? Ink : hover ? Panel2 : Panel1)) g.FillPath(fill, path);
                    using (Pen pen = new Pen(Checked ? Ink : Hair)) g.DrawPath(pen, path);
                }
                Draw(g, caption, FSmall, Checked ? Bg : Muted, ClientRectangle, TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter);
            }
        }

        private sealed class AgentList : Surface
        {
            internal readonly List<AgentSession> Items = new List<AgentSession>();
            internal const int RowHeight = 52;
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
                Graphics g = e.Graphics; g.Clear(Bg); Box(g, ClientRectangle, Panel1, 8);
                g.SetClip(new Rectangle(1, 1, Width - 2, Height - 2));
                for (int i = 0; i < Items.Count; i++)
                {
                    Rectangle row = new Rectangle(1, 1 + i * RowHeight - offset, Width - 2, RowHeight);
                    if (row.Bottom < 0 || row.Top > Height) continue;
                    if (i == hover) using (SolidBrush brush = new SolidBrush(Panel2)) g.FillRectangle(brush, row);
                    DrawRow(g, Items[i], row, i < Items.Count - 1);
                }
            }
            private static void DrawRow(Graphics g, AgentSession s, Rectangle b, bool separator)
            {
                g.SmoothingMode = SmoothingMode.AntiAlias;
                Color accent = s.Online ? Ink : Dim;
                Rectangle avatar = new Rectangle(b.X + 16, b.Y + 11, 30, 30);
                using (SolidBrush fill = new SolidBrush(Color.FromArgb(34, accent))) g.FillEllipse(fill, avatar);
                using (Pen ring = new Pen(Color.FromArgb(120, accent))) g.DrawEllipse(ring, avatar.X, avatar.Y, avatar.Width - 1, avatar.Height - 1);
                string mark = SvgIcons.For(s.Client + " " + s.RawClient);
                // The client mark when it can be drawn; any parse or GDI+ failure falls back to the letter avatar.
                if (mark == null || !SvgIcons.Fill(g, mark, new RectangleF(avatar.X + 6, avatar.Y + 6, avatar.Width - 12, avatar.Height - 12), accent))
                    Draw(g, s.Client.Length > 0 ? s.Client.Substring(0, 1).ToUpperInvariant() : "?", FBold, accent, avatar, TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter);
                string model = s.ModelSource == "Not reported" ? "Model not reported" : s.Model + "  ·  " + (s.ModelSource == "Configured" ? "set in config" : "declared by the agent");
                Draw(g, s.Client + (s.Count > 1 ? "  ×" + s.Count : ""), FBold, Ink, new Rectangle(b.X + 58, b.Y + 9, b.Width - 250, 20), TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
                Draw(g, model, FSmall, Muted, new Rectangle(b.X + 58, b.Y + 29, b.Width - 250, 18), TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
                Draw(g, s.State, FSmall, accent, new Rectangle(b.Right - 180, b.Y + 11, 164, 18), TextFormatFlags.Right | TextFormatFlags.VerticalCenter);
                Draw(g, s.Activity, FMono, Dim, new Rectangle(b.Right - 180, b.Y + 29, 164, 18), TextFormatFlags.Right | TextFormatFlags.VerticalCenter);
                if (separator) using (Pen pen = new Pen(Hair)) g.DrawLine(pen, b.X + 58, b.Bottom - 1, b.Right - 16, b.Bottom - 1);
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
                int row = e.Y >= 0 && (e.Y + offset - 1) / RowHeight < Items.Count ? (e.Y + offset - 1) / RowHeight : -1;
                if (row != hover)
                {
                    hover = row; Invalidate();
                    if (Hints != null) Hints.SetToolTip(this, row >= 0 ? Items[row].Detail + "\nGrouped MCP sessions: " + Items[row].Count + "\nLast tool: " + Items[row].LastTool : "");
                }
            }
            protected override void OnMouseLeave(EventArgs e) { hover = -1; Invalidate(); base.OnMouseLeave(e); }
            internal void Reload(List<AgentSession> sessions) { Items.Clear(); Items.AddRange(sessions); Clamp(); hover = -1; Invalidate(); }
        }

        private sealed class Frame : System.Windows.Forms.Panel
        {
            internal Frame() { DoubleBuffered = true; ResizeRedraw = true; BackColor = Bg; }
            protected override void OnPaintBackground(PaintEventArgs e) { e.Graphics.Clear(Bg); BridgeWindow.Box(e.Graphics, ClientRectangle, Panel1, 8); }
        }

        // ---------- layout ----------

        private void BuildLayout()
        {
            hero.State = track.State = new UiState();
            track.Hints = hints; agents.Hints = hints;
            TableLayoutPanel layout = new TableLayoutPanel { Dock = DockStyle.Fill, Padding = new Padding(20, 14, 20, 10), ColumnCount = 1, RowCount = 8 };
            layoutRef = layout;
            layout.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
            foreach (int height in new int[] { 56, 160, 104, 36, 128, 36 }) layout.RowStyles.Add(new RowStyle(SizeType.Absolute, height));
            layout.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
            layout.RowStyles.Add(new RowStyle(SizeType.Absolute, 26));
            Controls.Add(layout);

            // Header: mark, wordmark, version.
            TableLayoutPanel head = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 3, RowCount = 1, Margin = Padding.Empty };
            head.RowStyles.Add(new RowStyle(SizeType.Percent, 100)); head.ColumnStyles.Add(new ColumnStyle(SizeType.Absolute, 50)); head.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100)); head.ColumnStyles.Add(new ColumnStyle(SizeType.Absolute, 230));
            PictureBox logo = new PictureBox { Dock = DockStyle.Fill, SizeMode = PictureBoxSizeMode.Zoom, Margin = new Padding(0, 6, 10, 8), TabStop = false };
            try
            {
              using (Stream resource = Assembly.GetExecutingAssembly().GetManifestResourceStream("CutBridge.Logo.png"))
              {
                if (resource != null)
                {
                    using (Image image = Image.FromStream(resource)) mark = new Bitmap(image);
                    // The brand mark is mint; the window is strictly black and white, so draw it as a white silhouette.
                    Bitmap white = new Bitmap(mark.Width, mark.Height);
                    using (Graphics g = Graphics.FromImage(white))
                    using (System.Drawing.Imaging.ImageAttributes attributes = new System.Drawing.Imaging.ImageAttributes())
                    {
                        attributes.SetColorMatrix(new System.Drawing.Imaging.ColorMatrix(new float[][] {
                            new float[] { 0, 0, 0, 0, 0 }, new float[] { 0, 0, 0, 0, 0 }, new float[] { 0, 0, 0, 0, 0 },
                            new float[] { 0, 0, 0, 1, 0 }, new float[] { 1, 1, 1, 0, 1 } }));
                        g.DrawImage(mark, new Rectangle(0, 0, white.Width, white.Height), 0, 0, mark.Width, mark.Height, GraphicsUnit.Pixel, attributes);
                    }
                    mark.Dispose(); mark = white;
                    logo.Image = mark;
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
            TableLayoutPanel words = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 1, RowCount = 2, Margin = Padding.Empty };
            words.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100)); words.RowStyles.Add(new RowStyle(SizeType.Absolute, 28)); words.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
            words.Controls.Add(new Label { Text = "CutBridge", Font = FTitle, ForeColor = Ink, Dock = DockStyle.Fill, TextAlign = ContentAlignment.BottomLeft, Margin = Padding.Empty }, 0, 0);
            words.Controls.Add(new Label { Text = Track("Agent link  ·  VEGAS Pro 23"), Font = FCaps, ForeColor = Dim, Dock = DockStyle.Fill, TextAlign = ContentAlignment.TopLeft, Margin = Padding.Empty, Padding = new Padding(1, 3, 0, 0) }, 0, 1);
            head.Controls.Add(logo, 0, 0); head.Controls.Add(words, 1, 0);
            head.Controls.Add(new Label { Text = "v" + Protocol.Version, Font = FMono, ForeColor = Dim, Dock = DockStyle.Fill, TextAlign = ContentAlignment.MiddleRight, Margin = Padding.Empty }, 2, 0);
            layout.Controls.Add(head, 0, 0);

            hero.Dock = DockStyle.Fill; hero.Margin = new Padding(0, 2, 0, 8); layout.Controls.Add(hero, 0, 1);
            track.Dock = DockStyle.Fill; track.Margin = new Padding(0, 0, 0, 2); layout.Controls.Add(track, 0, 2);

            agentBar.Dock = DockStyle.Fill; agentBar.Margin = Padding.Empty; layout.Controls.Add(agentBar, 0, 3);
            Frame agentFrame = new Frame { Dock = DockStyle.Fill, Margin = Padding.Empty };
            agents.Dock = DockStyle.Fill; agents.AccessibleName = "MCP sessions and reported models";
            emptyAgents.Text = "No agent connected yet. Register CutBridge in your MCP client, restart the client, then ask it to call cutbridge_status. The shared folder is shown below.";
            emptyAgents.ForeColor = Dim; emptyAgents.BackColor = Panel1; emptyAgents.TextAlign = ContentAlignment.MiddleCenter; emptyAgents.Dock = DockStyle.Fill;
            agentFrame.Controls.Add(agents); agentFrame.Controls.Add(emptyAgents); emptyAgents.BringToFront();
            layout.Controls.Add(agentFrame, 0, 4);

            logBar.Dock = DockStyle.Fill; logBar.Margin = Padding.Empty;
            logBar.Controls.Add(raw); logBar.Controls.Add(errorsOnly);
            layout.Controls.Add(logBar, 0, 5);
            Frame logFrame = new Frame { Dock = DockStyle.Fill, Padding = new Padding(1), Margin = Padding.Empty };
            activity.Dock = DockStyle.Fill; activity.BorderStyle = BorderStyle.None; activity.BackColor = Panel1; activity.ForeColor = Ink;
            activity.DrawMode = DrawMode.OwnerDrawFixed; activity.ItemHeight = 26; activity.IntegralHeight = false; activity.SelectionMode = SelectionMode.None;
            activity.AccessibleName = "Connector activity log"; activity.DrawItem += DrawLog;
            activity.DoubleClick += delegate
            {
                int index = activity.IndexFromPoint(activity.PointToClient(Cursor.Position));
                if (index >= 0) { try { LogEntry entry = (LogEntry)activity.Items[index]; Clipboard.SetText(entry.Time + "  " + entry.Raw); } catch (Exception) { } }
            };
            hints.SetToolTip(activity, "Double-click a line to copy it.");
            logFrame.Controls.Add(activity); layout.Controls.Add(logFrame, 0, 6);

            TableLayoutPanel foot = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 2, Margin = Padding.Empty };
            foot.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100)); foot.ColumnStyles.Add(new ColumnStyle(SizeType.Absolute, 110));
            Label path = new Label { Text = home.Length > 0 ? home : "(shared folder not configured)", Font = FMono, ForeColor = Dim, Dock = DockStyle.Fill, TextAlign = ContentAlignment.MiddleLeft, AutoEllipsis = true, Padding = new Padding(4, 0, 0, 0) };
            hints.SetToolTip(path, "Shared folder between the agent and VEGAS: " + home);
            LinkLabel folder = folderLink = new LinkLabel
            {
                Text = "Open folder", Font = FSmall, LinkColor = Ink, ActiveLinkColor = Muted, VisitedLinkColor = Ink, DisabledLinkColor = Off,
                LinkBehavior = LinkBehavior.HoverUnderline, Dock = DockStyle.Fill, TextAlign = ContentAlignment.MiddleRight, AccessibleName = "Open the shared folder"
            };
            folder.LinkClicked += delegate { OpenFolder(); };
            foot.Controls.Add(path, 0, 0); foot.Controls.Add(folder, 1, 0); layout.Controls.Add(foot, 0, 7);
        }

        protected override void OnHandleCreated(EventArgs args)
        {
            base.OnHandleCreated(args);
            try { int dark = 1, black = 0x000000, line = 0x2E2E2E, white = 0xFFFFFF; DwmSetWindowAttribute(Handle, 20, ref dark, 4); DwmSetWindowAttribute(Handle, 35, ref black, 4); DwmSetWindowAttribute(Handle, 34, ref line, 4); DwmSetWindowAttribute(Handle, 36, ref white, 4); SetWindowTheme(activity.Handle, "DarkMode_Explorer", null); }
            catch (Exception) { } // theming is cosmetic: an older Windows lacks these attributes
        }

        // ---------- keyboard ----------
        // VEGAS shows this window from its own message loop, which may never run the WinForms dialog-key
        // preprocessing (so Tab does nothing). Key messages still reach the focused control's WndProc, and every
        // control forwards them to ProcessKeyPreview on its parent chain, so Tab is handled here without relying on
        // ProcessDialogKey. The same code also runs when the standard dialog path is active (ProcessTabKey below).

        [DllImport("user32.dll")] private static extern IntPtr SendMessage(IntPtr window, int message, IntPtr wParam, IntPtr lParam);
        private const int WmKeyDown = 0x100, WmChangeUiState = 0x127;

        // Visual order, top to bottom, left to right.
        private Control[] FocusOrder() { return new Control[] { hero, agents, raw, errorsOnly, folderLink }; }

        private void MoveFocus(bool forward)
        {
            Control[] order = FocusOrder(); int count = order.Length, at = -1;
            for (int i = 0; i < count; i++) if (order[i] != null && order[i].Focused) at = i;
            for (int step = 1; step <= count; step++)
            {
                int index = at < 0 ? (forward ? step - 1 : count - step) : ((at + (forward ? step : -step)) % count + count) % count;
                Control target = order[index];
                if (target == null || !target.Visible || !target.Enabled) continue;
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
            Guard("keyboard focus", delegate { Activate(); ActiveControl = hero; });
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
            using (SolidBrush brush = new SolidBrush(Panel1)) g.FillRectangle(brush, b);
            // A marker bar at the left edge, like a clip colour label.
            using (SolidBrush marker = new SolidBrush(LevelColor(entry.Level))) g.FillRectangle(marker, b.X + 1, b.Y + 4, entry.Level == 3 ? 5 : 3, b.Height - 8);
            Draw(g, entry.Time, FMono, Dim, new Rectangle(b.X + 16, b.Y, 70, b.Height), TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
            Draw(g, raw.Checked ? entry.Raw : entry.Text, raw.Checked ? FMono : entry.Level == 3 ? FBold : FBody, entry.Level == 0 ? Muted : Ink,
                new Rectangle(b.X + 96, b.Y, b.Width - 108, b.Height), TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
        }

        // ---------- state ----------

        private UiState BuildState()
        {
            if (preview)
            {
                UiState sample = new UiState { Running = true, Busy = true, Action = "render", Percent = 62, Elapsed = TimeSpan.FromSeconds(41), Done = 128, Failed = 2, Sessions = openSessions, ProjectLine = "example-project  ·  1920×1080  ·  59.94 fps  ·  229 events", ProjectName = "example-project", ProjectDetail = "  ·  1920×1080  ·  59.94 fps  ·  229 events" };
                DateTime now = DateTime.UtcNow; string[] kinds = { "get_project", "add_clips", "set_event_speed", "set_event_motion", "add_effect", "set_transition", "set_audio", "add_clips", "edit_event", "save_project", "get_project", "add_effect", "render", "get_project", "set_audio" };
                for (int i = 0; i < kinds.Length; i++) sample.History.Add(new JobRecord { Action = kinds[i], Started = now.AddSeconds(-90 + i * 5), Ended = now.AddSeconds(-88 + i * 5), Ok = i != 6 && i != 11 });
                // CUTBRIDGE_PREVIEW_STATE=idle|stopped shows the other hero states in the design preview.
                string wanted = Environment.GetEnvironmentVariable("CUTBRIDGE_PREVIEW_STATE");
                if (wanted == "idle") { sample.Busy = false; sample.Percent = -1; }
                else if (wanted == "stopped") { sample.Running = false; sample.Busy = false; sample.Percent = -1; }
                return sample;
            }
            UiState state = new UiState { Sessions = openSessions, ProjectLine = projectLine, ProjectName = projectName, ProjectDetail = projectDetail, Error = startError };
            if (bridge == null) return state;
            state.Running = bridge.IsRunning; state.Busy = bridge.IsBusy; state.Action = bridge.CurrentAction;
            state.Percent = bridge.RenderPercent; state.Done = bridge.CompletedJobs; state.Failed = bridge.FailedJobs;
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
            if (bridge != null && bridge.IsBusy) return;
            if (bridge != null) bridge.Stop();
            RefreshStatus();
        }

        private void RefreshStatus()
        {
            RefreshProject();
            UiState state = BuildState();
            hero.State = state; track.State = state;
            hero.AccessibleName = state.Running ? (state.Busy ? "CutBridge is working" : "Stop CutBridge") : "Start CutBridge";
            if (!preview) { if (state.Busy && !motion.Enabled) motion.Start(); else if (!state.Busy && motion.Enabled) motion.Stop(); }
            hero.Invalidate(); track.Invalidate();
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
                string name = string.IsNullOrEmpty(project.FilePath) ? "Untitled project" : Path.GetFileNameWithoutExtension(project.FilePath);
                projectName = name;
                projectDetail = "  ·  " + project.Video.Width + "×" + project.Video.Height + "  ·  "
                    + project.Video.FrameRate.ToString("0.##", System.Globalization.CultureInfo.InvariantCulture) + " fps  ·  " + events + (events == 1 ? " event" : " events");
                projectLine = projectName + projectDetail;
            }
            catch (Exception) { projectLine = projectName = projectDetail = ""; }
        }

        internal void RefreshSessions()
        {
            // An empty home (not configured) must not be read as a relative folder.
            List<AgentSession> sessions = home.Length == 0 ? new List<AgentSession>() : AgentSessions.Group(AgentSessions.Read(home, DateTime.UtcNow));
            int connected = 0; StringBuilder signature = new StringBuilder();
            foreach (AgentSession session in sessions)
            {
                if (session.Online) connected += session.Count;
                signature.Append(session.Id).Append(session.Count).Append(session.Client).Append(session.Model).Append(session.ModelSource).Append(session.State).Append(session.Activity).Append(session.LastTool);
            }
            openSessions = connected;
            agentBar.RightText = (connected == 1 ? "1 open session" : connected + " open sessions") + (sessions.Count > 3 ? "  ·  " + (sessions.Count - 3) + " more, scroll" : ""); agentBar.RightColor = connected > 0 ? Mint : Dim; agentBar.Invalidate();
            emptyAgents.Visible = sessions.Count == 0;
            if (layoutRef != null) layoutRef.RowStyles[4].Height = sessions.Count == 0 ? 70 : Math.Min(3, sessions.Count) * AgentList.RowHeight + 4;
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
                foreach (LogEntry entry in entries) if (!errorsOnly.Checked || entry.Level >= 2) activity.Items.Add(entry);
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
            if (text.StartsWith("Running", StringComparison.Ordinal) || text.StartsWith("DPI probe", StringComparison.Ordinal)) return 0;
            return 2;
        }

        // Plain wording by default; the Raw chip shows the line as logged, job IDs included.
        private static string Summarize(string text)
        {
            string compact = Regex.Replace(text, @"\s*\([0-9a-f]{32}\)", "");
            Match match = Regex.Match(compact, @"^(Running|Completed|Failed) ([a-z_]+)(.*)$", RegexOptions.Singleline);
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
                timer.Stop(); timer.Dispose(); motion.Stop(); motion.Dispose(); hints.Dispose();
                if (mark != null) mark.Dispose(); if (appIcon != null) appIcon.Dispose();
            }
            base.Dispose(disposing);
        }
    }
}
