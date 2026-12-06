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
    // Look: a glass edit bay. Windows 11 Acrylic chrome over opaque graphite cards, Apple's dark system colours for
    // state, and the editor's own vocabulary: SMPTE timecode, a filmstrip job track, a transport button, a playhead.
    // Without transparency effects or in high contrast the chrome is painted opaque; nothing else changes.
    // State is never shown by hue alone: failed clips are hatched, the running one is striped.
    internal sealed class BridgeWindow : Form
    {
        // Values live in Theme (OutputRules.cs) so a test can check every text/background pair for contrast.
        private static Color Bg, Chrome, ChromeLow, CardTop, Card, Hover, Well, Hair, Spec, Ink, Muted, Faint;
        private static Color Blue, BlueText, Green, Orange, Red, RedText;
        private static bool contrastMode;

        private static Color Rgb(int rgb) { return Color.FromArgb(unchecked((int)0xFF000000) | rgb); }

        private static void Palette(bool highContrast)
        {
            contrastMode = highContrast;
            if (highContrast)
            {
                // The user's own high-contrast colours: no gradient, no glass, no translucent layer.
                Bg = Chrome = ChromeLow = CardTop = Card = Hover = Well = SystemColors.Window;
                Hair = Ink = Muted = Faint = Green = Orange = Red = RedText = SystemColors.WindowText;
                Blue = SystemColors.Highlight; BlueText = SystemColors.HotTrack; Spec = Color.Transparent;
                return;
            }
            Bg = Rgb(Theme.Base); Chrome = Rgb(Theme.Chrome); ChromeLow = Rgb(Theme.ChromeLow); CardTop = Rgb(Theme.CardTop);
            Card = Rgb(Theme.Card); Hover = Rgb(Theme.Hover); Well = Rgb(Theme.Well); Hair = Rgb(Theme.Hair);
            Ink = Rgb(Theme.Ink); Muted = Rgb(Theme.Muted); Faint = Rgb(Theme.Faint); Blue = Rgb(Theme.Blue);
            BlueText = Rgb(Theme.BlueText); Green = Rgb(Theme.Green); Orange = Rgb(Theme.Orange); Red = Rgb(Theme.Red);
            RedText = Rgb(Theme.RedText); Spec = Color.FromArgb(26, 255, 255, 255);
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
            internal bool Running, Busy, Awaiting;
            internal string Action;
            internal double Percent = -1;
            internal TimeSpan Elapsed;
            internal int Done, Failed, Declined, Sessions;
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
        private static Font FTitle, FHero, FClock, FBody, FBold, FSmall, FCaps, FMono;

        // Painted metrics are written at 96 DPI and scaled with S(); fonts are in points and follow the DPI themselves.
        private static float scale = 1F;
        private static int S(int px) { return (int)Math.Round(px * scale); }

        private static void MakeFonts(float factor)
        {
            FTitle = new Font(DisplayFace, 15F * factor, FontStyle.Bold); FHero = new Font(DisplayFace, 27F * factor, FontStyle.Bold);
            FClock = new Font(MonoFace, 28F * factor, FontStyle.Regular); FBody = new Font(TextFace, 9.5F * factor);
            FBold = new Font(TextFace, 9.5F * factor, FontStyle.Bold); FSmall = new Font(TextFace, 8.5F * factor);
            FCaps = new Font(TextFace, 7.5F * factor, FontStyle.Bold); FMono = new Font(MonoFace, 8.5F * factor);
        }

        static BridgeWindow()
        {
            try { using (Graphics screen = Graphics.FromHwnd(IntPtr.Zero)) scale = Math.Max(1F, screen.DpiX / 96F); } catch (Exception) { }
            Palette(SystemInformation.HighContrast); MakeFonts(1F);
        }

        // Design preview only: a 96-DPI preview process imitates a scaled display, and the opaque and high-contrast looks.
        internal static int PreviewLook = 0; // 0 follows Windows, 1 forces the opaque header, 2 forces the glass path
        internal static void PreviewScale(float factor) { scale = factor; MakeFonts(factor); }
        internal static void PreviewContrast() { Palette(true); }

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
        private readonly HeaderBar header = new HeaderBar();
        private readonly HeroPanel hero = new HeroPanel();
        private readonly JobTrack track = new JobTrack();
        private readonly SectionBar agentBar = new SectionBar("AGENTS"), logBar = new SectionBar("ACTIVITY"), exportBar = new SectionBar("EXPORT");
        private readonly Chip errorsOnly = new Chip("Warnings and errors"), raw = new Chip("Raw");
        private readonly Chip autoExport = new Chip("Auto export"), preferGpu = new Chip("GPU"), preferCpu = new Chip("CPU");
        private readonly Chip keepMedia = new Chip("Keep media open", true);
        // Frame generation the user wants agents to apply to finished renders (needs RIFE): one choice of Off, 2x, 3x, 4x, 6x.
        private readonly SectionBar rateBar = new SectionBar("FRAME RATE");
        private readonly Chip rateOff = new Chip("Off"), rate2 = new Chip("2×"), rate3 = new Chip("3×"), rate4 = new Chip("4×"), rate6 = new Chip("6×");
        private bool? shownCloseMedia = false;
        private bool? shownKeepMedia;
        private readonly ApprovalCard approval = new ApprovalCard();
        private Dictionary<string, object> shownApproval;
        private readonly AgentList agents = new AgentList();
        private readonly Label emptyAgents = new Label();
        private LinkLabel folderLink;
        private Label footPath;
        private string shownMismatch;
        private bool animate = AnimationsEnabled();
        private bool? glassState;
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
            ClientSize = new Size(Math.Min(S(780), area.Width - S(40)), Math.Min(S(780), area.Height - S(80)));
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
            hero.Transport += delegate { Guard("start/stop", Transport); };
            errorsOnly.Toggled += delegate { Guard("filter", RebuildLog); };
            raw.Toggled += delegate { Guard("raw view", activity.Invalidate); };
            autoExport.Toggled += delegate { Guard("auto export", delegate { if (bridge != null) bridge.AutoExport = autoExport.Checked; ShowExportSettings(); }); };
            preferGpu.Toggled += delegate { Guard("encoder", delegate { if (bridge != null) bridge.EncoderPreference = "gpu"; ShowExportSettings(); }); };
            preferCpu.Toggled += delegate { Guard("encoder", delegate { if (bridge != null) bridge.EncoderPreference = "cpu"; ShowExportSettings(); }); };
            rateOff.Toggled += delegate { SetRate(0); }; rate2.Toggled += delegate { SetRate(2); }; rate3.Toggled += delegate { SetRate(3); };
            rate4.Toggled += delegate { SetRate(4); }; rate6.Toggled += delegate { SetRate(6); };
            keepMedia.Toggled += delegate { Guard("keep media open", delegate { if (bridge != null) bridge.KeepMediaAlwaysOpen = keepMedia.Checked; shownKeepMedia = null; RefreshMediaWarning(); }); };
            approval.Export.Pressed += delegate { Guard("approve render", delegate { if (bridge != null) bridge.Decide(true); }); };
            approval.Refuse.Pressed += delegate { Guard("refuse render", delegate { if (bridge != null) bridge.Decide(false); }); };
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

        // A card: a frosted graphite fill (lighter at the top, like light falling on glass), a hairline edge and a
        // specular highlight along the top edge. High contrast keeps only the fill and the edge.
        private static void Frost(Graphics g, Rectangle r, float radius, Color top, Color bottom)
        {
            g.SmoothingMode = SmoothingMode.AntiAlias;
            RectangleF box = new RectangleF(r.X + 0.5F, r.Y + 0.5F, r.Width - 1, r.Height - 1);
            using (GraphicsPath path = Round(box, radius))
            {
                using (LinearGradientBrush fill = new LinearGradientBrush(new RectangleF(box.X, box.Y - 1, box.Width, box.Height + 2), top, bottom, 90F)) g.FillPath(fill, path);
                using (Pen edge = new Pen(contrastMode ? Hair : Color.FromArgb(190, Hair))) g.DrawPath(edge, path);
            }
            if (contrastMode) return;
            float inset = Math.Min(radius * 1.3F, box.Height / 2F);
            using (Pen spec = new Pen(Spec)) g.DrawLine(spec, box.X + inset, box.Y + 1, box.Right - inset, box.Y + 1);
        }

        // A negative radius draws a circle (the transport button).
        private static void FocusRing(Graphics g, RectangleF r, float radius)
        {
            g.SmoothingMode = SmoothingMode.AntiAlias;
            using (Pen ring = new Pen(Blue, 2F))
            {
                if (radius < 0) { g.DrawEllipse(ring, r); return; }
                using (GraphicsPath path = Round(r, radius)) g.DrawPath(ring, path);
            }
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

        // Clip-colour labels, as in an editor's bin: green done, orange warning, red failed, grey information.
        private static Color LevelColor(int level) { return level == 3 ? Red : level == 2 ? Orange : level == 1 ? Green : Faint; }

        private static string FriendlyAction(string action)
        {
            string name;
            return action != null && Names.TryGetValue(action, out name) ? name : "Working";
        }

        // Elapsed job time as SMPTE timecode HH:MM:SS:FF at 30 frames per second, the readout of an edit bay.
        private static string Clock(TimeSpan span)
        {
            if (span < TimeSpan.Zero) span = TimeSpan.Zero;
            return string.Format("{0:00}:{1:00}:{2:00}:{3:00}", Math.Min(99, (int)span.TotalHours), span.Minutes, span.Seconds, span.Milliseconds * 30 / 1000);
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
            // Where the focus ring goes: the whole card by default, the actual button for the hero.
            protected virtual RectangleF FocusBounds { get { return new RectangleF(1.5F, 1.5F, Width - 3, Height - 3); } }
            protected virtual float FocusRadius { get { return S(12); } }
            protected sealed override void OnPaint(PaintEventArgs e)
            {
                try
                {
                    Render(e);
                    if (Focused && ShowFocusCues) FocusRing(e.Graphics, FocusBounds, FocusRadius);
                }
                catch (Exception error) { BridgeWindow.Report("paint " + GetType().Name, error); }
            }
            protected override void OnGotFocus(EventArgs e) { Invalidate(); base.OnGotFocus(e); }
            protected override void OnLostFocus(EventArgs e) { Invalidate(); base.OnLostFocus(e); }
        }

        // Window chrome. On the glass it is cleared to transparent so the Acrylic backdrop shows through, and everything
        // on it is drawn with GDI+ antialiasing, which writes alpha (GDI and ClearType text would not). Opaque, it is a
        // graphite toolbar continuing the title bar.
        private sealed class HeaderBar : Surface
        {
            internal bool Glass;
            internal Image Mark;
            internal HeaderBar() : base(false) { }
            protected override void Render(PaintEventArgs e)
            {
                Graphics g = e.Graphics; Rectangle r = ClientRectangle;
                if (Glass) g.Clear(Color.Transparent);
                else using (LinearGradientBrush fill = new LinearGradientBrush(new Rectangle(0, -1, Math.Max(1, r.Width), r.Height + 2), Chrome, ChromeLow, 90F)) g.FillRectangle(fill, r);
                g.SmoothingMode = SmoothingMode.AntiAlias; g.TextRenderingHint = TextRenderingHint.AntiAliasGridFit;
                int size = S(34), x = S(20), words = x + size + S(12);
                if (Mark != null) { g.InterpolationMode = InterpolationMode.HighQualityBicubic; g.DrawImage(Mark, new Rectangle(x, (r.Height - size) / 2, size, size)); }
                using (StringFormat bottom = new StringFormat(StringFormatFlags.NoWrap) { LineAlignment = StringAlignment.Far, Trimming = StringTrimming.EllipsisCharacter })
                using (StringFormat top = new StringFormat(StringFormatFlags.NoWrap) { LineAlignment = StringAlignment.Near, Trimming = StringTrimming.EllipsisCharacter })
                using (StringFormat center = new StringFormat(StringFormatFlags.NoWrap) { Alignment = StringAlignment.Center, LineAlignment = StringAlignment.Center })
                using (SolidBrush ink = new SolidBrush(Ink)) using (SolidBrush muted = new SolidBrush(Muted))
                {
                    g.DrawString("CutBridge", FTitle, ink, new RectangleF(words, 0, r.Width - words - S(110), r.Height / 2 + S(3)), bottom);
                    g.DrawString(Track("Agent link  ·  VEGAS Pro 23"), FCaps, muted, new RectangleF(words + 1, r.Height / 2 + S(4), r.Width - words - S(110), r.Height / 2), top);
                    // Version in a hairline capsule, like a timecode badge.
                    string version = "v" + Protocol.Version;
                    SizeF text = g.MeasureString(version, FMono);
                    RectangleF badge = new RectangleF(r.Width - S(20) - text.Width - S(16), (r.Height - S(22)) / 2F, text.Width + S(16), S(22));
                    using (GraphicsPath path = Round(badge, badge.Height)) using (Pen edge = new Pen(Color.FromArgb(contrastMode ? 255 : 120, Muted))) g.DrawPath(edge, path);
                    g.DrawString(version, FMono, muted, badge, center);
                }
                // Specular edge where the glass meets the content: a light line over a dark one.
                using (Pen light = new Pen(contrastMode ? Hair : Spec)) g.DrawLine(light, 0, r.Height - 2, r.Width, r.Height - 2);
                using (Pen dark = new Pen(contrastMode ? Hair : Color.FromArgb(110, 0, 0, 0))) g.DrawLine(dark, 0, r.Height - 1, r.Width, r.Height - 1);
            }
        }

        private sealed class HeroPanel : Surface
        {
            internal UiState State = new UiState();
            internal int Phase;
            internal event EventHandler Transport;
            private bool hover;
            internal HeroPanel() : base(true) { AccessibleRole = AccessibleRole.PushButton; AccessibleName = "Start CutBridge"; }
            internal bool CanTransport { get { return OutputRules.CanStopConnector(State.Running, State.Busy, State.Awaiting); } }
            protected override void OnKeyDown(KeyEventArgs e)
            {
                if ((e.KeyCode == Keys.Space || e.KeyCode == Keys.Return) && CanTransport && Transport != null) { e.Handled = true; Transport(this, EventArgs.Empty); }
                base.OnKeyDown(e);
            }

            private Rectangle Button { get { int d = S(64); return new Rectangle(Width - S(44) - d, (Height - d) / 2 - S(8), d, d); } }
            protected override RectangleF FocusBounds { get { Rectangle b = Button; return new RectangleF(b.X - S(5), b.Y - S(5), b.Width + S(10), b.Height + S(10)); } }
            protected override float FocusRadius { get { return -1; } }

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

            protected override void Render(PaintEventArgs e)
            {
                Graphics g = e.Graphics; g.Clear(Bg); g.SmoothingMode = SmoothingMode.AntiAlias;
                Rectangle r = ClientRectangle;
                Frost(g, r, S(12), CardTop, Card);
                // Ruler ticks along the bottom edge, like a timeline.
                using (Pen tick = new Pen(contrastMode ? Hair : Color.FromArgb(34, 255, 255, 255)))
                    for (int x = S(18), n = 0; x < r.Width - S(18); x += S(10), n++) g.DrawLine(tick, x, r.Bottom - S(3), x, r.Bottom - S(n % 6 == 0 ? 12 : 7));
                UiState s = State; bool busy = s.Running && s.Busy;
                Rectangle b = Button;
                int left = S(26), room = b.X - S(28) - left;
                Color mark = !s.Running ? Faint : s.Awaiting ? Orange : busy ? Blue : Green;
                // The state colour glows softly from the top-left corner, like light behind frosted glass.
                if (s.Running && !contrastMode && r.Width > 2 && r.Height > 2)
                    using (GraphicsPath card = Round(new RectangleF(1, 1, r.Width - 2, r.Height - 2), S(12)))
                    using (GraphicsPath glow = new GraphicsPath())
                    {
                        glow.AddEllipse(-r.Width * 0.35F, -r.Height * 1.1F, r.Width * 1.1F, r.Height * 2.0F);
                        using (PathGradientBrush light = new PathGradientBrush(glow) { CenterColor = Color.FromArgb(34, mark), SurroundColors = new Color[] { Color.FromArgb(0, mark) } })
                        { g.SetClip(card); g.FillPath(light, glow); g.ResetClip(); }
                    }
                string label = !s.Running ? "STOPPED" : s.Awaiting ? "Render waiting for you" : busy ? FriendlyAction(s.Action) : "CONNECTED";
                Dot(g, left + 1, S(23), S(8), mark, s.Running);
                Draw(g, Track(label), FCaps, !s.Running ? Muted : s.Awaiting ? Orange : busy ? BlueText : Green, new Rectangle(left + S(18), S(18), room - S(18), S(18)), TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
                if (busy)
                {
                    Draw(g, Clock(s.Elapsed), FClock, Ink, new Rectangle(left - S(3), S(40), room, S(50)), TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
                    Draw(g, s.Awaiting ? "Nothing is rendered until you choose Export below." : s.Percent >= 0 ? Math.Round(s.Percent) + "% rendered" : "Working. Do not close this window.", FSmall, Muted,
                        new Rectangle(left, S(92), room, S(18)), TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
                }
                else
                {
                    Draw(g, s.Running ? "Ready" : "Offline", FHero, s.Running ? Ink : Muted, new Rectangle(left - S(2), S(38), room, S(48)), TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
                    // A start failure replaces the generic hint: the cause is what the user needs to read.
                    if (!s.Running && s.Error.Length > 0)
                        Draw(g, s.Error, FSmall, Ink, new Rectangle(left, S(86), room, S(36)), TextFormatFlags.Left | TextFormatFlags.Top | TextFormatFlags.WordBreak);
                    else
                        Draw(g, s.Running ? "Waiting for an agent. Nothing is running." : "Press start so agents can edit the open project.", FSmall, Muted,
                            new Rectangle(left, S(86), room, S(18)), TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
                }
                if (s.ProjectLine.Length > 0 && !busy && !(!s.Running && s.Error.Length > 0)) // the error needs the room
                {
                    // The detail (size, fps, events) keeps its room; only the project name is shortened with an ellipsis.
                    string name = s.ProjectName.Length > 0 || s.ProjectDetail.Length > 0 ? s.ProjectName : s.ProjectLine, detail = s.ProjectDetail;
                    int space = Math.Max(S(40), room - S(24));
                    int detailWidth = detail.Length > 0 ? Math.Min(space - S(40), TextRenderer.MeasureText(detail, FMono, new Size(int.MaxValue, S(22)), TextFormatFlags.NoPadding | TextFormatFlags.NoPrefix).Width) : 0;
                    int nameWidth = Math.Min(space - detailWidth, TextRenderer.MeasureText(name, FMono, new Size(int.MaxValue, S(22)), TextFormatFlags.NoPadding | TextFormatFlags.NoPrefix).Width);
                    Rectangle pill = new Rectangle(left, Height - S(46), nameWidth + detailWidth + S(24), S(24));
                    using (GraphicsPath path = Round(new RectangleF(pill.X + 0.5F, pill.Y + 0.5F, pill.Width - 1, pill.Height - 1), pill.Height))
                    {
                        using (SolidBrush fill = new SolidBrush(Well)) g.FillPath(fill, path);
                        using (Pen pen = new Pen(Hair)) g.DrawPath(pen, path);
                    }
                    Draw(g, name, FMono, Ink, new Rectangle(pill.X + S(12), pill.Y, nameWidth, pill.Height), TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
                    if (detailWidth > 0) Draw(g, detail, FMono, Muted, new Rectangle(pill.X + S(12) + nameWidth, pill.Y, detailWidth, pill.Height), TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
                }
                if (busy && s.Percent >= 0)
                {
                    Rectangle bar = new Rectangle(left, Height - S(34), room, S(4));
                    using (GraphicsPath path = Round(bar, S(2))) using (SolidBrush brush = new SolidBrush(Well)) g.FillPath(brush, path);
                    int fill = (int)Math.Round(bar.Width * Math.Min(100, s.Percent) / 100.0);
                    if (fill > S(4)) using (GraphicsPath path = Round(new Rectangle(bar.X, bar.Y, fill, bar.Height), S(2))) using (SolidBrush brush = new SolidBrush(Blue)) g.FillPath(brush, path);
                }
                // Transport button: play to connect, stop to disconnect, a spinning arc while a command executes.
                bool disabled = !CanTransport;
                using (SolidBrush well = new SolidBrush(hover ? Ink : Well)) g.FillEllipse(well, b);
                using (Pen pen = new Pen(disabled ? Hair : s.Running ? Green : Ink, S(2)))
                    g.DrawEllipse(pen, b.X + S(1), b.Y + S(1), b.Width - S(2), b.Height - S(2));
                if (disabled) using (Pen arc = new Pen(Blue, S(2))) g.DrawArc(arc, b.X + S(1), b.Y + S(1), b.Width - S(2), b.Height - S(2), (Phase * 14) % 360, 110);
                using (SolidBrush icon = new SolidBrush(hover ? Bg : disabled ? Faint : Ink))
                {
                    if (!s.Running) g.FillPolygon(icon, new PointF[] { new PointF(b.X + S(26), b.Y + S(20)), new PointF(b.X + S(26), b.Y + S(44)), new PointF(b.X + S(46), b.Y + S(32)) });
                    else using (GraphicsPath stop = Round(new RectangleF(b.X + S(22), b.Y + S(22), S(20), S(20)), S(4))) g.FillPath(icon, stop);
                }
                Draw(g, Track(!s.Running ? "Start" : disabled ? "Working" : "Stop"), FCaps, Muted, new Rectangle(b.X - S(16), b.Bottom + S(9), b.Width + S(32), S(16)), TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter);
            }
        }

        // Recent jobs as clips on a strip of film, newest at the playhead on the right.
        private sealed class JobTrack : Surface
        {
            internal JobTrack() : base(false) { }
            internal UiState State = new UiState();
            internal int Phase;
            internal ToolTip Hints;
            private int lastHover = -2;
            private static int Slot { get { return S(15); } }
            private static int Gap { get { return S(3); } }

            private Rectangle LaneRect { get { return new Rectangle(S(16), S(40), Width - S(32), Height - S(40) - S(14)); } }
            private int Capacity { get { return Math.Max(1, (LaneRect.Width - S(30)) / (Slot + Gap)); } }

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
                int right = lane.Right - S(14);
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
                        tip = FriendlyAction(list[index].Action) + (list[index].Ok ? "  completed" : list[index].Declined != null ? "  declined (" + DeclinedWords(list[index].Declined) + ")" : "  failed") + "  in  " + Math.Max(0.1, (list[index].Ended - list[index].Started).TotalSeconds).ToString("0.0", System.Globalization.CultureInfo.InvariantCulture) + " s";
                    else if (index == list.Count && State.Busy) tip = FriendlyAction(State.Action) + "  running";
                    if (Hints != null) Hints.SetToolTip(this, tip);
                }
            }

            protected override void Render(PaintEventArgs e)
            {
                Graphics g = e.Graphics; g.Clear(Bg); g.SmoothingMode = SmoothingMode.AntiAlias;
                Frost(g, ClientRectangle, S(12), CardTop, Card);
                Draw(g, Track("Job track"), FCaps, Muted, new Rectangle(S(20), S(12), S(200), S(18)), TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
                // Counts with a colour dot each, right to left: failed, declined, done. The number reads without the colour.
                const TextFormatFlags measure = TextFormatFlags.NoPadding | TextFormatFlags.NoPrefix;
                int right = Width - S(20);
                foreach (object[] count in new object[][] {
                    new object[] { State.Failed + " failed", State.Failed > 0 ? RedText : Muted, State.Failed > 0 ? Red : Faint },
                    new object[] { State.Declined + " declined", State.Declined > 0 ? Orange : Muted, State.Declined > 0 ? Orange : Faint },
                    new object[] { State.Done + " done", Ink, Green } })
                {
                    string text = (string)count[0];
                    int width = TextRenderer.MeasureText(text, FMono, new Size(int.MaxValue, S(18)), measure).Width;
                    Draw(g, text, FMono, (Color)count[1], new Rectangle(right - width, S(12), width, S(18)), TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
                    Dot(g, right - width - S(13), S(17), S(7), (Color)count[2], false);
                    right -= width + S(30);
                }

                Rectangle lane = LaneRect;
                using (GraphicsPath path = Round(lane, S(8))) using (SolidBrush brush = new SolidBrush(Well)) g.FillPath(brush, path);
                // Sprocket holes along both edges: the lane is a strip of film.
                using (SolidBrush hole = new SolidBrush(contrastMode ? Hair : CardTop))
                    for (int x = lane.X + S(10); x + S(6) < lane.Right - S(8); x += S(12))
                    {
                        using (GraphicsPath p = Round(new RectangleF(x, lane.Y + S(4), S(6), S(4)), S(1))) g.FillPath(hole, p);
                        using (GraphicsPath p = Round(new RectangleF(x, lane.Bottom - S(8), S(6), S(4)), S(1))) g.FillPath(hole, p);
                    }

                List<JobRecord> list = VisibleJobs(); bool running = State.Running && State.Busy;
                int total = list.Count + (running ? 1 : 0), end = lane.Right - S(14), top = lane.Y + S(12), height = lane.Height - S(24);
                for (int i = 0; i < total; i++)
                {
                    int x = end - (total - i) * (Slot + Gap) + Gap;
                    Rectangle clip = new Rectangle(x, top, Slot, height);
                    bool live = running && i == total - 1;
                    using (GraphicsPath path = Round(clip, S(3)))
                    {
                        if (live)
                        {
                            using (SolidBrush body = new SolidBrush(State.Awaiting ? Orange : Blue)) g.FillPath(body, path);
                            g.SetClip(path, CombineMode.Intersect);
                            using (Pen stripe = new Pen(contrastMode ? SystemColors.Window : Color.FromArgb(90, 255, 255, 255), S(3)))
                                for (int s = -height; s < Slot + height; s += S(9)) g.DrawLine(stripe, clip.X + s + (Phase * 2) % S(9), clip.Bottom, clip.X + s + height + (Phase * 2) % S(9), clip.Y);
                            g.ResetClip();
                        }
                        else if (list[i].Ok)
                        {
                            using (SolidBrush body = new SolidBrush(Green)) g.FillPath(body, path);
                        }
                        else if (list[i].Declined != null)
                        {
                            // Declined: a hollow clip with a dash, so it differs from a hatched failure by shape, not only by colour.
                            using (Pen outline = new Pen(Orange, 1.6F)) g.DrawPath(outline, path);
                            using (Pen dash = new Pen(Orange, S(2))) g.DrawLine(dash, clip.X + S(4), clip.Y + clip.Height / 2F, clip.Right - S(4), clip.Y + clip.Height / 2F);
                        }
                        else
                        {
                            using (SolidBrush body = new SolidBrush(contrastMode ? Well : Color.FromArgb(60, Red))) g.FillPath(body, path);
                            g.SetClip(path, CombineMode.Intersect);
                            using (Pen hatch = new Pen(Red, 1F))
                                for (int s = -height; s < Slot + height; s += S(5)) g.DrawLine(hatch, clip.X + s, clip.Bottom, clip.X + s + height, clip.Y);
                            g.ResetClip();
                            using (Pen outline = new Pen(Red, 1.6F)) g.DrawPath(outline, path);
                        }
                    }
                }
                if (total == 0) Draw(g, "No job yet. Commands from your agent appear here.", FSmall, Muted, new Rectangle(lane.X + S(14), lane.Y + S(12), lane.Width - S(28), lane.Height - S(24)), TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
                // Playhead with its triangular head.
                int head = lane.Right - S(7);
                using (Pen line = new Pen(Ink, 1F)) g.DrawLine(line, head, lane.Y + S(2), head, lane.Bottom - S(2));
                using (SolidBrush cap = new SolidBrush(Ink)) g.FillPolygon(cap, new PointF[] { new PointF(head - S(5), lane.Y - S(1)), new PointF(head + S(5), lane.Y - S(1)), new PointF(head, lane.Y + S(6)) });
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

        private sealed class SectionBar : Surface
        {
            internal string Title, RightText = "", Note = "";
            internal Color RightColor = Muted, NoteColor = Muted;
            internal void Relayout() { OnResize(EventArgs.Empty); Invalidate(); }
            internal SectionBar(string title) : base(false) { Title = title; }
            protected override void Render(PaintEventArgs e)
            {
                e.Graphics.Clear(Bg);
                Draw(e.Graphics, Track(Title), FCaps, Muted, new Rectangle(S(4), 0, S(200), Height - S(6)), TextFormatFlags.Left | TextFormatFlags.Bottom);
                if (Note.Length > 0)
                {
                    // A short state line after the title, up to the first control on the right.
                    int x = S(4) + TextRenderer.MeasureText(Track(Title), FCaps, new Size(int.MaxValue, Height), TextFormatFlags.NoPadding | TextFormatFlags.NoPrefix).Width + S(14);
                    int right = Width;
                    foreach (Control c in Controls) right = Math.Min(right, c.Left);
                    Draw(e.Graphics, Note, FSmall, NoteColor, new Rectangle(x, 0, Math.Max(0, right - x - S(10)), Height - S(6)), TextFormatFlags.Left | TextFormatFlags.Bottom);
                }
                if (RightText.Length > 0) Draw(e.Graphics, RightText, FSmall, RightColor, new Rectangle(Width - S(264), 0, S(260), Height - S(6)), TextFormatFlags.Right | TextFormatFlags.Bottom);
            }
            protected override void OnResize(EventArgs e)
            {
                int x = Width - S(2);
                for (int i = Controls.Count - 1; i >= 0; i--) { Control c = Controls[i]; x -= c.Width; c.Location = new Point(x, Height - c.Height - S(3)); x -= S(8); }
                base.OnResize(e);
            }
        }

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
                    isChecked = value; Invalidate();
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
            internal bool Warn;     // caption in orange: something needs the user's attention
            internal event EventHandler Toggled;
            private readonly string caption; private readonly bool showState; private bool hover;
            // showState: the caption ends with On or Off, for a setting rather than a choice.
            internal Chip(string text, bool showState = false) : base(true)
            {
                caption = text; this.showState = showState;
                Size = new Size(TextRenderer.MeasureText(text + (showState ? ": Off" : ""), FSmall).Width + S(24), S(26)); Cursor = Cursors.Hand;
                AccessibleRole = AccessibleRole.CheckButton; AccessibleName = text;
            }
            protected override float FocusRadius { get { return Height; } }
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
                Graphics g = e.Graphics; g.Clear(Bg); g.SmoothingMode = SmoothingMode.AntiAlias;
                using (GraphicsPath path = Round(new RectangleF(1.5F, 1.5F, Width - 3, Height - 3), Height))
                {
                    using (SolidBrush fill = new SolidBrush(Checked ? Ink : hover ? Hover : Card)) g.FillPath(fill, path);
                    using (Pen pen = new Pen(Checked ? Ink : Hair)) g.DrawPath(pen, path);
                }
                Draw(g, showState ? caption + (Checked ? ": On" : ": Off") : caption, FSmall, Warn ? Orange : Checked ? Bg : hover ? Ink : Muted, ClientRectangle, TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter);
            }
        }

        // A push button in the card's look: Primary is filled blue, the other is a hairline capsule.
        private sealed class PillButton : Surface
        {
            internal bool Primary;
            internal event EventHandler Pressed;
            private readonly string caption; private bool hover;
            internal PillButton(string text, bool primary) : base(true)
            {
                caption = text; Primary = primary; Cursor = Cursors.Hand;
                Size = new Size(Math.Max(S(104), TextRenderer.MeasureText(text, FBold).Width + S(36)), S(34));
                AccessibleRole = AccessibleRole.PushButton; AccessibleName = text;
            }
            protected override float FocusRadius { get { return Height; } }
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
                Graphics g = e.Graphics; g.Clear(Card); g.SmoothingMode = SmoothingMode.AntiAlias;
                using (GraphicsPath path = Round(new RectangleF(1.5F, 1.5F, Width - 3, Height - 3), Height))
                {
                    Color fill = Primary ? (hover ? BlueText : Blue) : hover ? Hover : Card;
                    using (SolidBrush brush = new SolidBrush(fill)) g.FillPath(brush, path);
                    using (Pen pen = new Pen(Primary ? fill : Muted)) g.DrawPath(pen, path);
                }
                Draw(g, caption, FBold, Primary && !contrastMode ? Bg : Ink, ClientRectangle, TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter);
            }
        }

        // Shown while a render waits for the user (Auto export off): what will be written, and two answers.
        private sealed class ApprovalCard : Surface
        {
            internal Dictionary<string, object> Summary;
            internal readonly PillButton Export = new PillButton("Export", true), Refuse = new PillButton("Refuse", false);
            internal ApprovalCard() : base(false) { Controls.Add(Export); Controls.Add(Refuse); AccessibleName = "Render waiting for approval"; }
            protected override void OnResize(EventArgs e)
            {
                Export.Location = new Point(Width - S(20) - Export.Width, Height - S(18) - Export.Height);
                Refuse.Location = new Point(Export.Left - S(10) - Refuse.Width, Export.Top);
                base.OnResize(e);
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
                Graphics g = e.Graphics; g.Clear(Bg); g.SmoothingMode = SmoothingMode.AntiAlias;
                Rectangle r = ClientRectangle;
                Frost(g, r, S(12), CardTop, Card);
                using (Pen edge = new Pen(Orange, S(2))) using (GraphicsPath path = Round(new RectangleF(1.5F, 1.5F, r.Width - 3, r.Height - 3), S(12))) g.DrawPath(edge, path);
                if (Summary == null) return;
                int left = S(22), width = r.Width - S(44);
                Dot(g, left + 1, S(21), S(8), Orange, true);
                Draw(g, Track("Render waiting for your approval"), FCaps, Orange, new Rectangle(left + S(18), S(15), width - S(18), S(18)), TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
                Draw(g, Value("file_name") + (Value("replaces_existing") == "True" ? "  \u00b7  replaces the existing file" : ""), FBold, Ink, new Rectangle(left, S(38), width, S(22)), TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
                Draw(g, Value("template"), FMono, Muted, new Rectangle(left, S(60), width, S(18)), TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
                // Four facts, each a value over a small detail.
                string level = Value("bitrate_level");
                long? bps = Number("bitrate_bps"), estimate = Number("estimated_bytes"), free = Number("free_bytes");
                string bitrate = bps == null ? "bitrate not stated" : (bps.Value / 1e6).ToString("0.#", System.Globalization.CultureInfo.InvariantCulture) + " Mbps";
                bool gpu = Value("encoder") == "gpu", mismatch = Value("matches_preference") == "False";
                bool tight = estimate != null && free != null && estimate.Value * 1.2 > free.Value;
                string[][] facts = {
                    new[] { Value("resolution"), Value("width") + "\u00d7" + Value("height") + "  \u00b7  " + Value("fps") + " fps" },
                    new[] { gpu ? "Graphics card" : "Processor", (gpu ? "GPU" : "CPU") + (mismatch ? "  \u00b7  not your preference" : "  \u00b7  your preference") },
                    new[] { level.Length == 0 ? "Bitrate unknown" : char.ToUpperInvariant(level[0]) + level.Substring(1) + " bitrate", bitrate },
                    new[] { estimate == null ? "Size unknown" : "\u2248 " + OutputRules.Bytes(estimate), Seconds("duration") + " s  \u00b7  " + OutputRules.Bytes(free) + " free" } };
                int columns = facts.Length, gap = S(10), cell = (width - gap * (columns - 1)) / columns, top = S(86);
                for (int i = 0; i < columns; i++)
                {
                    Rectangle box = new Rectangle(left + i * (cell + gap), top, cell, S(52));
                    using (GraphicsPath path = Round(box, S(8))) using (SolidBrush fill = new SolidBrush(Well)) g.FillPath(fill, path);
                    Color tone = (i == 1 && mismatch) || (i == 3 && tight) ? Orange : Ink;
                    Draw(g, facts[i][0], FBold, tone, new Rectangle(box.X + S(12), box.Y + S(7), box.Width - S(20), S(20)), TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
                    Draw(g, facts[i][1], FSmall, Muted, new Rectangle(box.X + S(12), box.Y + S(27), box.Width - S(20), S(18)), TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
                }
                object heavyList; string heavy = "";
                if (Summary.TryGetValue("heavy_effects", out heavyList) && heavyList is System.Collections.IEnumerable)
                    foreach (object name in (System.Collections.IEnumerable)heavyList) heavy += (heavy.Length > 0 ? ", " : "") + name;
                object preflightValue;
                Dictionary<string, object> preflight = Summary.TryGetValue("preflight", out preflightValue) ? preflightValue as Dictionary<string, object> : null;
                string flagged = OutputRules.PreflightCardNote(preflight);
                string slow = heavy.Length > 0 ? "Very slow effects in this project: " + heavy + ". The render may take hours or stall." : null;
                string hint = flagged != null ? flagged + (slow != null ? " " + slow : "")
                    : slow ?? (tight ? "The disk may be too small for this file." : "Check the timeline in VEGAS, then choose.");
                Draw(g, hint, FSmall, heavy.Length > 0 || flagged != null || tight ? Orange : Muted, new Rectangle(left, Refuse.Top, Math.Max(0, Refuse.Left - left - S(12)), Refuse.Height),
                    TextFormatFlags.Left | TextFormatFlags.VerticalCenter | TextFormatFlags.EndEllipsis);
            }
        }

        private sealed class AgentList : Surface
        {
            internal readonly List<AgentSession> Items = new List<AgentSession>();
            internal static int RowHeight { get { return S(52); } }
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
                Graphics g = e.Graphics; g.Clear(Card); // the Frame around it draws the card edge
                for (int i = 0; i < Items.Count; i++)
                {
                    Rectangle row = new Rectangle(1, 1 + i * RowHeight - offset, Width - 2, RowHeight);
                    if (row.Bottom < 0 || row.Top > Height) continue;
                    if (i == hover) using (GraphicsPath path = Round(Rectangle.Inflate(row, -S(4), -S(3)), S(8))) using (SolidBrush brush = new SolidBrush(BridgeWindow.Hover)) g.FillPath(brush, path);
                    DrawRow(g, Items[i], row, i < Items.Count - 1);
                }
            }
            private static void DrawRow(Graphics g, AgentSession s, Rectangle b, bool separator)
            {
                g.SmoothingMode = SmoothingMode.AntiAlias;
                Color accent = s.Online ? Green : Faint;
                Rectangle avatar = new Rectangle(b.X + S(16), b.Y + S(11), S(30), S(30));
                using (SolidBrush fill = new SolidBrush(contrastMode ? Card : Color.FromArgb(40, accent))) g.FillEllipse(fill, avatar);
                using (Pen ring = new Pen(contrastMode ? accent : Color.FromArgb(150, accent))) g.DrawEllipse(ring, avatar.X, avatar.Y, avatar.Width - 1, avatar.Height - 1);
                Color glyph = s.Online ? Ink : Muted;
                string mark = AgentSessions.BrandMark(s);
                // The client mark when it can be drawn; any parse or GDI+ failure falls back to the letter avatar.
                if (mark == null || !SvgIcons.Fill(g, mark, new RectangleF(avatar.X + S(7), avatar.Y + S(7), avatar.Width - S(14), avatar.Height - S(14)), glyph))
                    Draw(g, s.Client.Length > 0 ? s.Client.Substring(0, 1).ToUpperInvariant() : "?", FBold, glyph, avatar, TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter);
                string model = s.ModelSource == "Not reported" ? "Model not reported" : s.Model + "  ·  " + (s.ModelSource == "Configured" ? "set in config" : "declared by the agent");
                Draw(g, s.Client + (s.Count > 1 ? "  ×" + s.Count : ""), FBold, Ink, new Rectangle(b.X + S(58), b.Y + S(9), b.Width - S(250), S(20)), TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
                Draw(g, model, FSmall, Muted, new Rectangle(b.X + S(58), b.Y + S(29), b.Width - S(250), S(18)), TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
                Draw(g, s.State, FSmall, s.Online ? Green : Muted, new Rectangle(b.Right - S(180), b.Y + S(11), S(164), S(18)), TextFormatFlags.Right | TextFormatFlags.VerticalCenter);
                Draw(g, s.Activity, FMono, Muted, new Rectangle(b.Right - S(180), b.Y + S(29), S(164), S(18)), TextFormatFlags.Right | TextFormatFlags.VerticalCenter);
                if (separator) using (Pen pen = new Pen(Hair)) g.DrawLine(pen, b.X + S(58), b.Bottom - 1, b.Right - S(16), b.Bottom - 1);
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

        // The card behind the activity log and the empty-agents note (plain WinForms controls sit inside it).
        private sealed class Frame : System.Windows.Forms.Panel
        {
            internal Frame() { DoubleBuffered = true; ResizeRedraw = true; }
            protected override void OnPaintBackground(PaintEventArgs e) { e.Graphics.Clear(Bg); BridgeWindow.Frost(e.Graphics, ClientRectangle, S(12), Card, Card); }
        }

        // ---------- layout ----------

        private void BuildLayout()
        {
            hero.State = track.State = new UiState();
            track.Hints = hints; agents.Hints = hints;
            TableLayoutPanel layout = new TableLayoutPanel { Dock = DockStyle.Fill, Padding = new Padding(S(20), S(16), S(20), S(10)), ColumnCount = 1, RowCount = 10 };
            layoutRef = layout;
            layout.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
            // Rows: hero, job track, export bar, frame-rate bar, approval card (0 high unless a render waits), agents bar, agents, activity bar.
            foreach (int height in new int[] { 166, 108, 34, 34, 0, 34, 128, 34 }) layout.RowStyles.Add(new RowStyle(SizeType.Absolute, S(height)));
            layout.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
            layout.RowStyles.Add(new RowStyle(SizeType.Absolute, S(28)));
            Controls.Add(layout);
            // Docked after the table so it takes the top edge first; it is the glass part of the window.
            header.Dock = DockStyle.Top; header.Height = S(64); Controls.Add(header);

            try
            {
              using (Stream resource = Assembly.GetExecutingAssembly().GetManifestResourceStream("CutBridge.Logo.png"))
              {
                if (resource != null)
                {
                    using (Image image = Image.FromStream(resource)) mark = new Bitmap(image);
                    header.Mark = mark;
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

            hero.Dock = DockStyle.Fill; hero.Margin = new Padding(0, 0, 0, S(10)); layout.Controls.Add(hero, 0, 0);
            track.Dock = DockStyle.Fill; track.Margin = new Padding(0, 0, 0, S(2)); layout.Controls.Add(track, 0, 1);

            exportBar.Dock = DockStyle.Fill; exportBar.Margin = Padding.Empty;
            exportBar.Controls.Add(keepMedia); exportBar.Controls.Add(preferCpu); exportBar.Controls.Add(preferGpu); exportBar.Controls.Add(autoExport);
            hints.SetToolTip(keepMedia, "On: CutBridge keeps VEGAS's \"Close media files when not the active application\" (Options > Preferences > General) off, now and at every start. With it on, media goes offline and snapshots fail while VEGAS is in the background. Orange: the preference is on now.");
            hints.SetToolTip(autoExport, "Off: every render the agent asks for waits here for your approval. On: renders start at once.");
            hints.SetToolTip(preferGpu, "Ask agents to pick render templates that encode on the graphics card (NVENC, QSV, AMF).");
            hints.SetToolTip(preferCpu, "Ask agents to pick render templates that encode on the processor.");
            layout.Controls.Add(exportBar, 0, 2);
            rateBar.Dock = DockStyle.Fill; rateBar.Margin = Padding.Empty;
            rateBar.Controls.Add(rateOff); rateBar.Controls.Add(rate2); rateBar.Controls.Add(rate3); rateBar.Controls.Add(rate4); rateBar.Controls.Add(rate6);
            hints.SetToolTip(rateOff, "Agents leave a render at the frame rate it was made in.");
            string multiply = "Ask agents to run frame generation on a finished render (RIFE on the graphics card), multiplying its frame rate by ";
            hints.SetToolTip(rate2, multiply + "2 (60 becomes 120)."); hints.SetToolTip(rate3, multiply + "3 (60 becomes 180)."); hints.SetToolTip(rate4, multiply + "4 (60 becomes 240).");
            hints.SetToolTip(rate6, multiply + "6 (60 becomes 360). RIFE is a separate program you install; see docs/agent-usage.md.");
            layout.Controls.Add(rateBar, 0, 3);
            approval.Dock = DockStyle.Fill; approval.Margin = new Padding(0, 0, 0, S(4)); approval.Visible = false; layout.Controls.Add(approval, 0, 4);
            ShowExportSettings();

            agentBar.Dock = DockStyle.Fill; agentBar.Margin = Padding.Empty; layout.Controls.Add(agentBar, 0, 5);
            Frame agentFrame = new Frame { Dock = DockStyle.Fill, Margin = Padding.Empty };
            agents.Dock = DockStyle.Fill; agents.AccessibleName = "MCP sessions and reported models";
            emptyAgents.Text = "No agent connected yet. Register CutBridge in your MCP client, restart the client, then ask it to call cutbridge_status. The shared folder is shown below.";
            emptyAgents.TextAlign = ContentAlignment.MiddleCenter; emptyAgents.Dock = DockStyle.Fill; emptyAgents.Margin = Padding.Empty;
            // Both sit inside the card, away from its rounded corners.
            agentFrame.Padding = new Padding(S(2), S(6), S(2), S(6));
            agentFrame.Controls.Add(agents); agentFrame.Controls.Add(emptyAgents); emptyAgents.BringToFront();
            layout.Controls.Add(agentFrame, 0, 6);

            logBar.Dock = DockStyle.Fill; logBar.Margin = Padding.Empty;
            logBar.Controls.Add(raw); logBar.Controls.Add(errorsOnly);
            layout.Controls.Add(logBar, 0, 7);
            // The list sits inside the card, away from its rounded corners.
            Frame logFrame = new Frame { Dock = DockStyle.Fill, Padding = new Padding(S(2), S(8), S(2), S(8)), Margin = Padding.Empty };
            activity.Dock = DockStyle.Fill; activity.BorderStyle = BorderStyle.None;
            activity.DrawMode = DrawMode.OwnerDrawFixed; activity.ItemHeight = S(26); activity.IntegralHeight = false; activity.SelectionMode = SelectionMode.None;
            activity.AccessibleName = "Connector activity log"; activity.DrawItem += DrawLog;
            activity.DoubleClick += delegate
            {
                int index = activity.IndexFromPoint(activity.PointToClient(Cursor.Position));
                if (index >= 0) { try { LogEntry entry = (LogEntry)activity.Items[index]; Clipboard.SetText(entry.Time + "  " + entry.Raw); } catch (Exception) { } }
            };
            hints.SetToolTip(activity, "Double-click a line to copy it.");
            logFrame.Controls.Add(activity); layout.Controls.Add(logFrame, 0, 8);

            TableLayoutPanel foot = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 2, Margin = Padding.Empty };
            foot.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100)); foot.ColumnStyles.Add(new ColumnStyle(SizeType.Absolute, S(110)));
            footPath = new Label { Text = home.Length > 0 ? home : "(shared folder not configured)", Font = FMono, Dock = DockStyle.Fill, TextAlign = ContentAlignment.MiddleLeft, AutoEllipsis = true, Padding = new Padding(S(4), 0, 0, 0) };
            hints.SetToolTip(footPath, "Shared folder between the agent and VEGAS: " + home);
            LinkLabel folder = folderLink = new LinkLabel
            {
                Text = "Open folder", Font = FSmall, LinkBehavior = LinkBehavior.HoverUnderline, Dock = DockStyle.Fill, TextAlign = ContentAlignment.MiddleRight,
                AccessibleName = "Open the shared folder"
            };
            folder.LinkClicked += delegate { OpenFolder(); };
            foot.Controls.Add(footPath, 0, 0); foot.Controls.Add(folder, 1, 0); layout.Controls.Add(foot, 0, 9);
            ApplyColors();
        }

        // Colours of the stock WinForms controls; repeated when high contrast is switched on or off.
        private void ApplyColors()
        {
            BackColor = Bg; ForeColor = Ink;
            if (layoutRef != null) layoutRef.BackColor = Bg;
            emptyAgents.ForeColor = Muted; emptyAgents.BackColor = Card;
            activity.BackColor = Card; activity.ForeColor = Ink;
            if (footPath != null) footPath.ForeColor = shownMismatch != null ? Orange : Muted;
            if (folderLink != null) { folderLink.LinkColor = BlueText; folderLink.ActiveLinkColor = Ink; folderLink.VisitedLinkColor = BlueText; folderLink.DisabledLinkColor = Faint; }
            agentBar.RightColor = openSessions > 0 ? Green : Muted;
        }

        [DllImport("dwmapi.dll")] private static extern int DwmExtendFrameIntoClientArea(IntPtr window, ref Margins margins);
        [StructLayout(LayoutKind.Sequential)] private struct Margins { internal int Left, Right, Top, Bottom; }
        [DllImport("user32.dll")] private static extern bool SystemParametersInfo(int action, int parameter, ref bool value, int update);
        private const int WmSettingChange = 0x1A, WmThemeChanged = 0x31A, WmDwmCompositionChanged = 0x31E;

        private static int Bgr(Color color) { return color.R | (color.G << 8) | (color.B << 16); }

        // Windows' "Transparency effects" switch. Off (or unreadable) means the opaque look.
        private static bool TransparencyEnabled()
        {
            try
            {
                using (Microsoft.Win32.RegistryKey key = Microsoft.Win32.Registry.CurrentUser.OpenSubKey(@"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"))
                {
                    object value = key == null ? null : key.GetValue("EnableTransparency");
                    return !(value is int) || (int)value != 0;
                }
            }
            catch (Exception) { return false; }
        }

        // Windows' "Animation effects" switch (SPI_GETCLIENTAREAANIMATION). Off stops the stripes and the spinning arc.
        private static bool AnimationsEnabled()
        {
            try { bool on = true; return !SystemParametersInfo(0x1042, 0, ref on, 0) || on; }
            catch (Exception) { return true; }
        }

        // Real Windows 11 blur (Acrylic) behind the title bar and the header when the system allows it; otherwise a
        // graphite title bar that continues into the opaque header. Every call is cosmetic and may fail on older Windows.
        private void ApplyBackdrop()
        {
            bool glass = PreviewLook == 2 || (PreviewLook == 0 && !contrastMode && TransparencyEnabled());
            try
            {
                int dark = 1, round = 2, white = 0xFFFFFF, border = Bgr(Hair);
                DwmSetWindowAttribute(Handle, 20, ref dark, 4); DwmSetWindowAttribute(Handle, 33, ref round, 4);
                DwmSetWindowAttribute(Handle, 34, ref border, 4); DwmSetWindowAttribute(Handle, 36, ref white, 4);
                int backdrop = glass ? 3 : 1; // DWMSBT_TRANSIENTWINDOW (Acrylic) or DWMSBT_NONE
                if (DwmSetWindowAttribute(Handle, 38, ref backdrop, 4) != 0) glass = false; // before Windows 11 22H2
                int caption = glass ? -1 : Bgr(Chrome); // DWMWA_COLOR_DEFAULT lets the backdrop show in the title bar
                DwmSetWindowAttribute(Handle, 35, ref caption, 4);
                Margins margins = new Margins { Top = glass ? header.Height : 0 };
                if (DwmExtendFrameIntoClientArea(Handle, ref margins) != 0) glass = false;
                SetWindowTheme(activity.Handle, contrastMode ? null : "DarkMode_Explorer", null);
            }
            catch (Exception) { glass = false; }
            header.Glass = glass; header.Invalidate();
            if (glassState != glass) { glassState = glass; Log(glass ? "Window: glass header (Windows transparency effects on)." : "Window: opaque header (transparency effects off, high contrast, or not supported)."); }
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
        private Control[] FocusOrder() { return new Control[] { hero, keepMedia, preferCpu, preferGpu, autoExport, rateOff, rate2, rate3, rate4, rate6, approval.Refuse, approval.Export, agents, raw, errorsOnly, folderLink }; }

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
            using (SolidBrush brush = new SolidBrush(Card)) g.FillRectangle(brush, b);
            // A clip-colour label at the left edge; errors get a wider one, so the level does not rest on hue alone.
            g.SmoothingMode = SmoothingMode.AntiAlias;
            using (GraphicsPath label = Round(new RectangleF(b.X + S(10), b.Y + S(6), entry.Level == 3 ? S(5) : S(3), b.Height - S(12)), S(2)))
            using (SolidBrush marker = new SolidBrush(LevelColor(entry.Level))) g.FillPath(marker, label);
            Draw(g, entry.Time, FMono, Muted, new Rectangle(b.X + S(24), b.Y, S(70), b.Height), TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
            Draw(g, raw.Checked ? entry.Raw : entry.Text, raw.Checked ? FMono : entry.Level == 3 ? FBold : FBody, entry.Level == 0 ? Muted : Ink,
                new Rectangle(b.X + S(100), b.Y, b.Width - S(112), b.Height), TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
        }

        // ---------- state ----------

        private UiState BuildState()
        {
            if (preview)
            {
                UiState sample = new UiState { Running = true, Busy = true, Action = "render", Percent = 62, Elapsed = TimeSpan.FromSeconds(41), Done = 128, Failed = 2, Sessions = openSessions, ProjectLine = "example-project  ·  1920×1080  ·  59.94 fps  ·  229 events", ProjectName = "example-project", ProjectDetail = "  ·  1920×1080  ·  59.94 fps  ·  229 events" };
                DateTime now = DateTime.UtcNow; string[] kinds = { "get_project", "add_clips", "set_event_speed", "set_event_motion", "add_effect", "set_transition", "set_audio", "add_clips", "edit_event", "save_project", "get_project", "add_effect", "render", "get_project", "set_audio" };
                for (int i = 0; i < kinds.Length; i++) sample.History.Add(new JobRecord { Action = kinds[i], Started = now.AddSeconds(-90 + i * 5), Ended = now.AddSeconds(-88 + i * 5), Ok = i != 6 && i != 11 && i != 12, Declined = i == 12 ? "refused" : null });
                sample.Failed = 2; sample.Declined = 1;
                // CUTBRIDGE_PREVIEW_STATE=idle|stopped shows the other hero states in the design preview.
                string wanted = Environment.GetEnvironmentVariable("CUTBRIDGE_PREVIEW_STATE");
                if (wanted == "idle") { sample.Busy = false; sample.Percent = -1; }
                else if (wanted == "approval") { sample.Awaiting = true; sample.Percent = -1; sample.Elapsed = TimeSpan.FromSeconds(12); }
                else if (wanted == "stopped") { sample.Running = false; sample.Busy = false; sample.Percent = -1; }
                return sample;
            }
            UiState state = new UiState { Sessions = openSessions, ProjectLine = projectLine, ProjectName = projectName, ProjectDetail = projectDetail, Error = startError };
            if (bridge == null) return state;
            state.Running = bridge.IsRunning; state.Busy = bridge.IsBusy; state.Action = bridge.CurrentAction;
            state.Percent = bridge.RenderPercent; state.Done = bridge.CompletedJobs; state.Failed = bridge.FailedJobs;
            state.Awaiting = bridge.AwaitingRender != null; state.Declined = bridge.DeclinedJobs;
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
            hero.State = state; track.State = state;
            hero.AccessibleName = state.Running ? (!OutputRules.CanStopConnector(state.Running, state.Busy, state.Awaiting) ? "CutBridge is working" : "Stop CutBridge") : "Start CutBridge";
            // Reduced motion: no animation timer; the clock still advances with this 350 ms refresh.
            if (!preview) { if (state.Busy && animate && !motion.Enabled) motion.Start(); else if ((!state.Busy || !animate) && motion.Enabled) motion.Stop(); }
            hero.Invalidate(); track.Invalidate();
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
                footPath.Text = home.Length > 0 ? home : "(shared folder not configured)";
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
            ShowExportSettings(); exportBar.Relayout();
        }

        // The card appears (flashing panel + VEGAS on the taskbar with a system chime, without stealing focus) when a render starts waiting, and clears when it is answered.
        private void ShowApproval(Dictionary<string, object> summary)
        {
            if (summary == shownApproval) return;
            int attention = OutputRules.ApprovalAttentionChange(shownApproval != null, summary != null, preview);
            shownApproval = summary; approval.Summary = summary; approval.Visible = summary != null;
            if (layoutRef != null) layoutRef.RowStyles[4].Height = summary != null ? CardHeight : 0;
            Grow(summary != null ? CardHeight : 0);
            approval.Invalidate();
            if (attention > 0 && IsHandleCreated) Guard("attention", Flash);
            else if (attention < 0 && IsHandleCreated) Guard("attention", StopFlash);
        }

        private static int CardHeight { get { return S(204); } }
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

        // The export bar's chips and state line follow the bridge settings (defaults while the bridge is absent).
        private void ShowExportSettings()
        {
            bool auto = bridge != null && bridge.AutoExport;
            string encoder = bridge != null ? bridge.EncoderPreference : "gpu";
            autoExport.Checked = auto; preferGpu.Checked = encoder == "gpu"; preferCpu.Checked = encoder == "cpu";
            bool closes = shownCloseMedia == true;
            exportBar.Note = closes ? "VEGAS closes media when it is not the active window"
                : (auto ? "Agent renders without asking" : "You approve every render") + "  \u00b7  prefers " + (encoder == "gpu" ? "graphics card" : "processor");
            exportBar.NoteColor = closes ? Orange : Muted;
            autoExport.Invalidate(); preferGpu.Invalidate(); preferCpu.Invalidate(); exportBar.Invalidate();
            ShowRateSettings();
        }

        private void SetRate(int value)
        {
            Guard("frame rate", delegate { if (bridge != null) bridge.Interpolation = value; ShowRateSettings(); });
        }

        // The frame-rate bar's chips follow the bridge setting (Off while the bridge is absent).
        private void ShowRateSettings()
        {
            int rate = bridge != null ? bridge.Interpolation : 0;
            rateOff.Checked = rate == 0; rate2.Checked = rate == 2; rate3.Checked = rate == 3; rate4.Checked = rate == 4; rate6.Checked = rate == 6;
            rateBar.Note = rate == 0 ? "Agents keep the render's frame rate" : "Agents multiply the frame rate by " + rate + "  ·  needs RIFE";
            rateOff.Invalidate(); rate2.Invalidate(); rate3.Invalidate(); rate4.Invalidate(); rate6.Invalidate(); rateBar.Relayout();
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
            agentBar.RightText = (connected == 1 ? "1 open session" : connected + " open sessions") + (sessions.Count > 3 ? "  ·  " + (sessions.Count - 3) + " more, scroll" : ""); agentBar.RightColor = connected > 0 ? Green : Muted; agentBar.Invalidate();
            emptyAgents.Visible = sessions.Count == 0;
            if (layoutRef != null) layoutRef.RowStyles[6].Height = sessions.Count == 0 ? S(76) : Math.Min(3, sessions.Count) * AgentList.RowHeight + S(14);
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
            if (text.StartsWith("Running", StringComparison.Ordinal) || text.StartsWith("DPI probe", StringComparison.Ordinal)
                || text.StartsWith("Window: ", StringComparison.Ordinal) || text.StartsWith("Keyboard: ", StringComparison.Ordinal)) return 0;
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
                try { if (bridge != null && bridge.IsRunning) bridge.Stop(); } catch (Exception) { }
                timer.Stop(); timer.Dispose(); motion.Stop(); motion.Dispose(); hints.Dispose();
                if (mark != null) mark.Dispose(); if (appIcon != null) appIcon.Dispose();
            }
            base.Dispose(disposing);
        }
    }
}
