// Offline checks for PanelState.cs: snapshot parsing, bounds, staleness, mismatch, the answer gate and write-once files.
// Compiled and run by scripts/Test-Vegas.ps1 (no VEGAS). Fixtures use the shape cutbridge/panel.py publishes.
using System;
using System.Collections.Generic;
using System.IO;
using System.Text;

namespace CutBridge.VegasConnector
{
    internal static class PanelStateTests
    {
        static int failures;
        static readonly DateTime Now = new DateTime(2026, 12, 23, 10, 0, 0, DateTimeKind.Utc);
        const string Token = "0123456789abcdef0123456789abcdef";
        const string Revision = "0123456789abcdef";
        const string StateDigest = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef";

        static void Check(bool condition, string label)
        {
            if (!condition)
            {
                failures++;
                Console.WriteLine("FAIL " + label);
            }
        }

        static string Snapshot(string published, string token, string revision, string extra)
        {
            return "{\"v\":1,\"generation\":7,\"workspace\":{\"id\":\"direction\",\"name\":\"direction\"},\"project\":{\"token\":" + Quote(token)
                + ",\"revision\":" + Quote(revision) + "},\"published_utc\":\"" + published + "\",\"owner\":{\"pid\":4242,\"kind\":\"mcp\"},"
                + "\"overview\":{\"title\":\"Trailer\",\"documents\":{\"brief\":2,\"plan\":1},\"journal_entries\":9},"
                + "\"media\":{\"state\":\"absent\"},\"direction\":{\"mode\":\"guided\",\"request\":\"Trailer 45 s.\",\"source\":\"user\"},"
                + "\"plan\":{\"state\":\"present\",\"id\":\"plan_x\"},\"review\":{\"state\":\"absent\"},"
                + "\"activity\":[{\"seq\":9,\"kind\":\"put\",\"utc\":\"2026-12-23T09:59:00.000Z\"}],"
                + "\"next\":{\"who\":\"user\",\"action\":\"Answer: Music?\",\"why\":\"open question\"},"
                + "\"questions\":[{\"id\":\"dec_0123456789ab\",\"question\":\"Music?\",\"proposal\":\"0123456789abcdef\",\"default\":null,\"origin\":\"agent\",\"options\":[\"accept\",\"refuse\",\"defer\"]}],"
                + "\"state_digest\":\"" + StateDigest + "\",\"decisions_wanted\":[]" + extra + "}";
        }

        static string Quote(string value)
        {
            return value == null ? "null" : "\"" + value + "\"";
        }

        static string Fresh(string extra = "")
        {
            return Snapshot("2026-12-23T09:59:30.000Z", Token, Revision, extra);
        }

