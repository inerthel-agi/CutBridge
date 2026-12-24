// The review sheet (lots N2 to N9): six views of the rows PanelViews builds, and the answer strip. Plain WinForms: buttons, a ListBox
// (owner-drawn and virtualized) and a read-only TextBox for the decision. The sheet reads nothing and calls no VEGAS API:
// BridgeWindow hands it a snapshot and the live facts on the UI thread.
using System;
using System.Collections.Generic;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.IO;
using System.Runtime.InteropServices;
using System.Windows.Forms;

namespace CutBridge.VegasConnector
{
    internal sealed class ReviewSheet : Panel
    {
        [DllImport("uxtheme.dll", CharSet = CharSet.Unicode)] private static extern int SetWindowTheme(IntPtr window, string app, string ids);
        public static float UiScale = 1F;
        static int S(int px) { return (int)Math.Round(px * UiScale); }
        const TextFormatFlags Wrap = TextFormatFlags.WordBreak | TextFormatFlags.NoPrefix | TextFormatFlags.NoPadding;

        readonly CheckBox technical = new CheckBox { Text = "Technical details", AutoSize = true };
        readonly Label navigationTitle = new Label { Text = "Your edit", AutoSize = false };
        static readonly string[] Icons = { "\uE80F", "\uE8B9", "\uE70F", "\uE768", "\uE73E", "\uE81C" };
        bool side, systemColors;
        internal bool Animate;
        readonly Timer easing = new Timer { Interval = 16 };
        readonly System.Diagnostics.Stopwatch transition = new System.Diagnostics.Stopwatch();
        float reveal = 1;
        int hovered = -1;
        readonly float[] emphasis = new float[PanelViews.Names.Length];

        void HoverTab(int index)
        {
            hovered = index;
            if (Animate && !systemColors) easing.Start();
        }

        void AnimateView()
        {
            bool moving = false;
            if (reveal < 1)
            {
                double position = Animate && Visible ? Math.Min(1, transition.Elapsed.TotalMilliseconds / 280) : 1;
                reveal = (float)(1 - Math.Pow(1 - position, 3));
                rows.Invalidate();
                moving = reveal < 1;
            }
            for (int n = 0; n < views.Length; n++)
            {
                float target = Animate && Visible && n == hovered ? 1 : 0;
                if (emphasis[n] == target) continue;
                float delta = target - emphasis[n];
                emphasis[n] = Math.Abs(delta) < .04F ? target : emphasis[n] + delta * .35F;
                views[n].Invalidate();
                moving |= emphasis[n] != target;
            }
            if (!moving) easing.Stop();
        }
        readonly Button[] views = new Button[PanelViews.Names.Length];
        readonly ListBox rows = new ListBox();
        readonly TextBox note = new TextBox();
        readonly Button accept = new Button(), refuse = new Button(), defer = new Button(), openReport = new Button();
        readonly Button earlier = new Button(), later = new Button();     // previous and next decision
        readonly Button pageBack = new Button(), pageForward = new Button();   // previous and next shortlist page (Media view)
        int shortlistPage;
        readonly TableLayoutPanel layout = new TableLayoutPanel { ColumnCount = 1, RowCount = 3 }, answerRows = new TableLayoutPanel { ColumnCount = 1, RowCount = 2 };
        readonly FlowLayoutPanel strip = new FlowLayoutPanel { Dock = DockStyle.Fill, AutoSize = true, WrapContents = true };
        readonly FlowLayoutPanel buttons = new FlowLayoutPanel { Dock = DockStyle.Fill, AutoSize = true, WrapContents = true, Margin = Padding.Empty, Padding = Padding.Empty };
        readonly string home;
        public Action<string> Answered;   // told the SHA-256 of each answer file this sheet wrote
        readonly Font body, bold;
        int view;
        bool resetSelection = true;
        int measuredWidth;
        PanelSnapshot snapshot;
        LiveFacts live = new LiveFacts();
        string gate, notice = "", chosenId = "", answeredId = "", answerWord = "";
        long answeredGeneration = -1;
        bool answered;
        Color back, ink, muted, well, good, attention, bad, you, selection, selectedInk;

