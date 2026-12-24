// The review panel's read model (lot N1) and the typed answers it writes (lot N9). Pure: no VEGAS, no WinForms, so the harness
// PanelStateTests.cs runs it offline. The Python side publishes <mailbox>\panel\state.json (cutbridge/panel.py); this file reads it
// and checks it. Nothing here derives an approval from the snapshot: an answer is only ever written while the gate allows it.
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Text;
using System.Text.RegularExpressions;
using System.Web.Script.Serialization;

namespace CutBridge.VegasConnector
{
    internal enum PanelStatus { Absent, Malformed, Stale, Mismatch, Ready }

    internal sealed class PanelQuestion
    {
        public string Id = "", Question = "", Proposal = "", Default = "";
    }

    internal sealed class PanelActivity
    {
        public long Seq;
        public string Kind = "", Utc = "";
    }

    // One published row of a view. Unknown kinds and tones read as a plain row (neutral).
    internal sealed class PanelRow
    {
        public string Kind = "row", Text = "", Detail = "", Tag = "", Tone = "neutral", Open;
        public string Revision;                      // a plan preview's forecast revision (null: not a preview); "" when none was recorded
    }

    internal sealed class PanelView
    {
        public readonly List<PanelRow> Rows = new List<PanelRow>();
        public bool Cut;                             // more rows were published than the panel keeps
    }

    // One decision the person can answer now (a brief question, a shortlist pick, a plan unit or a repair), as the Python writer lists it.
    internal sealed class PanelDecision
    {
        public string Id = "", Kind = "", Target = "", Question = "", Proposal = "", Default = "";
    }

    // An answer on disk that this state refused, with the reason the agent would give.
    internal sealed class PanelRefusal
    {
        public string Id = "", Reason = "";
    }

    internal sealed class PanelSnapshot
    {
        public PanelStatus Status = PanelStatus.Absent;
        public string Reason = "";
        public bool Superseded;                      // an older generation than one shown: the window keeps the newer state and logs it once
        public long Generation;
        public string WorkspaceId = "", WorkspaceName = "";
        public string ProjectToken, ProjectRevision;
        public string StateDigest;                   // what the person is shown; an answer carries it back (null: not published)
        public DateTime PublishedUtc;
        public long OwnerPid;
        public string OwnerKind = "";
        public string Title, Mode, Request;          // Request holds the user's own words, shown apart from inferences
        public long JournalEntries;
        public string MediaState = "absent", PlanState = "absent", ReviewState = "absent";
        public string NextWho = "none", NextAction, NextWhy;
        public List<KeyValuePair<string, long>> Documents = new List<KeyValuePair<string, long>>();
        public List<PanelQuestion> Questions = new List<PanelQuestion>();
        public List<PanelActivity> Activity = new List<PanelActivity>();
        public bool Historical;                      // an old snapshot is labelled as such, never as current
        public bool OwnerAlive;                      // set by the reader thread (PanelDecisions.OwnerAlive), never by Parse
        public bool ViewsPublished;                  // false: an older publisher, which the panel says in words
        public readonly Dictionary<string, PanelView> Views = new Dictionary<string, PanelView>();
        public readonly List<PanelDecision> Decisions = new List<PanelDecision>();     // every decision the person can answer, in published order
        public readonly Dictionary<string, long> LeftOut = new Dictionary<string, long>();   // per kind: decisions the writer's caps dropped
        public readonly List<PanelRefusal> Refusals = new List<PanelRefusal>();
        public readonly List<PanelRow> Shortlist = new List<PanelRow>();   // the published shortlist, kept whole for paging (at most 100 rows)
        public long ShortlistTotal;
    }

    internal static class PanelState
    {
        public const int MaxBytes = 256 * 1024;      // the Python writer's limit (cutbridge/panel.py MAX_BYTES): one number on both sides
        public const int StaleSeconds = 120;         // older than this: shown as stale, its answers are refused
        public const int FutureSeconds = 5;
        public const int MaxQuestions = 8, MaxActivity = 20, MaxDocuments = 16;
        public const int MaxDecisions = 24, MaxKinds = 8, MaxRefusals = 8;   // the writer lists at most 23 decisions (WANTED caps) and 8 refusals
        public const int MaxShortlist = 100;                                // SHORTLIST_ROWS in cutbridge/panel.py
        public const int MaxText = 600;

        static readonly Regex WorkspaceId = new Regex("^[a-z0-9][a-z0-9_]{0,39}$");
        static readonly Regex Revision = new Regex("^[0-9a-f]{16}$");
        static readonly Regex Token = new Regex("^[0-9a-f]{32}$");
        static readonly Regex Digest = new Regex("^[0-9a-f]{64}$");