        static void ParsingAndStatus()
        {
            PanelSnapshot ready = PanelState.Parse(Fresh(), Now, Token);
            Check(ready.Status == PanelStatus.Ready, "fresh snapshot is ready");
            Check(ready.Generation == 7 && ready.WorkspaceId == "direction", "generation and workspace read");
            Check(ready.Questions.Count == 1 && ready.Questions[0].Question == "Music?", "questions read");
            Check(ready.Request == "Trailer 45 s." && ready.Mode == "guided", "user words and mode read");
            Check(ready.Documents.Count == 2 && ready.JournalEntries == 9, "counts read");
            Check(ready.NextWho == "user" && ready.PlanState == "present", "next and sections read");

            Check(PanelState.Parse("{\"v\":2}", Now, Token).Status == PanelStatus.Malformed, "unknown version is malformed");
            Check(PanelState.Parse("{not json", Now, Token).Status == PanelStatus.Malformed, "invalid JSON is malformed");
            Check(PanelState.Parse("", Now, Token).Status == PanelStatus.Malformed, "empty text is malformed");
            Check(PanelState.Parse("[1,2]", Now, Token).Status == PanelStatus.Malformed, "a JSON array is malformed");
            Check(PanelState.Parse(Fresh().Replace("\"generation\":7", "\"generation\":7.5"), Now, Token).Status == PanelStatus.Malformed, "a fractional generation is malformed");
            Check(PanelState.Parse(Fresh().Replace("\"id\":\"direction\"", "\"id\":\"Bad Id\""), Now, Token).Status == PanelStatus.Malformed, "an invalid workspace id is malformed");
            Check(PanelState.Parse(Fresh().Replace("2026-12-23T09:59:30.000Z", "not a time"), Now, Token).Status == PanelStatus.Malformed, "a bad time is malformed");
            Check(PanelState.Newest(PanelState.Parse(Fresh(), Now, Token)).Status == PanelStatus.Ready, "the newest generation is current");
            Check(PanelState.Newest(PanelState.Parse(Fresh().Replace("\"generation\":7", "\"generation\":5"), Now, Token)).Status == PanelStatus.Stale,
                "an older generation of the same workspace is stale once a newer one was shown");
            PanelSnapshot superseded = PanelState.Newest(PanelState.Parse(Fresh().Replace("\"generation\":7", "\"generation\":5"), Now, Token));
            Check(superseded.Superseded && superseded.Reason.Contains("generation 5") && superseded.Reason.Contains("generation 7"), "an older state names the generation that stays on screen");
            Check(PanelState.Newest(PanelState.Parse(Fresh().Replace("\"generation\":7", "\"generation\":5").Replace("\"pid\":4242", "\"pid\":5151"), Now, Token)).Status == PanelStatus.Ready,
                "a new publisher of the same workspace starts its own sequence");
            Check(PanelState.Newest(PanelState.Parse(Fresh(), Now, Token)).Status == PanelStatus.Ready, "the generation on screen is current again");

            string future = Snapshot("2026-12-23T10:30:00.000Z", Token, Revision, "");
            Check(PanelState.Parse(future, Now, Token).Status == PanelStatus.Malformed, "a state published in the future is malformed");

            PanelSnapshot old = PanelState.Parse(Snapshot("2026-12-23T09:50:00.000Z", Token, Revision, ""), Now, Token);
            Check(old.Status == PanelStatus.Stale && old.Historical, "an old state is stale and historical, but still readable");
            Check(old.Questions.Count == 1, "a stale state keeps its content for reading");

            PanelSnapshot other = PanelState.Parse(Fresh(), Now, "ffffffffffffffffffffffffffffffff");
            Check(other.Status == PanelStatus.Mismatch, "a different live project is a mismatch");
            Check(PanelState.Parse(Fresh(), Now, null).Status == PanelStatus.Ready, "no live project does not make a snapshot a mismatch");
            Check(PanelState.Parse(Snapshot("2026-12-23T09:59:30.000Z", "xyz", "nothex", ""), Now, Token).ProjectToken == null, "a malformed token is dropped");
        }

        static void Bounds()
        {
            string longQuestion = new string('q', 5000);
            PanelSnapshot long1 = PanelState.Parse(Fresh().Replace("\"question\":\"Music?\"", "\"question\":\"" + longQuestion + "\""), Now, Token);
            Check(long1.Questions[0].Question.Length == 303 && long1.Questions[0].Question.EndsWith("..."), "a long question is cut to 300 characters");

            StringBuilder activity = new StringBuilder();
            for (int index = 0; index < 60; index++) activity.Append((index > 0 ? "," : "") + "{\"seq\":" + index + ",\"kind\":\"put\",\"utc\":\"x\"}");
            PanelSnapshot many = PanelState.Parse(Fresh().Replace("\"activity\":[{\"seq\":9,\"kind\":\"put\",\"utc\":\"2026-12-23T09:59:00.000Z\"}]", "\"activity\":[" + activity + "]"), Now, Token);
            Check(many.Activity.Count == PanelState.MaxActivity, "activity is capped at 20 rows");
            Check(many.Activity[19].Seq == 19, "the first 20 rows are kept in order");

            string oversize = "{\"v\":1,\"pad\":\"" + new string('x', PanelState.MaxBytes) + "\"}";
            Check(PanelState.Parse(oversize, Now, Token).Status == PanelStatus.Malformed, "a snapshot over 64 KiB is refused before parsing");
        }