        internal static void SoftEdge(Button button, int radius)
        {
            button.Paint += delegate(object sender, PaintEventArgs e)
            {
                if (button.FlatStyle != FlatStyle.Flat || button.Parent == null) return;
                int w = button.Width - 1, h = button.Height - 1, d = Math.Min(Math.Min(w, h), radius * 2);
                if (d < 2) return;
                using (GraphicsPath path = new GraphicsPath())
                {
                    path.AddArc(0, 0, d, d, 180, 90);
                    path.AddArc(w - d, 0, d, d, 270, 90);
                    path.AddArc(w - d, h - d, d, d, 0, 90);
                    path.AddArc(0, h - d, d, d, 90, 90);
                    path.CloseFigure();
                    Graphics g = e.Graphics;
                    g.SmoothingMode = SmoothingMode.AntiAlias;
                    g.Clear(button.Parent.BackColor);
                    bool hover = button.ClientRectangle.Contains(button.PointToClient(Cursor.Position));
                    Color face = hover ? button.FlatAppearance.MouseOverBackColor : button.BackColor;
                    using (SolidBrush fill = new SolidBrush(face)) g.FillPath(fill, path);
                    if (button.Focused)
                        using (Pen outline = new Pen(button.ForeColor, S(2))) g.DrawPath(outline, path);
                    Rectangle text = button.ClientRectangle;
                    bool left = button.TextAlign == ContentAlignment.MiddleLeft;
                    if (left) { text.X += button.Padding.Left + S(4); text.Width -= button.Padding.Left + S(30); }
                    TextRenderer.DrawText(g, button.Text, button.Font, text, button.Enabled ? button.ForeColor : SystemColors.GrayText,
                        TextFormatFlags.VerticalCenter | TextFormatFlags.EndEllipsis | TextFormatFlags.NoPrefix |
                        (left ? TextFormatFlags.Left : TextFormatFlags.HorizontalCenter));
                }
            };

        }