        // A missing file is Absent; an unreadable or oversize one is Malformed. Nothing is read before its size is known.
        public static PanelSnapshot Read(string path, DateTime nowUtc, string liveToken)
        {
            FileInfo info = new FileInfo(path);
            if (!info.Exists) return Make(PanelStatus.Absent, "No review state yet: the workspace has not been published.");
            if (info.Length > MaxBytes) return Make(PanelStatus.Malformed, "The review state is larger than 256 KiB and was not read.");
            string text;
            try
            {
                // Bounded read: at most MaxBytes + 1 bytes, so a file that grows after the size check above is still refused.
                byte[] buffer = new byte[MaxBytes + 1];
                int filled = 0;
                using (FileStream stream = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
                {
                    int count;
                    while (filled < buffer.Length && (count = stream.Read(buffer, filled, buffer.Length - filled)) > 0) filled += count;
                }
                if (filled > MaxBytes) return Make(PanelStatus.Malformed, "The review state is larger than 256 KiB and was not read.");
                using (StreamReader reader = new StreamReader(new MemoryStream(buffer, 0, filled), Encoding.UTF8))
                {
                    text = reader.ReadToEnd();
                }
            }
            catch (IOException error) { return Make(PanelStatus.Malformed, "The review state could not be read (" + error.GetType().Name + ")."); }
            catch (UnauthorizedAccessException error) { return Make(PanelStatus.Malformed, "The review state could not be read (" + error.GetType().Name + ")."); }
            return Newest(Parse(text, nowUtc, liveToken));
        }

        static readonly object ShownLock = new object();
        static string shownWorkspace;
        static long shownGeneration = -1, shownOwner = -1;

        // The writer's generation only grows per publisher and workspace: a state older than one already shown for them is superseded.
        internal static PanelSnapshot Newest(PanelSnapshot snapshot)
        {
            if (snapshot.Status != PanelStatus.Ready) return snapshot;
            lock (ShownLock)
            {
                if (snapshot.WorkspaceId == shownWorkspace && snapshot.OwnerPid == shownOwner && snapshot.Generation < shownGeneration)
                {
                    snapshot.Status = PanelStatus.Stale;
                    snapshot.Superseded = true;
                    snapshot.Reason = "An older review state (generation " + snapshot.Generation + ") was ignored; generation " + shownGeneration + " stays on screen.";
                    return snapshot;
                }
                shownWorkspace = snapshot.WorkspaceId;
                shownOwner = snapshot.OwnerPid;
                shownGeneration = snapshot.Generation;
            }
            return snapshot;
        }

        public static PanelSnapshot Parse(string text, DateTime nowUtc, string liveToken)
        {
            if (text == null || Encoding.UTF8.GetByteCount(text) > MaxBytes) return Make(PanelStatus.Malformed, "The review state is larger than 256 KiB.");
            Dictionary<string, object> root;
            try
            {
                root = new JavaScriptSerializer { MaxJsonLength = MaxBytes, RecursionLimit = 8 }.Deserialize<Dictionary<string, object>>(text);
            }
            catch (ArgumentException) { return Make(PanelStatus.Malformed, "The review state is not valid JSON."); }
            catch (InvalidOperationException) { return Make(PanelStatus.Malformed, "The review state is not valid JSON."); }
            if (root == null) return Make(PanelStatus.Malformed, "The review state is empty.");

            long version;
            if (!Whole(Get(root, "v"), out version) || version != 1) return Make(PanelStatus.Malformed, "Unsupported review state version.");
            PanelSnapshot snapshot = new PanelSnapshot { Status = PanelStatus.Ready };
            Dictionary<string, object> workspace = Get(root, "workspace") as Dictionary<string, object>;
            if (workspace == null || !(Get(workspace, "id") is string) || !WorkspaceId.IsMatch((string)Get(workspace, "id")))
                return Make(PanelStatus.Malformed, "The review state names no valid workspace.");
            snapshot.WorkspaceId = (string)Get(workspace, "id");
            snapshot.WorkspaceName = Bounded(Get(workspace, "name") as string, 120) ?? "";

            if (!Whole(Get(root, "generation"), out snapshot.Generation) || snapshot.Generation < 0) return Make(PanelStatus.Malformed, "The review state has no generation.");

            DateTimeOffset published;
            if (!(Get(root, "published_utc") is string) || !DateTimeOffset.TryParse((string)Get(root, "published_utc"), CultureInfo.InvariantCulture,
                DateTimeStyles.AssumeUniversal | DateTimeStyles.AdjustToUniversal, out published))
                return Make(PanelStatus.Malformed, "The review state has no publication time.");
            snapshot.PublishedUtc = published.UtcDateTime;
            double age = (nowUtc - snapshot.PublishedUtc).TotalSeconds;
            if (age < -FutureSeconds) return Make(PanelStatus.Malformed, "The review state was published in the future.");
            if (age > StaleSeconds) snapshot.Status = PanelStatus.Stale;

            Dictionary<string, object> project = Get(root, "project") as Dictionary<string, object>;
            if (project != null)
            {
                string token = Get(project, "token") as string, revision = Get(project, "revision") as string;
                snapshot.ProjectToken = token != null && Token.IsMatch(token) ? token : null;
                snapshot.ProjectRevision = revision != null && Revision.IsMatch(revision) ? revision : null;
            }
            string stateDigest = Get(root, "state_digest") as string;
            snapshot.StateDigest = stateDigest != null && Digest.IsMatch(stateDigest) ? stateDigest : null;
            if (snapshot.ProjectToken != null && liveToken != null && snapshot.ProjectToken != liveToken && snapshot.Status == PanelStatus.Ready)
                snapshot.Status = PanelStatus.Mismatch;

            Dictionary<string, object> owner = Get(root, "owner") as Dictionary<string, object>;
            if (owner != null)
            {
                long pid;
                if (Whole(Get(owner, "pid"), out pid)) snapshot.OwnerPid = pid;
                snapshot.OwnerKind = Bounded(Get(owner, "kind") as string, 16) ?? "";
            }
            snapshot.Historical = snapshot.Status == PanelStatus.Stale;

            Dictionary<string, object> overview = Get(root, "overview") as Dictionary<string, object>;
            if (overview != null)
            {
                snapshot.Title = Bounded(Get(overview, "title") as string, 160);
                long entries;
                if (Whole(Get(overview, "journal_entries"), out entries)) snapshot.JournalEntries = entries;
                Dictionary<string, object> counts = Get(overview, "documents") as Dictionary<string, object>;
                if (counts != null)
                    foreach (KeyValuePair<string, object> pair in counts)
                    {
                        long count;
                        if (snapshot.Documents.Count < MaxDocuments && Whole(pair.Value, out count))
                            snapshot.Documents.Add(new KeyValuePair<string, long>(Bounded(pair.Key, 40), count));
                    }
            }
            Dictionary<string, object> direction = Get(root, "direction") as Dictionary<string, object>;
            if (direction != null)
            {
                snapshot.Mode = Bounded(Get(direction, "mode") as string, 40);
                snapshot.Request = Bounded(Get(direction, "request") as string, MaxText);
            }
            snapshot.MediaState = State(root, "media");
            snapshot.PlanState = State(root, "plan");
            snapshot.ReviewState = State(root, "review");

            Dictionary<string, object> next = Get(root, "next") as Dictionary<string, object>;
            if (next != null)
            {
                snapshot.NextWho = Bounded(Get(next, "who") as string, 16) ?? "none";
                snapshot.NextAction = Bounded(Get(next, "action") as string, MaxText);
                snapshot.NextWhy = Bounded(Get(next, "why") as string, MaxText);
            }

            foreach (object item in Items(Get(root, "questions")))
            {
                Dictionary<string, object> entry = item as Dictionary<string, object>;
                if (entry == null || snapshot.Questions.Count >= MaxQuestions) continue;
                PanelQuestion question = new PanelQuestion
                {
                    Id = Bounded(Get(entry, "id") as string, 40) ?? "",
                    Question = Bounded(Get(entry, "question") as string, 300) ?? "",
                    Proposal = Bounded(Get(entry, "proposal") as string, 40) ?? "",
                    Default = Bounded(Get(entry, "default") as string, 200) ?? "",
                };
                snapshot.Questions.Add(question);
            }
            foreach (object item in Items(Get(root, "decisions_wanted")))
            {
                Dictionary<string, object> entry = item as Dictionary<string, object>;
                if (entry == null || snapshot.Decisions.Count >= MaxDecisions) continue;
                PanelDecision decision = new PanelDecision
                {
                    Id = Bounded(Get(entry, "id") as string, 40) ?? "",
                    Kind = Bounded(Get(entry, "kind") as string, 16) ?? "",
                    Target = Bounded(Get(entry, "target") as string, 200) ?? "",
                    Question = Bounded(Get(entry, "question") as string, 300) ?? "",
                    Proposal = Bounded(Get(entry, "proposal") as string, 40) ?? "",
                    Default = Bounded(Get(entry, "default") as string, 200) ?? "",
                };
                if (decision.Id.Length > 0 && decision.Proposal.Length > 0) snapshot.Decisions.Add(decision);
            }
            Dictionary<string, object> left = Get(root, "left_out") as Dictionary<string, object>;
            if (left != null)
                foreach (KeyValuePair<string, object> pair in left)
                {
                    long count;
                    if (snapshot.LeftOut.Count < MaxKinds && Whole(pair.Value, out count)) snapshot.LeftOut[Bounded(pair.Key, 16)] = count;
                }
            Dictionary<string, object> shortlist = Get(root, "shortlist") as Dictionary<string, object>;
            if (shortlist != null)
            {
                Whole(Get(shortlist, "total"), out snapshot.ShortlistTotal);
                foreach (object item in Items(Get(shortlist, "rows")))
                {
                    Dictionary<string, object> entry = item as Dictionary<string, object>;
                    if (entry == null || snapshot.Shortlist.Count >= MaxShortlist) continue;
                    snapshot.Shortlist.Add(new PanelRow
                    {
                        Text = Bounded(Get(entry, "text") as string, MaxText) ?? "",
                        Detail = Bounded(Get(entry, "detail") as string, MaxText) ?? "",
                        Tag = Bounded(Get(entry, "tag") as string, 40) ?? "",
                        Tone = ToneOf(Get(entry, "tone") as string),
                    });
                }
            }
            foreach (object item in Items(Get(root, "refused")))
            {
                Dictionary<string, object> entry = item as Dictionary<string, object>;
                if (entry == null || snapshot.Refusals.Count >= MaxRefusals) continue;
                snapshot.Refusals.Add(new PanelRefusal { Id = Bounded(Get(entry, "id") as string, 40) ?? "", Reason = Bounded(Get(entry, "reason") as string, 200) ?? "" });
            }
            foreach (object item in Items(Get(root, "activity")))
            {
                Dictionary<string, object> entry = item as Dictionary<string, object>;
                if (entry == null || snapshot.Activity.Count >= MaxActivity) continue;
                PanelActivity activity = new PanelActivity { Kind = Bounded(Get(entry, "kind") as string, 40) ?? "", Utc = Bounded(Get(entry, "utc") as string, 40) ?? "" };
                Whole(Get(entry, "seq"), out activity.Seq);
                snapshot.Activity.Add(activity);
            }
            Dictionary<string, object> views = Get(root, "views") as Dictionary<string, object>;
            snapshot.ViewsPublished = views != null;
            if (views != null)
                foreach (string name in PanelViews.Names) snapshot.Views[name] = ReadView(Get(views, name));
            return snapshot;
        }

        static PanelView ReadView(object value)
        {
            PanelView view = new PanelView();
            foreach (object item in Items(value))
            {
                Dictionary<string, object> entry = item as Dictionary<string, object>;
                if (entry == null) continue;
                if (view.Rows.Count >= PanelViews.MaxRows) { view.Cut = true; break; }
                string open = Get(entry, "open") as string;
                view.Rows.Add(new PanelRow
                {
                    Kind = (Get(entry, "k") as string) == "head" ? "head" : "row",
                    Text = Bounded(Get(entry, "text") as string, MaxText) ?? "",
                    Detail = Bounded(Get(entry, "detail") as string, MaxText) ?? "",
                    Tag = Bounded(Get(entry, "tag") as string, 40) ?? "",
                    Tone = ToneOf(Get(entry, "tone") as string),
                    Open = open != null && open.Length <= 260 ? open : null,     // a long path is refused, not cut
                    Revision = Bounded(Get(entry, "revision") as string, 64),
                });
            }
            return view;
        }

        static readonly string[] Tones = { "neutral", "good", "attention", "bad", "you", "inferred" };
        static string ToneOf(string tone) { return tone != null && Array.IndexOf(Tones, tone) >= 0 ? tone : "neutral"; }

        public static string Bounded(string value, int limit)
        {
            if (value == null) return null;
            return value.Length <= limit ? value : value.Substring(0, limit) + "...";
        }

        static PanelSnapshot Make(PanelStatus status, string reason)
        {
            return new PanelSnapshot { Status = status, Reason = reason, Historical = status == PanelStatus.Stale };
        }

        static object Get(Dictionary<string, object> map, string key)
        {
            object value;
            return map != null && map.TryGetValue(key, out value) ? value : null;
        }

        static IEnumerable<object> Items(object value)
        {
            System.Collections.IEnumerable list = value as System.Collections.IEnumerable;
            if (list == null || value is string) yield break;
            foreach (object item in list) yield return item;
        }

        static string State(Dictionary<string, object> root, string key)
        {
            Dictionary<string, object> section = Get(root, key) as Dictionary<string, object>;
            return section == null ? "absent" : Bounded(Get(section, "state") as string, 16) ?? "absent";
        }

        // Whole numbers only: a fraction, a text or a boolean is not a count.
        static bool Whole(object value, out long result)
        {
            result = 0;
            if (value is int) { result = (int)value; return true; }
            if (value is long) { result = (long)value; return true; }
            if (value is decimal)
            {
                decimal number = (decimal)value;
                if (number != decimal.Truncate(number)) return false;
                result = (long)number;
                return true;
            }
            if (value is double)
            {
                double number = (double)value;
                if (number != Math.Floor(number) || Math.Abs(number) > 9e15) return false;
                result = (long)number;
                return true;
            }
            return false;
        }
    }