        static void Files()
        {
            string folder = Path.Combine(Path.GetTempPath(), "cutbridge-panel-" + Guid.NewGuid().ToString("N"));
            Directory.CreateDirectory(folder);
            try
            {
                string path = Path.Combine(folder, "state.json");
                Check(PanelState.Read(path, Now, Token).Status == PanelStatus.Absent, "a missing state file is absent");
                File.WriteAllText(path, Fresh(), new UTF8Encoding(false));
                Check(PanelState.Read(path, Now, Token).Status == PanelStatus.Ready, "a state file is read");
                File.WriteAllText(path, new string('x', PanelState.MaxBytes + 1));
                Check(PanelState.Read(path, Now, Token).Status == PanelStatus.Malformed, "an oversize file is refused by its length");
                string unicode = Path.Combine(folder, "Vidéo été.json");
                File.WriteAllText(unicode, Fresh().Replace("Trailer", "Bande-annonce é"), new UTF8Encoding(false));
                Check(PanelState.Read(unicode, Now, Token).Title == "Bande-annonce é", "unicode text and a unicode path are read");
            }
            finally
            {
                Directory.Delete(folder, true);
            }
        }

        static void Gate()
        {
            PanelSnapshot ready = PanelState.Parse(Fresh(), Now, Token);
            Check(PanelDecisions.Gate(ready, true, Token, Revision) == null, "a live owner, the same project and revision allow an answer");
            Check(PanelDecisions.Gate(ready, false, Token, Revision) != null, "a closed owner makes answers read-only");
            Check(PanelDecisions.Gate(ready, true, null, Revision) != null, "a disconnected editor makes answers read-only");
            Check(PanelDecisions.Gate(ready, true, Token, "fedcba9876543210") != null, "a changed revision refuses an answer");
            Check(PanelDecisions.Gate(ready, true, Token, null) != null, "an unknown live revision refuses an answer");
            Check(PanelDecisions.Gate(PanelState.Parse(Snapshot("2026-12-23T09:50:00.000Z", Token, Revision, ""), Now, Token), true, Token, Revision) != null, "a stale state refuses an answer");
            Check(PanelDecisions.Gate(PanelState.Parse(Fresh(), Now, "ffffffffffffffffffffffffffffffff"), true, Token, Revision) != null, "a mismatched project refuses an answer");
            Check(PanelDecisions.Gate(PanelState.Parse("{\"v\":2}", Now, Token), true, Token, Revision) != null, "a malformed state refuses an answer");
            Check(PanelDecisions.Gate(PanelState.Parse(Snapshot("2026-12-23T09:59:30.000Z", Token, null, ""), Now, Token), true, Token, Revision) != null, "no recorded revision refuses an answer");
            Check(PanelDecisions.Gate(null, true, Token, Revision) != null, "no snapshot refuses an answer");
            Check(PanelState.Parse(Fresh(), Now, Token).StateDigest == StateDigest, "the state digest is read");
            Check(PanelState.Parse(Fresh().Replace(StateDigest, "xyz"), Now, Token).StateDigest == null, "a malformed state digest is dropped");
            Check(PanelDecisions.Gate(PanelState.Parse(Fresh().Replace("\"state_digest\":\"" + StateDigest + "\",", ""), Now, Token), true, Token, Revision) != null,
                  "a state without a digest refuses an answer");
        }