        public ReviewSheet(string mailbox, Font bodyFont, Font boldFont)
        {
            home = mailbox; body = bodyFont; bold = boldFont;
            easing.Tick += delegate { AnimateView(); };
            Dock = DockStyle.Fill; Font = body;
            // Under a tall export card the window has little room: the sheet scrolls rather than squeezing the list to nothing.
            AutoScroll = true;
            layout.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
            layout.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            layout.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
            layout.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            Controls.Add(layout);

            strip.Padding = new Padding(S(24), S(8), S(24), S(4));
            for (int index = 0; index < views.Length; index++)
            {
                int number = index;
                Button button = new Button { Text = PanelViews.Labels[index], AutoSize = true, Font = body, Margin = new Padding(0, 0, S(6), S(6)) };
                button.Padding = new Padding(S(5), S(3), S(5), S(3));
                SoftEdge(button, S(15));
                button.MouseEnter += delegate { HoverTab(number); };
                button.MouseLeave += delegate { HoverTab(-1); };
                button.AccessibleName = "View " + PanelViews.Labels[index];
                button.Click += delegate { Select(number); };
                button.Paint += delegate(object sender, PaintEventArgs e)
                {
                    if (!side || systemColors) return;
                    using (Font icon = new Font("Segoe MDL2 Assets", body.Size + 1))
                    {
                        TextRenderer.DrawText(e.Graphics, Icons[number], icon, new Rectangle(S(8), 0, S(28), button.Height),
                            button.ForeColor, TextFormatFlags.VerticalCenter | TextFormatFlags.HorizontalCenter);
                        TextRenderer.DrawText(e.Graphics, number == view ? "\uE72A" : "\uE76C", icon, new Rectangle(button.Width - S(33) + (int)(emphasis[number] * S(5)), 0, S(24), button.Height),
                            button.ForeColor, TextFormatFlags.VerticalCenter | TextFormatFlags.HorizontalCenter);
                    }
                };
                button.KeyDown += StripKey;
                views[index] = button;
                strip.Controls.Add(button);
            }
            technical.Margin = new Padding(S(10), S(12), 0, S(6));
            technical.CheckedChanged += delegate { resetSelection = true; Redraw(); };
            strip.Controls.Add(technical);
            strip.Dock = DockStyle.None;
            strip.AutoSize = false;
            navigationTitle.Font = new Font(body.FontFamily, body.Size * 1.45f, FontStyle.Bold);
            navigationTitle.TextAlign = ContentAlignment.MiddleLeft;
            navigationTitle.Margin = new Padding(S(8), S(2), 0, S(10));
            navigationTitle.Size = new Size(S(154), S(40));
            strip.Controls.Add(navigationTitle);
            strip.Controls.SetChildIndex(navigationTitle, 0);
            Controls.Add(strip);
            rows.BorderStyle = BorderStyle.None;
            rows.Margin = new Padding(S(10), 0, S(10), S(8));

            rows.Dock = DockStyle.Fill; rows.Font = body; rows.IntegralHeight = false; rows.HorizontalScrollbar = false; rows.TabStop = true;
            rows.SelectionMode = SelectionMode.One; rows.DrawMode = DrawMode.OwnerDrawVariable;
            rows.MeasureItem += MeasureRow; rows.DrawItem += DrawRow;
            // A ListBox measures a row once, when it is added: a new width needs new heights, or the text is cut.
            rows.Resize += delegate
            {
                if (rows.Width == measuredWidth || rows.Items.Count == 0) return;
                List<ViewRow> same = new List<ViewRow>();
                foreach (object item in rows.Items) same.Add((ViewRow)item);
                ShowRows(same);
            };
            rows.AccessibleName = "Review rows";
            rows.AccessibleDescription = "Rows of the selected view. Select a row with the arrow keys; Open report opens its report when it has one.";
            layout.Controls.Add(rows, 0, 1);

            answerRows.Dock = DockStyle.Fill; answerRows.AutoSize = true; answerRows.Padding = new Padding(S(24), S(6), S(24), S(10));
            answerRows.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
            answerRows.RowStyles.Add(new RowStyle(SizeType.Absolute, S(56)));
            answerRows.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            // The decision text is in full and scrolls inside its own box, so long text never covers the buttons below it.
            note.Multiline = true; note.ReadOnly = true; note.WordWrap = true; note.ScrollBars = ScrollBars.Vertical; note.BorderStyle = BorderStyle.None;
            note.Dock = DockStyle.Fill; note.TabStop = true; note.Font = body; note.AccessibleName = "Decision text";
            answerRows.Controls.Add(note, 0, 0);

            earlier.Text = "Previous"; later.Text = "Next";
            earlier.AccessibleName = "Previous decision"; later.AccessibleName = "Next decision";
            earlier.AccessibleDescription = "Shows the decision before this one. Nothing is answered."; later.AccessibleDescription = "Shows the next decision. Nothing is answered.";
            earlier.Click += delegate { Step(-1); }; later.Click += delegate { Step(1); };
            pageBack.Text = "Previous page"; pageForward.Text = "Next page";
            pageBack.AccessibleName = "Previous shortlist page"; pageForward.AccessibleName = "Next shortlist page";
            pageBack.AccessibleDescription = "Shows the previous page of the shortlist."; pageForward.AccessibleDescription = "Shows the next page of the shortlist.";
            pageBack.Click += delegate { Page(-1); }; pageForward.Click += delegate { Page(1); };
            Answer(accept, "Accept", "accept", "Writes Accept as the answer to the shown decision.");
            Answer(refuse, "Refuse", "refuse", "Writes Refuse as the answer to the shown decision.");
            Answer(defer, "Later", "defer", "Writes Later: the decision stays open.");
            openReport.Text = "Open report"; openReport.AutoSize = true; openReport.Font = body; openReport.Margin = new Padding(0, 0, S(8), 0);
            openReport.AccessibleName = "Open report"; openReport.AccessibleDescription = "Opens the selected row's local HTML report.";
            openReport.Click += delegate { OpenSelected(); };
            // The answers come first, so they stay in view when the sheet is short (320 px at 200 %); navigation follows them.
            buttons.Controls.Add(accept); buttons.Controls.Add(refuse); buttons.Controls.Add(defer); buttons.Controls.Add(openReport);
            foreach (Button button in new Button[] { earlier, later, pageBack, pageForward })
            {
                button.AutoSize = true; button.Font = body; button.Margin = new Padding(0, 0, S(8), 0);
                buttons.Controls.Add(button);
            }
            foreach (Button action in buttons.Controls)
            {
                action.Padding = new Padding(S(5), S(2), S(5), S(2));
                SoftEdge(action, S(10));
            }
            answerRows.Controls.Add(buttons, 0, 1);
            layout.Controls.Add(answerRows, 0, 2);
            Select(0);
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing && !IsDisposed)
            {
                easing.Dispose();
                if (navigationTitle.Font != Font) navigationTitle.Font.Dispose();
            }
            base.Dispose(disposing);
        }

        protected override void OnResize(EventArgs e)
        {
            base.OnResize(e);
            Fit();
        }