    // One display row: a heading, or a row with a status word beside its text, a second line of detail and an optional report.
    internal sealed class ViewRow
    {
        public bool Head;
        public double From, Meter = -1;
        public string Text = "", Status = "", Detail = "", Tone = "neutral", Open;
    }

    // The connector's own facts, read on the UI thread by BridgeWindow. They describe this process now, so they are labelled live.
    internal sealed class LiveFacts
    {
        public bool Running, Connected, Busy, Awaiting, External;   // Connected: running with a recent heartbeat
        public string ActionName = "", Dialog = "", Token, Revision;
        public string ProtectionState = "unknown", ProtectionGeneration = "", ProtectionRules = "", ProtectionDetail = "";
        public double Percent = -1;
        public DateTime JobStartedUtc = DateTime.MinValue;
        public readonly List<LiveJob> History = new List<LiveJob>();
    }

    internal sealed class LiveJob
    {
        public string Id = "", Name = "", Error = "", Declined;
        public DateTime Started, Ended;
        public bool Ok;
    }

    // The rows of each review view (lot N2 to N8). Pure: published rows and live facts in, display rows out.
    internal static class PanelViews
    {
        public static readonly string[] Names = { "overview", "media", "direction", "plan", "review", "activity" };
        public static readonly string[] Labels = { "Home", "Media", "Brief", "Timeline", "Checks", "History" };
        public const int MaxRows = 200, MaxJobs = 20;
        static readonly Regex LocalPath = new Regex(@"[A-Za-z]:\\[^\s""']*|\\\\[^\s""']*|/[^\s""'/]{2,}");