        static void Answers()
        {
            DateTime when = new DateTime(2026, 12, 23, 10, 0, 0, 250, DateTimeKind.Utc);
            string id = "dec_0123456789ab";
            string json = PanelDecisions.Json(id, "direction", "0123456789abcdef", Revision, StateDigest, "accept", when);
            Check(json == "{\"id\":\"dec_0123456789ab\",\"workspace\":\"direction\",\"proposal\":\"0123456789abcdef\",\"revision\":\"0123456789abcdef\",\"state\":\"" + StateDigest + "\",\"answer\":\"accept\",\"utc\":\"2026-12-23T10:00:00.250Z\"}", "the answer has exactly the typed fields");
            Check(PanelDecisions.Json("dec_0123456789AB", "direction", "0123456789abcdef", Revision, StateDigest, "accept", when) == null, "an uppercase decision id is refused");
            Check(PanelDecisions.Json(id, "direction", "0123456789abcdef", Revision, StateDigest, "yes", when) == null, "an unknown answer is refused");
            Check(PanelDecisions.Json(id, "Bad Space", "0123456789abcdef", Revision, StateDigest, "accept", when) == null, "a workspace id with a space is refused");
            Check(PanelDecisions.Json(id, "direction", "short", Revision, StateDigest, "accept", when) == null, "a short proposal is refused");
            Check(PanelDecisions.Json(id, "direction", "0123456789abcdef", Revision, null, "accept", when) == null, "an answer without the state digest is refused");
            Check(PanelDecisions.Json(id, "direction", "0123456789abcdef", Revision, "0123", "accept", when) == null, "a short state digest is refused");

            string folder = Path.Combine(Path.GetTempPath(), "cutbridge-answers-" + Guid.NewGuid().ToString("N"));
            try
            {
                string reason;
                Check(PanelDecisions.WriteOnce(folder, id, json, out reason) && reason == null, "the first answer is written");
                using (System.Security.Cryptography.SHA256 sha = System.Security.Cryptography.SHA256.Create())
                    Check(BitConverter.ToString(sha.ComputeHash(File.ReadAllBytes(Path.Combine(folder, id + ".json")))).Replace("-", "").ToLowerInvariant() == PanelDecisions.Digest(json),
                        "the digest the heartbeat lists is the digest of the file");
                string again = PanelDecisions.Json(id, "direction", "0123456789abcdef", Revision, StateDigest, "refuse", when);
                Check(PanelDecisions.WriteOnce(folder, id, again, out reason) && reason == null && File.Exists(Path.Combine(folder, id + ".2.json")),
                      "a second answer to the same decision is given again under the .2 name");
                Check(PanelDecisions.WriteOnce(folder, id, again, out reason) && File.Exists(Path.Combine(folder, id + ".3.json")), "a third answer takes .3");
                Check(File.ReadAllText(Path.Combine(folder, id + ".json"), Encoding.UTF8) == json, "the first answer stands on disk");
                Check(Directory.GetFiles(folder, "*.tmp").Length == 0, "no temporary answer is left behind");
                Check(!PanelDecisions.WriteOnce(folder, "../escape", json, out reason) && reason != null, "a path-like id writes nothing");
            }
            finally
            {
                if (Directory.Exists(folder)) Directory.Delete(folder, true);
            }
            Check(!PanelDecisions.OwnerAlive(0) && !PanelDecisions.OwnerAlive(-5), "a non-positive pid is not an owner");
            Check(PanelDecisions.OwnerAlive(System.Diagnostics.Process.GetCurrentProcess().Id), "this process is a live owner");
        }

        static string WithViews(string views)
        {
            return Fresh(",\"views\":" + views);
        }