        // Sizes the three parts for the width and the decision text of this moment.
        private void Fit()
        {
            // A narrow sheet (320 px at 200 %) wraps its buttons into many rows: the list keeps a fixed height and the answers scroll in.
            bool narrow = ClientSize.Width < S(400);
            side = ClientSize.Width >= S(680) && ClientSize.Height >= S(425);
            int rail = side ? S(194) : 0;
            int contentWidth = Math.Max(S(80), ClientSize.Width - rail - S(2));
            navigationTitle.Visible = side;
            strip.SuspendLayout();
            strip.FlowDirection = side ? FlowDirection.TopDown : FlowDirection.LeftToRight;
            strip.WrapContents = !side;
            foreach (Button button in views)
            {
                button.AutoSizeMode = AutoSizeMode.GrowAndShrink;
                button.AutoSize = !side;
                button.TextAlign = side ? ContentAlignment.MiddleLeft : ContentAlignment.MiddleCenter;
                button.Padding = side ? new Padding(S(37), 0, 0, 0) : new Padding(S(4), S(3), S(4), S(3));
                if (side) button.Size = new Size(rail - S(24), S(42));
                button.Margin = new Padding(0, 0, side ? 0 : S(4), S(4));
            }
            strip.ResumeLayout();
            layout.RowStyles[1] = narrow ? new RowStyle(SizeType.Absolute, S(120)) : new RowStyle(SizeType.Percent, 100);
            strip.Padding = side ? new Padding(S(12)) : new Padding(narrow ? S(8) : S(24), S(8), narrow ? S(8) : S(24), S(4));
            answerRows.Padding = new Padding(narrow ? S(8) : S(24), S(6), narrow ? S(8) : S(24), S(10));
            FitNote(contentWidth);
            if (!note.Visible) answerRows.RowStyles[0].Height = 0;
            // Both button rows are measured at this width: an auto-sized row would reserve one line per button, as if none fitted beside another.
            Size room = new Size(ClientSize.Width, 0);
            int line = buttons.GetPreferredSize(new Size(Math.Max(1, contentWidth - answerRows.Padding.Horizontal), 0)).Height;
            answerRows.RowStyles[1] = new RowStyle(SizeType.Absolute, line);
            int answers = (int)answerRows.RowStyles[0].Height + line + answerRows.Padding.Vertical + S(6), stripHeight = strip.GetPreferredSize(room).Height + S(4);
            layout.RowStyles[0] = new RowStyle(SizeType.Absolute, S(10));
            if (!answerRows.Visible) answers = 0;
            layout.RowStyles[2] = new RowStyle(SizeType.Absolute, answers);
            // The list gives way first, down to a few rows, so the answers stay in view; below that the whole sheet scrolls.
            int top = side ? 0 : stripHeight;
            int height = Math.Max(ClientSize.Height - top - S(2), S(134) + answers);
            if (height + top > ClientSize.Height && !VerticalScroll.Visible)
                contentWidth = Math.Max(S(80), contentWidth - SystemInformation.VerticalScrollBarWidth);
            int x = AutoScrollPosition.X, y = AutoScrollPosition.Y;
            strip.SetBounds(x, y, side ? rail : contentWidth, side ? height : top);
            layout.SetBounds(x + rail, y + top, contentWidth, height);
            layout.PerformLayout();   // a shorter decision text gives its room back to the list
        }

        // The decision text gets the height its words need, up to a bound; a longer text scrolls inside its own box.
        private void FitNote(int contentWidth)
        {
            int side = ClientSize.Width < S(400) ? S(8) : S(24);
            int inner = Math.Max(S(40), contentWidth - 2 * side - S(8));
            int wanted = note.Text.Length == 0 ? 0 : TextRenderer.MeasureText(note.Text, body, new Size(inner, int.MaxValue), Wrap).Height;
            answerRows.RowStyles[0].Height = Math.Min(Math.Max(wanted + S(8), S(56)), S(200));
        }