        public static string StatusWord(PanelStatus status)
        {
            switch (status)
            {
                case PanelStatus.Ready: return "Ready";
                case PanelStatus.Stale: return "Stale (historical)";
                case PanelStatus.Mismatch: return "Different project";
                case PanelStatus.Malformed: return "Malformed";
                default: return "Not published";
            }
        }

        public const int ShortlistPage = 20;   // rows per shortlist page: SHORTLIST in cutbridge/panel.py

        public static int ShortlistPages(PanelSnapshot s) { return Math.Max(1, (s.Shortlist.Count + ShortlistPage - 1) / ShortlistPage); }

        public static List<ViewRow> Rows(int view, PanelSnapshot s, LiveFacts live, DateTime nowUtc, int shortlistPage = 0)
        {
            string name = Names[view];
            if (live == null) live = new LiveFacts();
            List<ViewRow> rows = new List<ViewRow>();
            if (name == "overview") { Head(rows, "Live now, in this VEGAS session"); LiveRows(rows, live, nowUtc); }
            if (name == "activity") { Head(rows, "Live jobs, newest first"); JobRows(rows, live); }
            if (s == null || s.Status == PanelStatus.Absent || s.Status == PanelStatus.Malformed)
            {
                PanelStatus status = s == null ? PanelStatus.Absent : s.Status;
                Head(rows, "Published state");
                Add(rows, "Review state: " + StatusWord(status), s == null ? "No review state yet: the workspace has not been published." : s.Reason, StatusWord(status),
                    status == PanelStatus.Malformed ? "bad" : "attention");
                Add(rows, "Connector controls above still work. Open a workspace with cutbridge_direction and make a change to publish it.", "", "", "neutral");
                return rows;
            }
            if (s.Status != PanelStatus.Ready)
                Add(rows, "The published rows below are not current.", "", StatusWord(s.Status), s.Status == PanelStatus.Stale ? "attention" : "bad");
            if (name == "overview") StateRows(rows, s, live, nowUtc);
            if (!s.ViewsPublished)
            {
                Add(rows, "This CutBridge publishes no review views: it is an older publisher. Update CutBridge to see this view.", "The live facts above are still current.", "Missing", "attention");
                return rows;
            }
            PanelView published;
            if (!s.Views.TryGetValue(name, out published)) published = new PanelView();
            bool stale = false;
            foreach (PanelRow row in published.Rows)
            {
                // A preview is current only at the live revision it was forecast at; no live read (null) or an unknown one claims nothing.
                bool old = name == "plan" && row.Revision != null && row.Revision != live.Revision;
                stale |= old;
                rows.Add(new ViewRow { Head = row.Kind == "head", Text = row.Text, Detail = row.Detail, Status = old ? "stale" : row.Tag, Tone = old ? "attention" : row.Tone, Open = row.Open });
            }
            if (stale) Add(rows, "A plan preview above is stale: the project changed since it was forecast.", "Live revision: " + (live.Revision ?? "not read yet") + ". Preview again before any action.", "stale", "attention");
            if (published.Cut) Add(rows, "More rows were published than the panel shows: the first " + MaxRows + " are listed.", "", "", "neutral");
            if (published.Rows.Count == 0) Add(rows, "Nothing published for this view yet.", "", "", "neutral");
            if (name == "media" && s.Shortlist.Count > 0) ShortlistRows(rows, s, shortlistPage);
            return rows;
        }