        static void EditingView()
        {
            LiveFacts live = new LiveFacts { Token = Token, Revision = "aaaaaaaaaaaaaaaa", ProtectionState = "none" };
            PanelSnapshot sample = PanelState.Parse(Fresh(), Now, Token);
            sample.ViewsPublished = true;
            PanelView plan = new PanelView();
            plan.Rows.Add(new PanelRow { Text = "Duration 30.00 s at 30000/1001 fps, 1080x1920", Tag = "recorded" });
            plan.Rows.Add(new PanelRow { Text = "hook: hook, 0.00-5.00 s", Detail = "hook", Tag = "recorded" });
            plan.Rows.Add(new PanelRow { Text = "Step 0 of unit 0: add_clips", Detail = "{raw}", Tag = "step" });
            plan.Rows.Add(new PanelRow { Text = "Step 1 of unit 0: edit_event", Detail = "{raw}", Tag = "blocked", Tone = "bad" });
            sample.Views["plan"] = plan;
            var rows = PanelViews.EditingRows(3, sample, live, Now, 0);
            Check(rows.Exists(r => r.Text == "Opening" && Math.Abs(r.Meter - 1.0 / 6) < 0.001), "chapter uses its real time range");
            Check(rows.Exists(r => r.Status == "blocked") && !rows.Exists(r => r.Detail.Contains("{raw}")), "blockers stay visible without raw arguments");
            Check(PanelViews.Rows(3, sample, live, Now).Exists(r => r.Detail.Contains("{raw}")), "technical view retains command arguments");
            Check(!PanelViews.EditingRows(0, sample, live, Now, 0).Exists(r => r.Text.Contains(Token.Substring(0, 8))), "no token on home");
            Check(PanelViews.EditingRows(0, null, live, Now, 0).Exists(r => r.Text.Contains("folder")), "first launch offers an editing example");
            PanelView home = new PanelView();
            home.Rows.Add(new PanelRow { Text = "Unresolved jobs: 2", Tag = "jobs", Tone = "attention" });
            home.Rows.Add(new PanelRow { Kind = "head", Text = "Freshness" });
            home.Rows.Add(new PanelRow { Kind = "head", Text = "Urgent" });
            home.Rows.Add(new PanelRow { Text = "No urgent item recorded", Tag = "none", Tone = "good" });
            home.Rows.Add(new PanelRow { Kind = "head", Text = "Next step" });
            home.Rows.Add(new PanelRow { Text = "audit unavailable", Detail = "page 2 is missing", Tag = "unknown", Tone = "bad" });
            sample.Views["overview"] = home;
            rows = PanelViews.EditingRows(0, sample, live, Now, 0);
            Check(rows.Exists(r => r.Text == "Changes in VEGAS without a known result: 2") && rows.Exists(r => r.Text == "audit unavailable")
                && !rows.Exists(r => r.Text == "No urgent item recorded"), "home keeps what is not known, and does not call it calm");
            home.Rows.Clear();
            home.Rows.Add(new PanelRow { Text = "Recorded state could not be read", Tag = "unknown", Tone = "bad" });
            sample.PlanState = "unknown";
            rows = PanelViews.EditingRows(0, sample, live, Now, 0);
            Check(rows.Exists(r => r.Text == "Recorded state could not be read") && !rows.Exists(r => r.Text == "Check the latest edit"), "an unreadable state is not shown as ready");
            sample.Status = PanelStatus.Mismatch;
            Check(PanelViews.EditingRows(3, sample, live, Now, 0)[0].Status == "Read only", "a different project is explicitly read only");
        }