        // The window's own colours (BridgeWindow passes them), so the sheet matches the tally and the body in every mode.
        public void ApplyPalette(Color background, Color foreground, Color mutedInk, Color wellColour, Color goodInk, Color attentionInk, Color badInk, Color youInk,
            Color selectionColour, bool highContrast)
        {
            back = background; ink = foreground; muted = mutedInk; well = wellColour; good = goodInk; attention = attentionInk; bad = badInk; you = youInk;
            systemColors = highContrast;
            if (!highContrast) you = selectionColour;
            selection = highContrast ? selectionColour : back;
            strip.BackColor = well;
            layout.BackColor = well;
            navigationTitle.ForeColor = ink;
            navigationTitle.BackColor = well;
            selectedInk = highContrast ? SystemColors.HighlightText : ink;
            technical.ForeColor = muted;
            technical.BackColor = well;
            answerRows.BackColor = back;
            BackColor = back; ForeColor = ink;
            rows.BackColor = well; rows.ForeColor = ink;
            note.BackColor = back; note.ForeColor = ink;
            string scrollTheme = !highContrast && background.GetBrightness() < 0.5F ? "DarkMode_Explorer" : null;   // dark scrollbars on the dark sheet only
            SetWindowTheme(note.Handle, scrollTheme, null);
            SetWindowTheme(rows.Handle, scrollTheme, null);
            SetWindowTheme(Handle, scrollTheme, null);   // the sheet's own AutoScroll bar at the right edge: it stayed light in the dark theme
            List<Button> all = new List<Button>(views);
            all.AddRange(new Button[] { earlier, later, pageBack, pageForward, accept, refuse, defer, openReport });
            foreach (Button button in all)
            {
                button.BackColor = button == accept && !highContrast ? good : well; button.ForeColor = button == accept && !highContrast ? Readable(good) : ink;
                button.FlatStyle = highContrast ? FlatStyle.Standard : FlatStyle.Flat;
                button.FlatAppearance.BorderSize = 0;
                button.FlatAppearance.MouseOverBackColor = button == accept ? good : Color.FromArgb(32, 68, 82);
                button.FlatAppearance.MouseDownBackColor = button == accept ? good : back;
            }
            StyleTabs();
            rows.Invalidate();
        }