        // One page of the published shortlist: Previous and Next page move through it (the sheet clamps the page number).
        // Keep the full diagnostic rows available. The editing view never changes answers or the source snapshot.
        internal static List<ViewRow> EditingRows(int view, PanelSnapshot s, LiveFacts live, DateTime now, int page)
        {
            List<ViewRow> result = new List<ViewRow>();
            string name = Names[view];
            bool empty = s == null || s.Status == PanelStatus.Absent || s.Status == PanelStatus.Malformed;
            if (!empty && (s.Status != PanelStatus.Ready || s.Historical))
                Add(result, s.Status == PanelStatus.Mismatch ? "These notes belong to another project" : "These notes may be out of date",
                    "Ask your assistant to refresh the edit before making a decision.", "Read only", "attention");
            if (view == 0)
            {
                if (!empty && !string.IsNullOrEmpty(s.Title))
                {
                    Head(result, "Last shared edit");
                    Add(result, s.Title, s.Request ?? "", "", "you");
                }
                Head(result, "Your next step");
                if (empty)
                    Add(result, "Start with a folder of clips", "In chat, tell your assistant where the footage is and what to make. Try “Make a 30-second vertical highlight reel. Show me the best moments first.”", "", "you");
                else if (s.Status != PanelStatus.Ready || s.Historical)
                    Add(result, "Refresh the edit in chat", "Ask your assistant to read the open project and share a new summary.", "", "attention");
                else if (s.PlanState == "unknown")
                    Add(result, "Ask for a fresh summary in chat", "Part of the recorded edit could not be read.", "", "attention");
                else if (s.Decisions.Count > 0)
                    Add(result, "Review the question below", "Answer in chat or use the controls below when available.", s.Decisions.Count + " pending", "attention");
                else if (s.PlanState == "absent")
                    Add(result, "Request a first cut", "Ask your assistant to suggest a sequence from the footage.", "", "neutral");
                else
                    Add(result, "Check the latest edit", "Open Timeline to see the sequence. Ask for changes in chat before exporting.", "", "neutral");
                if (empty || s.PlanState == "absent")
                {
                    Head(result, "Editing in VEGAS");
                    Add(result, "01    Choose the footage", "Media shows which files were analysed and which moments made the shortlist.", "", "neutral");
                    Add(result, "02    Describe the cut", "Use Brief to check the length, style and moments you asked to keep.", "", "neutral");
                    Add(result, "03    Watch and refine", "Play the timeline in VEGAS. Open Checks for issues with the picture or sound.", "", "neutral");
                }
                if (live != null)
                {
                    Head(result, "Timeline protection");
                    Add(result, live.ProtectionState == "none" ? "No locked sections" : "Protected sections",
                        live.ProtectionState == "none" ? "Ask your assistant to lock any part you want to keep unchanged." : live.ProtectionRules,
                        ProtectionWord(live.ProtectionState), ProtectionTone(live.ProtectionState));
                }
            }
            if (empty && view != 5)
            {
                if (s != null && s.Status == PanelStatus.Malformed)
                    Add(result, "The edit notes could not be read", "Ask your assistant for a fresh project summary.", "Read only", "bad");
                else if (view != 0)
                    Add(result, "No " + Labels[view].ToLowerInvariant() + " yet", "Ask your assistant to share the edit from your chat.", "", "neutral");
                return result;
            }
            bool summary = false;
            List<ViewRow> alerts = new List<ViewRow>();
            double duration = 0;
            foreach (ViewRow r in Rows(view, s, live, now, page))
            {
                if (view == 0)
                {
                    // What could not be read, and changes whose result is not known, are never left out, wherever they are published.
                    bool unresolved = r.Text.StartsWith("Unresolved jobs: ") && r.Text != "Unresolved jobs: 0";
                    if (unresolved)
                    {
                        r.Text = "Changes in VEGAS without a known result: " + r.Text.Substring(17);
                        r.Detail = "Open History, then ask your assistant to check them.";
                        r.Status = "Review";
                    }
                    if (unresolved || !r.Head && r.Status == "unknown") { alerts.Add(r); continue; }
                    if (r.Head && r.Text == "Freshness") summary = true;
                    if (r.Head && r.Text == "Next step") summary = false;
                    if (!summary) continue;
                    if (r.Text == "Freshness") continue;
                    if (r.Text == "Urgent") r.Text = "Needs attention";
                    if (r.Text.Contains("plan(s) recorded") || r.Text.StartsWith("0 source(s)") || r.Text == "No audit recorded") continue;
                    if (r.Text.StartsWith("Plan ") && r.Text.Contains("stale input"))
                    {
                        if (result.Exists(x => x.Text == "Some edit plans need updating")) continue;
                        r.Text = "Some edit plans need updating";
                        r.Detail = "Ask your assistant to check the source files and refresh the plans before continuing.";
                        r.Status = "Review";
                    }
                }
                if (r.Text == "The published rows below are not current.") continue;
                if (name == "activity")
                {
                    if (r.Text == "Published state" || r.Text == "Journal" || r.Text.StartsWith("#")) break;
                    if (Regex.IsMatch(r.Text, @"^Job [a-f0-9]{8}: ")) { r.Text = "Background task"; r.Detail = ""; }
                    if (r.Text.StartsWith("CLI:") || r.Text.StartsWith("Last journal")) continue;
                    if (r.Text == "Jobs and last verified revision") { r.Text = "Other tasks"; }
                    if (r.Text.StartsWith("VEGAS runs one job")) continue;
                    if (r.Text.StartsWith("Last verified revision") || r.Status == "next" && r.Text.StartsWith("Read back done")) continue;
                    if (r.Text == "Live jobs, newest first") r.Text = "Recent changes in VEGAS";
                    if (r.Text == "Executions") r.Text = "Saved edit history";
                    r.Text = Regex.Replace(r.Text, @" #[0-9a-f]{8}$", "");
                    if (r.Text.StartsWith("Unit ") && r.Text.Contains(" of plan "))
                    {
                        r.Text = "Timeline edit";
                        int failure = r.Detail.IndexOf("; failure: ");
                        if (failure >= 0) { r.Detail = r.Detail.Substring(failure + 11); result.Add(r); continue; }
                        r.Detail = r.Detail.Contains("rollback available") ? "Undo was available when this edit was saved." : "";
                    }
                }
                if (name == "media")
                {
                    if (r.Text == "Coverage by level") r.Text = "What has been checked";
                    if (r.Text == "Failed or unreadable spans") r.Text = "Files to review";
                    if (r.Text.EndsWith(": nothing measured")) { r.Text = r.Text.Replace(": nothing measured", ""); r.Detail = "Ask for an analysis of this file."; r.Status = "Unchecked"; }
                    Match coverage = Regex.Match(r.Text, @"^(metadata|signal|evidence|semantic): ([\d.]+) s covered, ([\d.]+) s missing; (\d+)");
                    if (coverage.Success)
                    {
                        string level = coverage.Groups[1].Value;
                        r.Text = level == "metadata" ? "File information" : level == "signal" ? "Picture and sound" : level == "evidence" ? "Visual review" : "Transcripts";
                        double measured, missing;
                        if (coverage.Groups[4].Value == "0" && Number(coverage.Groups[2].Value, out measured) && Number(coverage.Groups[3].Value, out missing) && measured + missing > 0)
                            r.Meter = measured / (measured + missing);
                        r.Detail = coverage.Groups[2].Value + " s checked   /   " + coverage.Groups[3].Value + " s left in measured files";
                        r.Status = coverage.Groups[4].Value == "0" ? "" : coverage.Groups[4].Value + " files unchecked";
                    }
                    if (r.Text.EndsWith(" source(s) current")) { r.Text = r.Text.Replace(" source(s) current", " files available"); r.Status = ""; }
                }
                if (name == "direction")
                {
                    if (r.Status == "your words") r.Status = "";
                    if (r.Text.StartsWith("Mode: ") && r.Detail.Length == 0) r.Text = r.Text.Replace("Mode: ", "Editing mode · ");
                    if (r.Tone == "you" || r.Status == "inferred")
                    {
                        r.Detail = r.Detail.StartsWith("must ") ? "Required" : "";
                        result.Add(r);
                        continue;
                    }
                    if (r.Status == "open" && r.Detail.Contains("not assumed")) r.Detail = "Answer in chat to guide the edit.";
                    if (r.Text == "Preferences in force") r.Text = "Your preferences";
                }
                if (name == "plan")
                {
                    if (r.Head) duration = 0;
                    if (r.Text.StartsWith("Changed ") && r.Status == "recorded") continue;
                    if (r.Text.StartsWith("Step ") && r.Text.Contains(": ") && !r.Text.EndsWith(": "))
                    {
                        string action = r.Text.Substring(r.Text.IndexOf(": ") + 2).Replace('_', ' ');
                        if (r.Status == "step") continue;
                        r.Text = "Blocked · " + char.ToUpperInvariant(action[0]) + action.Substring(1);
                        r.Detail = "";
                    }
                    if (r.Text.StartsWith("Unit ")) r.Text = Regex.Replace(r.Text, @"^Unit ([0-9]{1,6}): .*", m => "Edit group " + (long.Parse(m.Groups[1].Value) + 1));
                    if (r.Text.StartsWith("Duration "))
                    {
                        Number(r.Text.Split(' ')[1], out duration);
                        r.Text = Regex.Replace(r.Text, @"\b([0-9]{1,10})/([1-9][0-9]{0,9}) fps", m => (double.Parse(m.Groups[1].Value) / double.Parse(m.Groups[2].Value)).ToString("0.##") + " fps");
                    }
                    Match chapter = Regex.Match(r.Text, @"^[\w]+: ([\w ]+), ([\d.]+)-([\d.]+) s$");
                    if (chapter.Success)
                    {
                        string role = chapter.Groups[1].Value;
                        r.Text = role == "hook" ? "Opening" : role == "climax" ? "Highlight" : role.Replace('_', ' ');
                        r.Status = chapter.Groups[2].Value + " – " + chapter.Groups[3].Value + " s";
                        if (r.Detail == role || r.Detail == role.Replace('_', ' ')) r.Detail = "";
                        r.Text = char.ToUpperInvariant(r.Text[0]) + r.Text.Substring(1);
                        double start, end;
                        if (duration > 0 && Number(chapter.Groups[2].Value, out start) && Number(chapter.Groups[3].Value, out end)
                            && start >= 0 && end > start && end <= duration)
                        {
                            r.From = start / duration;
                            r.Meter = (end - start) / duration;
                        }
                    }
                }
                if (name == "review")
                {
                    if (r.Head && (r.Text == "Audit" || r.Text.StartsWith("Audit "))) r.Text = "Picture and sound";
                    if (r.Text.StartsWith("No audit recorded")) { r.Text = "No quality check yet"; r.Detail = "Ask your assistant to check the exported video."; }
                    if (r.Text == "Repair proposals") r.Text = "Suggested fixes";
                    if (r.Text.StartsWith("Local report for audit ")) r.Text = "Open the quality report";
                }
                if (r.Status == "unresolved" && (r.Text.StartsWith("{") || r.Text.StartsWith("["))) r.Text = "See technical details for this change.";
                if (r.Status != "your words" && (r.Detail.StartsWith("{") || r.Detail.StartsWith("["))) r.Detail = "";
                if (name == "plan" && r.Text.StartsWith("Last preview: unit "))
                {
                    string verdict = r.Text.Substring(r.Text.LastIndexOf(' ') + 1);
                    if (r.Status == "recorded") r.Status = verdict;
                    r.Text = "Latest preview";
                    if (r.Status == "stale") r.Detail = "The timeline changed. Ask for another preview.";
                    else r.Detail = "See Technical details for the full list of changes.";
                }
                if (r.Detail == "A partial forecast is never a safe projection.") r.Detail = "Some changes still need to be checked in VEGAS.";
                if (r.Text.StartsWith("A plan preview above is stale")) r.Detail = "Ask for a new preview before applying changes.";
                if (r.Text.StartsWith("Forecast coverage:")) r.Text = r.Text.Replace("Forecast coverage:", "Preview results");
                r.Text = r.Text.Replace("step(s)", "steps").Replace("check(s)", "checks");
                r.Detail = r.Detail.Replace("step(s)", "steps");
                if (r.Status == "recorded" || r.Status == "none" || r.Status == "step" || r.Status == "absent") r.Status = "";
                if (r.Head && result.Count > 0 && result[result.Count - 1].Text == "Suggested fixes")
                    Add(result, "No fixes suggested yet", "", "", "neutral");
                result.Add(r);
            }
            if (alerts.Count > 0)
            {
                result.RemoveAll(x => x.Text == "No urgent item recorded");
                int at = result.FindIndex(x => x.Head && x.Text == "Needs attention");
                if (at < 0) { Head(result, "Needs attention"); at = result.Count - 1; }
                result.InsertRange(at + 1, alerts);
            }
            return result;
        }