        static void Views()
        {
            Check(!PanelState.Parse(Fresh(), Now, Token).ViewsPublished, "a state without views is an older publisher");
            string json = "{\"overview\":[{\"k\":\"head\",\"text\":\"Trailer\"},{\"k\":\"row\",\"text\":\"Scene 1\",\"tag\":\"ready\",\"tone\":\"good\",\"detail\":\"d\","
                + "\"open\":\"C:\\\\x\\\\r.html\"},{\"k\":\"weird\",\"text\":\"w\",\"tone\":\"loud\"},7,{\"text\":\"no kind\"}],\"activity\":[]}";
            PanelSnapshot view = PanelState.Parse(WithViews(json), Now, Token);
            Check(view.ViewsPublished && view.Views["overview"].Rows.Count == 4, "published rows are read; a number is skipped, a row without a kind is a row");
            PanelRow head = view.Views["overview"].Rows[0], scene = view.Views["overview"].Rows[1], weird = view.Views["overview"].Rows[2];
            Check(head.Kind == "head" && head.Text == "Trailer", "a head is read as a head");
            Check(scene.Tag == "ready" && scene.Tone == "good" && scene.Detail == "d" && scene.Open == "C:\\x\\r.html", "tag, tone, detail and the report path are read");
            Check(weird.Kind == "row" && weird.Tone == "neutral", "an unknown kind and tone read as neutral text");
            Check(view.Views["activity"].Rows.Count == 0, "an empty view has no rows");

            PanelSnapshot longOpen = PanelState.Parse(WithViews("{\"overview\":[{\"k\":\"row\",\"text\":\"t\",\"open\":\"C:\\\\\\\\" + new string('a', 270) + ".html\"}]}"), Now, Token);
            Check(longOpen.Views["overview"].Rows[0].Open == null, "an over-long report path is refused, not cut");

            StringBuilder many = new StringBuilder("{\"overview\":[");
            for (int index = 0; index < 205; index++) many.Append((index > 0 ? "," : "") + "{\"k\":\"row\",\"text\":\"r" + index + "\"}");
            many.Append("]}");
            PanelSnapshot capped = PanelState.Parse(WithViews(many.ToString()), Now, Token);
            Check(capped.Views["overview"].Rows.Count == PanelViews.MaxRows && capped.Views["overview"].Cut, "more than 200 rows keep the first 200 and say so");
            Check(PanelViews.Rows(0, capped, new LiveFacts(), Now).Exists(row => row.Text.StartsWith("More rows were published", StringComparison.Ordinal)), "the cut is shown in the panel");
        }

        // A preview is current only at the live revision it was forecast at (lot N6): a hand change or an unread timeline makes it stale.
        static void Plans()
        {
            const string json = "{\"plan\":[{\"k\":\"row\",\"text\":\"Last preview\",\"tag\":\"recorded\",\"tone\":\"neutral\",\"revision\":\"" + Revision + "\"},"
                + "{\"k\":\"row\",\"text\":\"Plain row\",\"tag\":\"recorded\"}]}";
            PanelSnapshot plan = PanelState.Parse(WithViews(json), Now, Token);
            Check(plan.Views["plan"].Rows[0].Revision == Revision && plan.Views["plan"].Rows[1].Revision == null, "a preview's revision is read; a plain row has none");
            LiveFacts same = new LiveFacts { Revision = Revision }, moved = new LiveFacts { Revision = "fedcba9876543210" }, unread = new LiveFacts();
            List<ViewRow> current = PanelViews.Rows(3, plan, same, Now);
            Check(current.Exists(row => row.Text == "Last preview" && row.Status == "recorded") && !current.Exists(row => row.Status == "stale"),
                "a preview at the live revision is not stale");
            foreach (LiveFacts live in new[] { moved, unread })
            {
                List<ViewRow> old = PanelViews.Rows(3, plan, live, Now);
                Check(old.Exists(row => row.Text == "Last preview" && row.Status == "stale" && row.Tone == "attention"), "a preview is stale when the live revision differs or is unread");
                Check(old.Exists(row => row.Text.StartsWith("A plan preview above is stale", StringComparison.Ordinal)), "the stale preview is said in words");
                Check(old.Exists(row => row.Text == "Plain row" && row.Status == "recorded"), "a row without a revision keeps its own tag");
            }
            Check(!PanelViews.Rows(3, plan, same, Now).Exists(row => row.Text.StartsWith("A plan preview above is stale", StringComparison.Ordinal)), "no stale note while the revision matches");
        }