        // Black or white, whichever reads better on this colour (WCAG relative luminance; the two are equal at 0.179).
        internal static Color Readable(Color on)
        {
            double[] linear = new double[3];
            byte[] parts = { on.R, on.G, on.B };
            for (int index = 0; index < 3; index++)
            {
                double value = parts[index] / 255.0;
                linear[index] = value <= 0.03928 ? value / 12.92 : Math.Pow((value + 0.055) / 1.055, 2.4);
            }
            return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2] > 0.179 ? Color.Black : Color.White;
        }

        private void Answer(Button button, string text, string answer, string description)
        {
            button.Text = text; button.AutoSize = true; button.Font = body; button.Margin = new Padding(0, 0, S(8), 0);
            button.AccessibleName = text; button.AccessibleDescription = description;
            button.Click += delegate { Write(answer); };
        }

        // Arrow keys move along the view buttons and show that view; Ctrl+Tab and Ctrl+Shift+Tab cycle the views.
        private void StripKey(object sender, KeyEventArgs e)
        {
            int index = Array.IndexOf(views, sender as Button);
            int target = -1;
            if (index >= 0 && (e.KeyCode == Keys.Right || e.KeyCode == Keys.Down)) target = Math.Min(index + 1, views.Length - 1);
            if (index >= 0 && (e.KeyCode == Keys.Left || e.KeyCode == Keys.Up)) target = Math.Max(index - 1, 0);
            if (target < 0) return;
            Select(target); views[target].Focus(); e.Handled = true;
        }

        // Ctrl+Tab goes through BridgeWindow.ProcessKeyPreview: VEGAS may not run WinForms key preprocessing.
        public void Cycle(bool forward)
        {
            Select((view + (forward ? 1 : views.Length - 1)) % views.Length);
            FocusView();
        }

        // Switching views submits nothing; the selection and the list position of the new view start at the top.
        public void Select(int index)
        {
            if (Animate && Visible && view != index)
            {
                reveal = 0;
                transition.Restart();
                easing.Start();
            }
            view = index; resetSelection = true;
            Redraw();
        }

        public void FocusView() { views[view].Focus(); }

        // The sheet's keyboard stops in visual order: the views, the list, the decision text and the answer buttons.
        public Control[] Stops()
        {
            List<Control> stops = new List<Control>(views);
            stops.AddRange(new Control[] { technical, rows, note, accept, refuse, defer, openReport, earlier, later, pageBack, pageForward });
            return stops.ToArray();
        }

        // Called on the UI thread with a snapshot read on a worker, and the live facts of this moment. Nothing is written here.
        public void Present(PanelSnapshot latest, LiveFacts facts)
        {
            snapshot = latest; live = facts ?? new LiveFacts();
            if (snapshot == null || snapshot.Generation != answeredGeneration) answered = false;   // a new state: the answer is judged again
            PanelDecision current = Current();
            chosenId = current == null ? "" : current.Id;
            gate = home.Length == 0 ? "CutBridge is not configured: answers are read-only." : PanelDecisions.Gate(snapshot, snapshot != null && snapshot.OwnerAlive, live.Token, live.Revision);
            Redraw();
        }

        // The decision the window shows: the one chosen with Previous or Next, or the first one when that one is no longer asked.
        private PanelDecision Current()
        {
            if (snapshot == null || snapshot.Decisions.Count == 0) return null;
            return snapshot.Decisions[IndexOf(chosenId)];
        }

        private int IndexOf(string id)
        {
            int index = snapshot == null ? -1 : snapshot.Decisions.FindIndex(delegate(PanelDecision item) { return item.Id == id; });
            return index < 0 ? 0 : index;
        }

        // Previous and Next move one decision at a time; nothing is answered by moving.
        private void Step(int delta)
        {
            if (snapshot == null || snapshot.Decisions.Count == 0) return;
            chosenId = snapshot.Decisions[Math.Max(0, Math.Min(snapshot.Decisions.Count - 1, IndexOf(chosenId) + delta))].Id;
            notice = "";
            Redraw();
        }

        // Previous and Next page of the shortlist; the list keeps its place within the page, and nothing is written.
        private void Page(int delta)
        {
            shortlistPage += delta;
            Redraw();
        }

        private string RefusedReason(string id)
        {
            if (snapshot == null) return null;
            foreach (PanelRefusal refusal in snapshot.Refusals) if (refusal.Id == id) return refusal.Reason;
            return null;
        }

        private static string KindWord(string kind)
        {
            switch (kind)
            {
                case "question": return "Brief question";
                case "pick": return "Shortlist pick";
                case "plan_unit": return "Plan unit";
                case "repair": return "Repair";
                default: return "Decision";
            }
        }

        private void StyleTabs()
        {
            for (int n = 0; n < views.Length; n++)
            {
                views[n].BackColor = n == view ? you : well;
                views[n].ForeColor = n == view ? Readable(you) : ink;
                views[n].FlatAppearance.MouseOverBackColor = n == view ? you : back;
                views[n].FlatAppearance.MouseDownBackColor = n == view ? you : back;
            }
        }

        private void Redraw()
        {
            int pages = snapshot == null ? 1 : PanelViews.ShortlistPages(snapshot);
            shortlistPage = Math.Max(0, Math.Min(shortlistPage, pages - 1));
            List<ViewRow> visible = technical.Checked ? PanelViews.Rows(view, snapshot, live, DateTime.UtcNow, shortlistPage)
                : PanelViews.EditingRows(view, snapshot, live, DateTime.UtcNow, shortlistPage);
            ShowRows(visible);
            openReport.Visible = visible.Exists(delegate(ViewRow row) { return !string.IsNullOrEmpty(row.Open); });
            bool media = PanelViews.Names[view] == "media";
            pageBack.Enabled = pageForward.Enabled = media && snapshot != null && snapshot.Shortlist.Count > PanelViews.ShortlistPage;
            pageBack.Visible = pageForward.Visible = pageBack.Enabled;   // no shortlist to page: no dead buttons
            pageBack.Enabled = pageBack.Enabled && shortlistPage > 0;
            pageForward.Enabled = pageForward.Enabled && shortlistPage < pages - 1;
            PanelDecision current = Current();
            bool written = answered && current != null && current.Id == answeredId;
            bool open = current != null && gate == null && !written;
            accept.Enabled = refuse.Enabled = defer.Enabled = open;
            accept.Visible = refuse.Visible = defer.Visible = open;
            earlier.Visible = later.Visible = current != null && snapshot.Decisions.Count > 1;
            note.Text = NoteText(current);
            note.Visible = current != null || notice.Length > 0;
            answerRows.Visible = current != null || notice.Length > 0 || visible.Exists(delegate(ViewRow row) { return !string.IsNullOrEmpty(row.Open); }) || (media && pages > 1);
            StyleTabs();
            Fit();
            for (int number = 0; number < views.Length; number++)
            {
                views[number].Font = number == view ? bold : body;
                views[number].AccessibleDescription = number == view ? "Current view" : null;
            }
        }

        // Replaces the rows and keeps the place: the same row stays selected (or the row at the same position) and the scroll stays.
        internal void ShowRows(List<ViewRow> list)
        {
            int keep = resetSelection ? 0 : rows.SelectedIndex, top = resetSelection ? 0 : rows.TopIndex;
            string keepText = keep >= 0 && keep < rows.Items.Count ? ((ViewRow)rows.Items[keep]).Text : null;
            resetSelection = false;
            measuredWidth = rows.Width;
            rows.BeginUpdate();
            try
            {
                rows.Items.Clear();
                foreach (ViewRow row in list) rows.Items.Add(row);
            }
            finally { rows.EndUpdate(); }
            if (list.Count == 0) return;
            int pick = Math.Min(Math.Max(keep, 0), list.Count - 1);
            if (keepText != null && (pick >= list.Count || list[pick].Text != keepText))
            {
                int found = list.FindIndex(delegate(ViewRow row) { return row.Text == keepText; });
                if (found >= 0) pick = found;
            }
            rows.SelectedIndex = pick;
            rows.TopIndex = Math.Min(top, list.Count - 1);
        }

        private string NoteText(PanelDecision current)
        {
            List<string> lines = new List<string>();
            bool written = answered && current != null && current.Id == answeredId;
            if (written) lines.Add("Answer written: " + answerWord + ". The agent applies it only if the workspace, the proposal and the project revision still match.");
            if (current == null) { if (notice.Length == 0) lines.Add("No decision is open."); }
            else
            {
                lines.Add("Decision " + (IndexOf(current.Id) + 1) + " of " + snapshot.Decisions.Count + "    /    " + current.Question);
                if (current.Default.Length > 0 && (technical.Checked || current.Default != "not assumed")) lines.Add("Proposed default: " + current.Default + ". Nothing is applied until you answer.");
            }
            string refused = current == null ? null : RefusedReason(current.Id);
            if (refused != null) lines.Add("Refused: " + refused + ". A new state lets you answer again; the refused file stays on disk.");
            if (gate != null && !written && current != null)
                lines.Add(technical.Checked ? gate : "Read only. Ask for a project refresh in chat before answering.");
            if (snapshot != null)
                foreach (KeyValuePair<string, long> left in snapshot.LeftOut)
                    lines.Add(left.Value + " more " + KindWord(left.Key).ToLowerInvariant() + " not listed: answer the shown ones first.");
            if (notice.Length > 0) lines.Add(notice);
            return string.Join(Environment.NewLine, lines);
        }

        // Written once per answer file (never replaced); a refused answer is given again under a new name. A second click on the
        // same written answer, or a stale snapshot, writes nothing.
        private void Write(string answer)
        {
            PanelDecision current = Current();
            if (current == null || gate != null || (answered && current.Id == answeredId)) return;
            string json = PanelDecisions.Json(current.Id, snapshot.WorkspaceId, current.Proposal, snapshot.ProjectRevision, snapshot.StateDigest, answer, DateTime.UtcNow);
            string reason = null;
            if (json == null || !PanelDecisions.WriteOnce(Path.Combine(home, "panel", "decisions"), current.Id, json, out reason))
            {
                notice = reason ?? "The answer is not in the expected form; nothing was written.";
                Redraw();
                return;
            }
            if (Answered != null) Answered(PanelDecisions.Digest(json));
            answered = true; answeredId = current.Id; answeredGeneration = snapshot.Generation; notice = "";
            answerWord = answer == "accept" ? "Accept" : answer == "refuse" ? "Refuse" : "Later";
            Redraw();
        }

        private ViewRow SelectedRow()
        {
            return rows.SelectedIndex >= 0 && rows.SelectedIndex < rows.Items.Count ? rows.Items[rows.SelectedIndex] as ViewRow : null;
        }

        // The only action a row can start: its own report, validated again at the click. Always enabled: a disabled flat button
        // draws grey text that is unreadable on the dark sheet, so a row without a report says so here instead.
        private void OpenSelected()
        {
            ViewRow row = SelectedRow();
            if (row == null || row.Open == null)
            {
                notice = "This row has no report.";
                Redraw();
                return;
            }
            try { PanelPaths.Open(row.Open); notice = "Report started: " + Path.GetFileName(row.Open) + "."; }
            catch (Exception error) { notice = "The report was not opened: " + error.Message; }
            Redraw();
        }

        private void MeasureRow(object sender, MeasureItemEventArgs e)
        {
            // Measured as if the scroll bar were there: it may appear after the row was measured. Windows draws no row taller than 255 pixels.
            e.ItemHeight = Math.Min(255, RowHeight((ViewRow)rows.Items[e.Index], rows.Width - SystemInformation.VerticalScrollBarWidth - S(4)));
        }

        // In a narrow list the status word goes under the text: beside it, the text would wrap every few letters.
        private static bool Stacked(int width) { return width < S(260); }

        // Long text wraps in full; the status word takes its own column at the right. The list scrolls and draws only visible rows.
        private int RowHeight(ViewRow row, int width)
        {
            int inner = Math.Max(S(60), width - S(36));
            bool stacked = Stacked(width);
            int statusWidth = row.Status.Length == 0 || stacked ? 0 : TextRenderer.MeasureText(row.Status, body, new Size(int.MaxValue, int.MaxValue), Wrap).Width + S(16);
            int textHeight = TextRenderer.MeasureText(row.Text, row.Head ? bold : body, new Size(Math.Max(S(40), inner - statusWidth), int.MaxValue), Wrap).Height;
            if (stacked && row.Status.Length > 0) textHeight += body.Height + S(2);
            int detailHeight = row.Detail.Length == 0 ? 0 : TextRenderer.MeasureText(row.Detail, body, new Size(inner, int.MaxValue), Wrap).Height + S(2);
            return textHeight + detailHeight + S(20);
        }

        private Color ToneColor(string tone)
        {
            switch (tone)
            {
                case "good": return good;
                case "attention": return attention;
                case "bad": return bad;
                case "you": return you;
                case "inferred": return muted;
                default: return ink;
            }
        }

        private void DrawRow(object sender, DrawItemEventArgs e)
        {
            if (e.Index < 0) return;
            ViewRow row = (ViewRow)rows.Items[e.Index];
            bool selected = (e.State & DrawItemState.Selected) != 0;
            using (SolidBrush fill = new SolidBrush(selected && rows.Focused ? selection : well)) e.Graphics.FillRectangle(fill, e.Bounds);   // the window's own selection, not the system's blue
            if (selected && rows.Focused)
                using (SolidBrush stripe = new SolidBrush(row.Head ? good : muted)) e.Graphics.FillRectangle(stripe, e.Bounds.Left, e.Bounds.Top + S(10), S(3), e.Bounds.Height - S(20));
            Rectangle bounds = new Rectangle(e.Bounds.X + S(16), e.Bounds.Y + S(10), e.Bounds.Width - S(32), e.Bounds.Height - S(20));
            int shift = (int)((1 - reveal) * S(16));
            bounds.X += shift;
            bounds.Width = Math.Max(1, bounds.Width - shift);
            bool stacked = Stacked(e.Bounds.Width);
            int statusWidth = row.Status.Length == 0 || stacked ? 0 : TextRenderer.MeasureText(row.Status, body, new Size(int.MaxValue, int.MaxValue), Wrap).Width + S(16);
            Font textFont = row.Head ? bold : body;
            int textHeight = TextRenderer.MeasureText(row.Text, textFont, new Size(Math.Max(S(40), bounds.Width - statusWidth), int.MaxValue), Wrap).Height;
            TextRenderer.DrawText(e.Graphics, row.Text, textFont, new Rectangle(bounds.X, bounds.Y, Math.Max(S(40), bounds.Width - statusWidth), textHeight), selected && rows.Focused ? selectedInk : row.Head ? good : ink, Wrap | TextFormatFlags.Left);
            if (row.Status.Length > 0 && stacked)
            {
                TextRenderer.DrawText(e.Graphics, row.Status, body, new Rectangle(bounds.X, bounds.Y + textHeight, bounds.Width, body.Height + S(2)),
                    selected && rows.Focused ? selectedInk : ToneColor(row.Tone), TextFormatFlags.Left | TextFormatFlags.NoPrefix | TextFormatFlags.NoPadding);
                textHeight += body.Height + S(2);
            }
            else if (row.Status.Length > 0)
                TextRenderer.DrawText(e.Graphics, row.Status, body, new Rectangle(bounds.Right - statusWidth + S(16), bounds.Y, statusWidth - S(16), body.Height + S(2)),
                    selected && rows.Focused ? selectedInk : ToneColor(row.Tone), TextFormatFlags.Right | TextFormatFlags.NoPrefix | TextFormatFlags.NoPadding);
            if (row.Detail.Length > 0)
                TextRenderer.DrawText(e.Graphics, row.Detail, body, new Rectangle(bounds.X, bounds.Y + textHeight + S(2), bounds.Width, bounds.Bottom - bounds.Y - textHeight - S(2)),
                    selected && rows.Focused ? selectedInk : muted, Wrap | TextFormatFlags.Left);
            if (row.Meter >= 0)
            {
                int x = bounds.Left, y = e.Bounds.Bottom - S(5), w = bounds.Width;
                using (SolidBrush track = new SolidBrush(back)) e.Graphics.FillRectangle(track, x, y, w, S(3));
                using (SolidBrush progress = new SolidBrush(row.From > 0 ? you : good))
                    e.Graphics.FillRectangle(progress, x + (int)(row.From * w), y, (int)(row.Meter * w * reveal), S(3));
            }
            if (rows.Focused) e.DrawFocusRectangle();
        }
    }
}