        static bool Number(string value, out double result)
        {
            return double.TryParse(value, NumberStyles.AllowDecimalPoint, CultureInfo.InvariantCulture, out result) && !double.IsInfinity(result);
        }

        static void ShortlistRows(List<ViewRow> rows, PanelSnapshot s, int page)
        {
            int pages = ShortlistPages(s), first = Math.Max(0, Math.Min(page, pages - 1)) * ShortlistPage, last = Math.Min(s.Shortlist.Count, first + ShortlistPage);
            Head(rows, "Shortlist page " + (first / ShortlistPage + 1) + " of " + pages + ", rows " + (first + 1) + " to " + last + " of " + s.Shortlist.Count);
            for (int index = first; index < last; index++)
                rows.Add(new ViewRow { Text = s.Shortlist[index].Text, Detail = s.Shortlist[index].Detail, Status = s.Shortlist[index].Tag, Tone = s.Shortlist[index].Tone });
        }

        static void StateRows(List<ViewRow> rows, PanelSnapshot s, LiveFacts live, DateTime nowUtc)
        {
            Head(rows, "Published state");
            Add(rows, "Review state, generation " + s.Generation + (s.Historical ? ", not current" : ""), "Workspace " + s.WorkspaceName + " (" + s.WorkspaceId + ")",
                StatusWord(s.Status), StatusTone(s.Status));
            double age = Math.Max(0, (nowUtc - s.PublishedUtc).TotalSeconds);
            Add(rows, "Published " + Span(age) + " ago", "Answers are refused when the state is older than " + PanelState.StaleSeconds + " s.",
                s.Status == PanelStatus.Stale ? "Stale" : "", s.Status == PanelStatus.Stale ? "attention" : "neutral");
            Add(rows, "Owner " + (s.OwnerKind.Length == 0 ? "unknown" : s.OwnerKind) + (s.OwnerPid > 0 ? ", process " + s.OwnerPid : ""),
                s.OwnerAlive ? "The process is running." : "The process is not running: answers are read-only.", s.OwnerAlive ? "Running" : "Not running", s.OwnerAlive ? "good" : "attention");
            string gate = PanelDecisions.Gate(s, s.OwnerAlive, live.Token, live.Revision);
            if (s.Questions.Count == 0) Add(rows, "Answers: no question is open.", "", "", "neutral");
            else Add(rows, gate == null ? "Answers: open." : "Answers: read-only.", gate ?? "", gate == null ? "Open" : "Read-only", gate == null ? "good" : "attention");
            Add(rows, "Next (" + s.NextWho + "): " + (s.NextAction ?? "nothing pending"), s.NextWhy ?? "", "", s.NextWho == "user" ? "you" : "neutral");
        }