        static void Rows()
        {
            LiveFacts live = new LiveFacts { Running = true, Connected = true, Token = Token, Revision = Revision, ProtectionState = "enforced", ProtectionRules = "2 rule(s)", ProtectionGeneration = "7" };
            List<ViewRow> absent = PanelViews.Rows(0, null, new LiveFacts(), Now);
            Check(absent.Exists(row => row.Status == "Not published" && row.Tone == "attention"), "no state is said to be not published");
            Check(!absent.Exists(row => row.Status == "Ready"), "no state never looks ready");

            PanelSnapshot stale = PanelState.Parse(Snapshot("2026-12-23T09:50:00.000Z", Token, Revision, ""), Now, Token);
            List<ViewRow> old = PanelViews.Rows(0, stale, live, Now);
            Check(old.Exists(row => row.Status == "Stale (historical)" && row.Tone == "attention"), "a stale state is said to be stale");
            Check(!old.Exists(row => row.Status == "Open"), "a stale state never offers open answers");

            PanelSnapshot other = PanelState.Parse(Fresh(), Now, "ffffffffffffffffffffffffffffffff");
            Check(PanelViews.Rows(0, other, live, Now).Exists(row => row.Status == "Different project" && row.Tone == "bad"), "a foreign project is said to differ");

            List<ViewRow> stopped = PanelViews.Rows(0, PanelState.Parse(Fresh(), Now, Token), new LiveFacts(), Now);
            Check(stopped.Exists(row => row.Text == "Connector: stopped" && row.Status == "Stopped"), "a stopped connector is shown as stopped");
            Check(!stopped.Exists(row => row.Text == "Connector: stopped" && row.Status == "Running"), "a stopped connector never reads as running");

            PanelSnapshot ready = PanelState.Parse(Fresh(), Now, Token);
            ready.OwnerAlive = true;   // the reader thread sets this; Parse never does
            Check(PanelViews.Rows(1, ready, live, Now).Exists(row => row.Text.Contains("older publisher")), "a view missing from the state says the publisher is older");
            Check(PanelViews.Rows(0, ready, live, Now).Exists(row => row.Text == "Answers: open." && row.Status == "Open"), "a ready state with a question shows open answers");

            LiveFacts busy = new LiveFacts { Running = true, Connected = true, Busy = true, ActionName = "Render", Percent = 62, JobStartedUtc = Now.AddSeconds(-41), Token = Token, Revision = Revision };
            Check(PanelViews.Rows(0, ready, busy, Now).Exists(row => row.Text == "Running Render, 41 s, 62 %"), "a running job is shown with its elapsed time and percent");
            LiveFacts waiting = new LiveFacts { Running = true, Connected = true, Busy = true, Awaiting = true, Token = Token, Revision = Revision };
            Check(PanelViews.Rows(0, ready, waiting, Now).Exists(row => row.Status == "Waiting"), "a render waiting for approval is shown as waiting");
            LiveFacts external = new LiveFacts { Running = true, Connected = true, External = true, Dialog = "Missing Media", Token = Token, Revision = Revision };
            List<ViewRow> blocked = PanelViews.Rows(0, ready, external, Now);
            Check(blocked.Exists(row => row.Status == "Blocked") && blocked.Exists(row => row.Status == "Busy" && row.Tone == "attention"), "a VEGAS dialog and VEGAS's own work block agents and say so");

            LiveFacts jobs = new LiveFacts { Running = true, Revision = Revision };
            jobs.History.Add(new LiveJob { Id = "0123456789abcdef0123456789abcdef", Name = "Render", Error = "failed at C:" + System.IO.Path.DirectorySeparatorChar + "Users" + System.IO.Path.DirectorySeparatorChar + "Name" + System.IO.Path.DirectorySeparatorChar + "clip.mp4", Started = Now, Ended = Now.AddSeconds(5) });
            jobs.History.Add(new LiveJob { Id = "fedcba9876543210fedcba9876543210", Name = "Render", Declined = "refused", Started = Now, Ended = Now });
            jobs.History.Add(new LiveJob { Id = "11111111222222223333333344444444", Name = "Add clips", Ok = true, Started = Now, Ended = Now });
            List<ViewRow> activity = PanelViews.Rows(5, ready, jobs, Now);
            Check(activity.Exists(row => row.Text == "Render #01234567" && row.Status == "Failed" && row.Tone == "bad"), "a failed job shows its id and a failed word");
            Check(activity.Exists(row => row.Text == "Render #fedcba98" && row.Status == "Declined" && row.Tone == "attention"), "a declined job is declined, not failed");
            Check(activity.Exists(row => row.Text == "Add clips #11111111" && row.Status == "Done" && row.Tone == "good"), "a finished job is done");
            Check(activity.Exists(row => row.Detail.Contains("<path>") && !row.Detail.Contains("Name")), "a file path in an error is masked");
            Check(activity.Exists(row => row.Text == "VEGAS runs one job at a time."), "the activity says one VEGAS job runs at a time, whatever the agents");
            // No heartbeat: the editor may be closed or hung, so a running connector is unconfirmed and never ready.
            LiveFacts silent = new LiveFacts { Running = true, Token = Token, Revision = Revision };
            List<ViewRow> unconfirmed = PanelViews.Rows(0, ready, silent, Now);
            Check(unconfirmed.Exists(row => row.Text == "Connector: running, no heartbeat" && row.Status == "Unconfirmed" && row.Tone == "attention"), "a running connector without a heartbeat is unconfirmed");
            Check(!unconfirmed.Exists(row => row.Text == "No command is running.") && !unconfirmed.Exists(row => row.Text.StartsWith("Connector", StringComparison.Ordinal) && row.Status == "Ready"),
                "a connector without a heartbeat never reads as ready");
        }