        static void LiveRows(List<ViewRow> rows, LiveFacts live, DateTime nowUtc)
        {
            Add(rows, "Connector: " + (live.Running ? (live.Connected ? "running" : "running, no heartbeat") : "stopped"),
                live.Running ? (live.Connected ? "Agents can reach VEGAS." : "No recent heartbeat: VEGAS may be closed or busy. Agents cannot be sure it answers.") : "Agents cannot reach VEGAS until Start is pressed.",
                live.Running ? (live.Connected ? "Running" : "Unconfirmed") : "Stopped", live.Running && live.Connected ? "good" : live.Running ? "attention" : "neutral");
            Add(rows, live.Token != null ? "Project read: token " + ShortId(live.Token) : "No project read yet", "",
                live.Token != null ? "Read" : "Missing", live.Token != null ? "good" : "attention");
            Add(rows, live.Revision != null ? "Last read revision " + live.Revision : "No revision read yet", "A command that names another revision is refused.",
                live.Revision != null ? "Read" : "Missing", live.Revision != null ? "good" : "attention");
            string detail = live.ProtectionRules + (live.ProtectionDetail.Length > 0 ? ". " + live.ProtectionDetail : "");
            Add(rows, "Protection: " + live.ProtectionState + (live.ProtectionGeneration.Length > 0 ? ", generation " + live.ProtectionGeneration : ""), detail,
                ProtectionWord(live.ProtectionState), ProtectionTone(live.ProtectionState));
            if (live.Awaiting) Add(rows, "A render waits for your answer in the tally above.", "Export or refuse it there. Agents wait.", "Waiting", "attention");
            else if (live.Busy)
            {
                string elapsed = Span(live.JobStartedUtc == DateTime.MinValue ? 0 : (nowUtc - live.JobStartedUtc).TotalSeconds);
                string percent = live.Percent >= 0 ? ", " + ((int)Math.Round(live.Percent)).ToString(CultureInfo.InvariantCulture) + " %" : "";
                Add(rows, "Running " + live.ActionName + ", " + elapsed + percent, "", "Busy", "neutral");
            }
            else if (live.Running && live.Connected) Add(rows, "No command is running.", "", "Ready", "good");
            if (live.Dialog.Length > 0) Add(rows, "VEGAS has the dialog \"" + live.Dialog + "\" open.", "Agents wait until it is closed.", "Blocked", "attention");
            if (live.External) Add(rows, "VEGAS is rendering or loading on its own.", "Agents wait until it is done.", "Busy", "attention");
        }

        static void JobRows(List<ViewRow> rows, LiveFacts live)
        {
            Add(rows, "Last verified revision: " + (live.Revision ?? "none read"), "", "", "neutral");
            Add(rows, "VEGAS runs one job at a time.", "Agents listed above share it: several agents never mean several jobs.", "", "neutral");
            if (live.History.Count == 0) { Add(rows, "No job in this session yet.", "", "", "neutral"); return; }
            for (int index = live.History.Count - 1, shown = 0; index >= 0 && shown < MaxJobs; index--, shown++)
            {
                LiveJob job = live.History[index];
                string id = ShortId(job.Id);
                string detail = "started " + job.Started.ToString("HH:mm:ss", CultureInfo.InvariantCulture) + " UTC, took " + Span((job.Ended - job.Started).TotalSeconds)
                    + (job.Error.Length > 0 ? ". " + Mask(job.Error) : "");
                Add(rows, job.Name + (id.Length > 0 ? " #" + id : ""), detail, job.Ok ? "Done" : job.Declined != null ? "Declined" : "Failed",
                    job.Ok ? "good" : job.Declined != null ? "attention" : "bad");
            }
        }

        // Paths in error text stay out of the panel: a job's failure is shown without the file names it mentions.
        static string Mask(string text) { return PanelState.Bounded(LocalPath.Replace(text, "<path>"), 160); }

        static string ShortId(string id) { return id == null ? "" : id.Length > 8 ? id.Substring(0, 8) : id; }

        static string Span(double seconds)
        {
            seconds = Math.Max(0, seconds);
            return seconds < 60 ? ((long)seconds).ToString(CultureInfo.InvariantCulture) + " s" : ((long)(seconds / 60)).ToString(CultureInfo.InvariantCulture) + " min";
        }

        static string ProtectionWord(string state)
        {
            switch (state)
            {
                case "enforced": return "Enforced";
                case "none": return "None";
                case "unverified": return "Unverified";
                case "violated": return "Violated";
                default: return "Unknown";
            }
        }

        static string ProtectionTone(string state)
        {
            switch (state)
            {
                case "enforced": return "good";
                case "none": return "neutral";
                case "violated": return "bad";
                default: return "attention";
            }
        }

        static string StatusTone(PanelStatus status) { return status == PanelStatus.Ready ? "good" : status == PanelStatus.Stale ? "attention" : "bad"; }

        static void Head(List<ViewRow> rows, string text) { rows.Add(new ViewRow { Head = true, Text = text }); }

        static void Add(List<ViewRow> rows, string text, string detail, string status, string tone)
        {
            rows.Add(new ViewRow { Text = text ?? "", Detail = detail ?? "", Status = status ?? "", Tone = tone });
        }
    }