        static void Reports()
        {
            string reason;
            Check(!PanelPaths.IsLocalReport(null, out reason) && reason != null, "no report path is refused");
            Check(!PanelPaths.IsLocalReport("report.html", out reason), "a relative report path is refused");
            Check(!PanelPaths.IsLocalReport("\\\\server\\share\\report.html", out reason), "a network report path is refused");
            string folder = Path.Combine(Path.GetTempPath(), "cutbridge-report-" + Guid.NewGuid().ToString("N"));
            Directory.CreateDirectory(folder);
            try
            {
                string html = Path.Combine(folder, "report.html"), text = Path.Combine(folder, "report.txt");
                File.WriteAllText(html, "<p>x</p>", new UTF8Encoding(false));
                File.WriteAllText(text, "x", new UTF8Encoding(false));
                Check(PanelPaths.IsLocalReport(html, out reason) && reason == null, "an existing local .html file is accepted");
                Check(!PanelPaths.IsLocalReport(text, out reason), "a text file is refused");
                Check(!PanelPaths.IsLocalReport(Path.Combine(folder, "missing.html"), out reason), "a missing report is refused");
                Check(!PanelPaths.IsLocalReport(Path.Combine(folder, "..", Path.GetFileName(folder), "report.html"), out reason), "a path with .. is refused");
            }
            finally
            {
                Directory.Delete(folder, true);
            }
        }

        static int Main(string[] args)
        {
            ParsingAndStatus();
            Bounds();
            Files();
            Gate();
            Answers();
            Views();
            EditingView();
            Plans();
            Rows();
            Reports();
            // Optional: a state.json written by the Python publisher must read as ready.
            if (args.Length > 0)
            {
                PanelSnapshot published = PanelState.Read(args[0], DateTime.UtcNow, null);
                Check(published.Status == PanelStatus.Ready, "the Python-published state reads as ready: " + published.Status + " " + published.Reason);
                Check(published.Questions.Count > 0 && published.Questions[0].Id.StartsWith("dec_"), "the Python-published questions carry decision ids");
                Console.WriteLine("Python-published state: " + published.Status + ", " + published.Questions.Count + " question(s), workspace " + published.WorkspaceId);
            }
            if (failures > 0)
            {
                Console.WriteLine("Panel state checks failed: " + failures);
                return 1;
            }
            Console.WriteLine("Panel state checks passed.");
            return 0;
        }
    }
}