    // What a row's "Open report" button may start: an existing .html file on a fixed local drive, named by its full path.
    internal static class PanelPaths
    {
        public static bool IsLocalReport(string path, out string reason)
        {
            reason = null;
            try
            {
                if (string.IsNullOrEmpty(path) || path.Length > 260) reason = "The report path is missing or too long.";
                else if (!Path.IsPathRooted(path) || path.StartsWith(@"\\", StringComparison.Ordinal) || path.StartsWith("//", StringComparison.Ordinal)) reason = "The report is not on a local drive.";
                else if (!string.Equals(Path.GetFullPath(path), path, StringComparison.OrdinalIgnoreCase)) reason = "The report path is not a plain full path.";
                else if (!string.Equals(Path.GetExtension(path), ".html", StringComparison.OrdinalIgnoreCase)) reason = "Only .html reports can be opened.";
                else if (!File.Exists(path)) reason = "The report does not exist any more.";
                else if (new DriveInfo(Path.GetPathRoot(path)).DriveType != DriveType.Fixed) reason = "The report is not on a fixed local drive.";
                else if ((File.GetAttributes(path) & FileAttributes.ReparsePoint) != 0) reason = "The report is a link, so it is not opened.";
            }
            catch (Exception) { reason = "The report cannot be checked."; }
            return reason == null;
        }

        // Starts the report with the shell. Throws with the reason when the check fails.
        public static void Open(string path)
        {
            string reason;
            if (!IsLocalReport(path, out reason)) throw new InvalidOperationException(reason);
            using (System.Diagnostics.Process.Start(new System.Diagnostics.ProcessStartInfo(path) { UseShellExecute = true })) { }
        }
    }

    // The gate for a typed answer and the file the connector writes for it. An answer is written once per decision.
    internal static class PanelDecisions
    {
        public static readonly string[] Answers = { "accept", "refuse", "defer" };
        static readonly Regex Id = new Regex("^dec_[0-9a-f]{12}$");
        static readonly Regex Hex16 = new Regex("^[0-9a-f]{16}$");
        static readonly Regex Workspace = new Regex("^[a-z0-9][a-z0-9_]{0,39}$");
        static readonly Regex Hex64 = new Regex("^[0-9a-f]{64}$");

        // Null when an answer may be written; otherwise the reason it is read-only, for the panel to show.
        public static string Gate(PanelSnapshot snapshot, bool ownerAlive, string liveToken, string liveRevision)
        {
            if (snapshot == null || snapshot.Status == PanelStatus.Absent) return "Nothing is published for this workspace yet: answers are read-only.";
            if (snapshot.Status == PanelStatus.Malformed) return "The review state is malformed: answers are read-only.";
            if (snapshot.Status == PanelStatus.Stale) return "The review state is stale: publish it again before answering.";
            if (snapshot.Status == PanelStatus.Mismatch) return "The open VEGAS project differs from the one this state describes.";
            if (snapshot.StateDigest == null) return "The review state has no digest: publish it again before answering.";
            if (!ownerAlive) return "No live CutBridge owner published this state: answers are read-only.";
            if (liveToken == null) return "VEGAS is not connected: open Tools > Extensions > CutBridge.";
            if (snapshot.ProjectToken == null || snapshot.ProjectRevision == null) return "No project revision is recorded: read the project again.";
            if (liveRevision == null || liveRevision != snapshot.ProjectRevision) return "The project changed since this question was asked.";
            return null;
        }

        // The JSON the connector writes, or null when an input is not in its expected form (nothing is written then).
        public static string Json(string id, string workspace, string proposal, string revision, string stateDigest, string answer, DateTime utc)
        {
            if (!Id.IsMatch(id ?? "") || !Workspace.IsMatch(workspace ?? "") || !Hex16.IsMatch(proposal ?? "") || !Hex16.IsMatch(revision ?? "")) return null;
            if (!Hex64.IsMatch(stateDigest ?? "") || Array.IndexOf(Answers, answer) < 0) return null;
            return "{\"id\":\"" + id + "\",\"workspace\":\"" + workspace + "\",\"proposal\":\"" + proposal + "\",\"revision\":\"" + revision
                + "\",\"state\":\"" + stateDigest + "\",\"answer\":\"" + answer + "\",\"utc\":\"" + utc.ToUniversalTime().ToString("yyyy-MM-dd'T'HH:mm:ss.fff'Z'", CultureInfo.InvariantCulture) + "\"}";
        }

        // SHA-256 of an answer file, as lower-case hex: the file holds exactly these bytes.
        public static string Digest(string json)
        {
            using (System.Security.Cryptography.SHA256 sha = System.Security.Cryptography.SHA256.Create())
                return BitConverter.ToString(sha.ComputeHash(new UTF8Encoding(false).GetBytes(json))).Replace("-", "").ToLowerInvariant();
        }

        // Writes the answer as <folder>\<id>.json, never replacing one: the whole answer goes to a temporary file first, then a move
        // onto a name that exists fails. A refused answer is given again as <id>.2.json .. <id>.9.json, which the writer reads.
        public static bool WriteOnce(string folder, string id, string json, out string reason)
        {
            reason = null;
            if (json == null || !Id.IsMatch(id ?? "")) { reason = "The answer is not in the expected form; nothing was written."; return false; }
            Directory.CreateDirectory(folder);
            string temp = Path.Combine(folder, id + "." + Guid.NewGuid().ToString("N") + ".tmp");
            try
            {
                using (FileStream stream = new FileStream(temp, FileMode.CreateNew, FileAccess.Write, FileShare.None))
                using (StreamWriter writer = new StreamWriter(stream, new UTF8Encoding(false)))
                {
                    writer.Write(json);
                }
                for (int attempt = 1; attempt <= 9; attempt++)
                {
                    string path = Path.Combine(folder, attempt == 1 ? id + ".json" : id + "." + attempt + ".json");
                    try
                    {
                        File.Move(temp, path);   // never replaces: an existing answer makes the move fail
                        return true;
                    }
                    catch (IOException)
                    {
                        if (!File.Exists(path)) throw;
                    }
                }
                reason = "Nine answers were already written for this decision; none was applied again.";
                return false;
            }
            catch (IOException error)
            {
                reason = "The answer could not be written (" + error.GetType().Name + "); nothing was recorded.";
                return false;
            }
            finally
            {
                try { if (File.Exists(temp)) File.Delete(temp); }
                catch (IOException) { }
                catch (UnauthorizedAccessException) { }
            }
        }

        // Live owner: the publishing process still exists (a one-shot CLI that has exited leaves a readable but unowned state).
        public static bool OwnerAlive(long pid)
        {
            if (pid <= 0 || pid > int.MaxValue) return false;
            try
            {
                using (System.Diagnostics.Process process = System.Diagnostics.Process.GetProcessById((int)pid))
                {
                    return !process.HasExited;
                }
            }
            catch (ArgumentException) { return false; }
            catch (InvalidOperationException) { return false; }
            catch (System.ComponentModel.Win32Exception) { return false; }   // access denied: not seen as running, so answers stay read-only
        }
    }
}
