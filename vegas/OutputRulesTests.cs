using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;

namespace CutBridge.VegasConnector
{
    // Compile this file with OutputRules.cs only (no VEGAS DLL): the pure rules extracted from Actions.
    internal static class OutputRulesTests
    {
        private static int checks;
        private static void Assert(bool value, string message)
        {
            checks++; if (!value) throw new Exception(message);
        }
        private static void Equal(string expected, string actual, string message)
        {
            checks++; if (expected != actual) throw new Exception(message + ": expected [" + expected + "] got [" + actual + "]");
        }

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode)]
        private static extern uint GetShortPathName(string longPath, StringBuilder buffer, uint size);

        private static string Short(string path)
        {
            StringBuilder buffer = new StringBuilder(1024);
            uint length = GetShortPathName(path, buffer, (uint)buffer.Capacity);
            return length > 0 ? buffer.ToString() : path;
        }

        private static Predicate<string> Never() { return delegate(string s) { return false; }; }
        private static Predicate<string> Only(params string[] values)
        {
            List<string> list = new List<string>(values);
            return delegate(string s) { return list.Contains(s); };
        }

        internal static int Main()
        {
            CultureInfo savedCulture = Thread.CurrentThread.CurrentCulture, savedUi = Thread.CurrentThread.CurrentUICulture;
            string directory = Path.Combine(Path.GetTempPath(), "cutbridge-rules-" + Guid.NewGuid().ToString("N"));
            try
            {
                Directory.CreateDirectory(directory);
                Naming();
                Promotion(directory);
                Sidecars(directory);
                FailureMessages();
                Paths(directory);
                OutputProblems();
                Keyframes();
                FrenchCulture();
                Advice();
                FrameRates();
                RenderReceipt();
                ExportCard();
                PhaseZero();
                Titles();
                Preflight();
                UndoBlocks();
                Palette();
                Merge();
                Containers(directory);
                SnapshotAndPanelRules();
                MutationValidationAndRollback();
                PlacementAndPreflight();
                RevisionAndPanelLifecycle();
                RippleAndBatch();
                Console.WriteLine("OutputRules checks passed: " + checks);
                return 0;
            }
            catch (Exception error) { Console.Error.WriteLine("OutputRules check failed: " + error.Message); return 1; }
            finally
            {
                Thread.CurrentThread.CurrentCulture = savedCulture; Thread.CurrentThread.CurrentUICulture = savedUi;
                try { Directory.Delete(directory, true); } catch (Exception) { }
            }
        }

        private static void Naming()
        {
            string job = new string('a', 32), other = new string('b', 32);
            string partial = OutputRules.RenderPartialPath("C:\\Out\\v9-final.mp4", "abc");
            Equal("C:\\Out\\v9-final.cutbridge-abc.partial.mp4", partial, "partial name");
            Equal("C:\\Out", Path.GetDirectoryName(partial), "same parent");
            Equal(".mp4", Path.GetExtension(partial), "same extension");
            Assert(OutputRules.RenderPartialPath("C:\\Out\\a.mp4", job) != OutputRules.RenderPartialPath("C:\\Out\\a.mp4", other), "no collision between jobs");
            Assert(OutputRules.RenderPartialPath("C:\\Out\\a.mp4", job) != "C:\\Out\\a.mp4", "never the final path");
            Assert(OutputRules.RenderPartialPath("C:\\Out\\a.b.MOV", job) == "C:\\Out\\a.b.cutbridge-" + job + ".partial.MOV", "dotted stem, extension case kept");
            Equal("C:\\x.cutbridge-1.partial", OutputRules.RenderPartialPath("C:\\x", "1"), "no extension");
            Assert(OutputRules.IsRenderPartial(OutputRules.RenderPartialPath("C:\\Out\\a.mp4", job)), "orphan recognised");
            Assert(OutputRules.IsRenderPartial("C:\\Out\\a.cutbridge-" + job + ".partial"), "orphan without extension");
            Assert(!OutputRules.IsRenderPartial("C:\\Out\\a.mp4") && !OutputRules.IsRenderPartial("C:\\Out\\a.partial.mp4")
                && !OutputRules.IsRenderPartial("C:\\Out\\a.cutbridge-abc.partial.mp4") && !OutputRules.IsRenderPartial(null), "other files are not orphans");
        }

        // Side files a template writes next to the temporary render (XAVC S wrote "<stem>.partialM01.xml", measured 2026-10-22).
        private static void Sidecars(string directory)
        {
            string job = new string('c', 32), target = Path.Combine(directory, "clip.mp4"), temp = OutputRules.RenderPartialPath(target, job);
            string xml = Path.Combine(directory, Path.GetFileNameWithoutExtension(temp) + "M01.xml"), stranger = Path.Combine(directory, "clipM01.xml");
            File.WriteAllText(temp, "v"); File.WriteAllText(xml, "x"); File.WriteAllText(stranger, "s");
            List<string> found = OutputRules.RenderSidecars(temp);
            Assert(found.Count == 1 && found[0] == xml, "only the side file named after this job's temporary file");
            Equal(Path.Combine(directory, "clipM01.xml"), OutputRules.SidecarFinalPath(xml, temp, target), "side file renamed after the final output");
            Assert(OutputRules.RenderSidecars(target).Count == 0, "a final path has no side files of its own");
            File.Delete(temp); File.Delete(xml); File.Delete(stranger);
        }

        private static void Promotion(string directory)
        {
            string target = Path.Combine(directory, "final.mp4"), temp = OutputRules.RenderPartialPath(target, "j1");
            bool replaced;
            File.WriteAllText(temp, "new");
            Assert(OutputRules.Promote(temp, target, 3, false, out replaced) == null && File.ReadAllText(target) == "new" && !File.Exists(temp) && !replaced,
                "move onto an absent path");
            File.WriteAllText(temp, "newer");
            Assert(OutputRules.Promote(temp, target, 3, true, out replaced) == null && File.ReadAllText(target) == "newer" && !File.Exists(temp) && replaced,
                "overwrite=true replaces an existing file and says so");
            // A held target: the previous file stays and the finished temporary file is kept.
            File.WriteAllText(temp, "kept");
            using (new FileStream(target, FileMode.Open, FileAccess.Read, FileShare.None))
                Assert(OutputRules.Promote(temp, target, 2, true, out replaced) != null && !replaced, "a held target is reported");
            Assert(File.ReadAllText(target) == "newer" && File.ReadAllText(temp) == "kept", "failed promotion keeps both files");

            // CB-01: overwrite=false passed preflight, then another process created the output during the render.
            string racing = Path.Combine(directory, "racing.mp4"), racingTemp = OutputRules.RenderPartialPath(racing, "j2");
            File.WriteAllText(racingTemp, "finished render");
            File.WriteAllText(racing, "file created during rendering");
            string conflict = OutputRules.Promote(racingTemp, racing, 3, false, out replaced);
            Assert(conflict != null && conflict.Contains("overwrite is false") && !replaced, "overwrite=false refuses a destination created during the render");
            Assert(File.ReadAllText(racing) == "file created during rendering" && File.ReadAllText(racingTemp) == "finished render",
                "the racing file is unchanged and the finished render stays recoverable");

            // CB-01: the destination appears between promotion retries (the temporary file is held, so the first attempts fail).
            string late = Path.Combine(directory, "late.mp4"), lateTemp = OutputRules.RenderPartialPath(late, "j3");
            File.WriteAllText(lateTemp, "finished render");
            string lateResult = null; bool lateReplaced = true;
            FileStream holder = new FileStream(lateTemp, FileMode.Open, FileAccess.Read, FileShare.Read);
            Thread promoter = new Thread(delegate() { lateResult = OutputRules.Promote(lateTemp, late, 400, false, out lateReplaced); });
            try
            {
                promoter.Start();
                Thread.Sleep(100);
                // Created before the hold ends: whatever attempt succeeds next must see it.
                File.WriteAllText(late, "file created between retries");
            }
            finally { holder.Dispose(); }
            Assert(promoter.Join(30000), "promotion finishes");
            Assert(lateResult != null && lateResult.Contains("overwrite is false") && !lateReplaced, "overwrite=false refuses a destination created between retries");
            Assert(File.ReadAllText(late) == "file created between retries" && File.ReadAllText(lateTemp) == "finished render",
                "retry conflict: both files kept");
        }

        private static void FailureMessages()
        {
            string fin = "C:\\o\\a.mp4", tmp = "C:\\o\\a.cutbridge-j.partial.mp4";
            string cancelled = OutputRules.RenderFailureMessage("Canceled", true, true, true, fin, tmp, true);
            Assert(cancelled.Contains("cancelled") && cancelled.Contains("existing file at " + fin + " was not touched") && cancelled.Contains("partial output was removed"), "cancel over an existing file");
            Assert(!cancelled.Contains("may now hold"), "no stale 'may now hold a partial output'");
            string none = OutputRules.RenderFailureMessage("Complete", false, false, true, fin, tmp, false);
            Assert(none.Contains("reported Complete but wrote no file at " + tmp) && none.Contains("Inspect the output folder") && !none.Contains("not touched"), "Complete without a file");
            Assert(OutputRules.RenderFailureMessage("Failed", false, true, false, fin, tmp, false).Contains("A partial output remains: " + tmp), "undeletable partial named");
            Assert(OutputRules.RenderFailureMessage("Failed", false, false, true, fin, tmp, false) == "VEGAS render finished with status Failed.", "plain failure");
        }

        private static void Paths(string directory)
        {
            string folder = Path.Combine(directory, "Long Folder Name For Short Names");
            Directory.CreateDirectory(folder);
            string file = Path.Combine(folder, "Kill01 Clip.mp4");
            File.WriteAllText(file, "x");
            // Live check 4 (2026-12-06): a read-only target is refused before any write; a writable or missing one is not.
            Assert(OutputRules.ReadOnlyProblem(file) == null && OutputRules.ReadOnlyProblem(Path.Combine(folder, "missing.mp4")) == null, "writable or missing output: no read-only problem");
            File.SetAttributes(file, FileAttributes.ReadOnly);
            try { Assert((OutputRules.ReadOnlyProblem(file) ?? "").Contains("read-only"), "read-only output refused"); }
            finally { File.SetAttributes(file, FileAttributes.Normal); }
            Assert(OutputRules.SamePath(file, file.ToUpperInvariant()), "case");
            Assert(OutputRules.SamePath(file, file.ToLowerInvariant()), "lower case");
            Assert(OutputRules.SamePath(file, Path.Combine(folder, "sub", "..", "Kill01 Clip.mp4")), "dot-dot");
            Assert(OutputRules.SamePath(file, file.Replace('\\', '/')), "forward slashes");
            Assert(OutputRules.SamePath(folder, folder + "\\"), "trailing separator");
            Assert(OutputRules.SamePath(file, Short(file)), "8.3 name of an existing file");
            Assert(OutputRules.SamePath(Path.Combine(folder, "new.mp4"), Path.Combine(Short(folder), "NEW.mp4")), "8.3 parent of a file to be created");
            Assert(OutputRules.SamePath("C:\\", "c:\\"), "root keeps its separator");
            Assert(!OutputRules.SamePath(file, Path.Combine(folder, "Kill02 Clip.mp4")), "different file");
            Assert(!OutputRules.SamePath(file, null) && !OutputRules.SamePath("", file), "empty path is never the same");
        }

        private static void OutputProblems()
        {
            string render = "D:\\Out\\final.mp4", project = "D:\\P\\edit.veg";
            Predicate<string> dirs = Only("D:\\Out", "D:\\P", "D:\\Out\\folder.mp4");
            Assert(OutputRules.OutputProblem(render, false, false, Never(), dirs, Never(), project) == null, "clean render path");
            Equal("Project output must use the .veg extension.", OutputRules.OutputProblem(render, true, false, Never(), dirs, Never(), project), "project extension");
            Equal("Render output must not use a project extension.", OutputRules.OutputProblem("D:\\Out\\x.VEG", false, false, Never(), dirs, Never(), project), "render .veg");
            Equal("Output parent directory must already exist.", OutputRules.OutputProblem("D:\\Missing\\a.mp4", false, false, Never(), dirs, Never(), project), "parent");
            Equal("Output path is a directory.", OutputRules.OutputProblem("D:\\Out\\folder.mp4", false, false, Never(), dirs, Never(), project), "directory");
            Equal("Output exists; overwrite is false: " + render, OutputRules.OutputProblem(render, false, false, Only(render), dirs, Never(), project), "exists");
            Assert(OutputRules.OutputProblem(render, false, true, Only(render), dirs, Never(), project) == null, "overwrite allowed");
            Equal("Output would overwrite a project media source.", OutputRules.OutputProblem(render, false, true, Only(render), dirs, Only(render), project), "source");
            Assert(OutputRules.OutputProblem("D:\\P\\EDIT.mp4", false, true, Never(), dirs, Never(), "D:\\P\\edit.mp4") == "Render output would overwrite the project.", "project file by name, any case");
        }

        private static void Keyframes()
        {
            Assert(OutputRules.KeyframeTimeProblem(0, 0, -1, 5) == null, "first keyframe at 0");
            Assert(OutputRules.KeyframeTimeProblem(0, 0.5, -1, 5).Contains("must be at time 0"), "first keyframe not at 0");
            Assert(OutputRules.KeyframeTimeProblem(1, 1, 1, 5).Contains("strictly increasing"), "equal times");
            Assert(OutputRules.KeyframeTimeProblem(2, 0.5, 1, 5).Contains("strictly increasing"), "decreasing times");
            Assert(OutputRules.KeyframeTimeProblem(1, 5.0000005, 0, 5) == null, "within the 1 microsecond tolerance");
            Assert(OutputRules.KeyframeTimeProblem(1, 5.00001, 0, 5).Contains("beyond the event duration (5 s)"), "beyond the event");
            Assert(OutputRules.EnvelopeTimeProblem(0, -1, 10) == null && OutputRules.EnvelopeTimeProblem(10, 5, 10) == null, "envelope times at the bounds");
            Assert(OutputRules.EnvelopeTimeProblem(5, 5, 10).Contains("strictly increasing"), "envelope equal times");
            Assert(OutputRules.EnvelopeTimeProblem(10.01, 5, 10).Contains("beyond the project end (10 s)"), "envelope beyond the end");
            List<double[]> ok = new List<double[]> { new double[] { 0, -60 }, new double[] { 1, 6 }, new double[] { 2, 0 } };
            Assert(OutputRules.EnvelopeProblem(1, 0, 2, ok) == null, "levels inside -inf..+6.02 dB");
            Assert(OutputRules.EnvelopeProblem(1, 0, 2, new List<double[]> { new double[] { 1, 6.1 } }).Contains("6.1 dB at 1 s is outside the envelope range -inf..6.0206 dB"), "above max");
            Assert(OutputRules.EnvelopeProblem(1, 0.1, 2, new List<double[]> { new double[] { 1, -60 } }).Contains("-20..6.0206 dB"), "below a positive min");
            Assert(OutputRules.EnvelopeProblem(0.5, 0, 2, ok).Contains("unsupported scale (neutral 0.5)"), "other scale");
        }

        private static void FrenchCulture()
        {
            Thread.CurrentThread.CurrentCulture = new CultureInfo("fr-FR"); Thread.CurrentThread.CurrentUICulture = new CultureInfo("fr-FR");
            Assert((1.5).ToString() == "1,5", "the test culture really prints a decimal comma");
            // BUG-04: the fingerprint of a keyframe is identical under fr-FR and distinguishes (1.5, 2) from (1, 5.2).
            string french = OutputRules.MotionKey(1500000000L, 1.5f, 2f, 1921.5f, 1081f, 0.25, "Smooth", 0.5);
            Equal("M1500000000,1.5,2,1921.5,1081,0.25,Smooth,0.5", french, "keyframe text under fr-FR");
            Assert(OutputRules.MotionKey(0, 1.5f, 2f, 0, 0, 0, "Linear", 0) != OutputRules.MotionKey(0, 1f, 5.2f, 0, 0, 0, "Linear", 0), "(1.5; 2) and (1; 5.2) differ");
            Assert(OutputRules.MotionKey(0, 0, 0, 0, 0, 0, "Linear", 0) != OutputRules.MotionKey(0, 0, 0, 0, 0, 0, "Hold", 0)
                && OutputRules.MotionKey(0, 0, 0, 0, 0, 0, "Smooth", 0) != OutputRules.MotionKey(0, 0, 0, 0, 0, 0, "Smooth", 1), "a changed interpolation or smoothness is a change");
            Equal("M-5,0,0,0,0,0,Linear,0", OutputRules.MotionKey(-5L, 0, 0, 0, 0, 0, "Linear", 0), "negative nanos");
            Equal("0.71", OutputRules.N(0.71), "N under fr-FR");
            Equal("10.0049", OutputRules.N(10.0049), "N keeps sub-ms digits");
            Equal("0.000001", OutputRules.N(0.000001), "N microsecond");
            string range = OutputRules.SourceRangeMessage("video", 4.5, 5.5004, 1, 10.0004, "C:\\a.mp4");
            Equal("Clip extends beyond source duration: offset 4.5 s + 5.5004 s x rate 1 needs 10.0004 s, the video stream has 10.0004 s: C:\\a.mp4", range, "range message");
            Assert(!OutputRules.KeyframeTimeProblem(1, 7.25, 0, 5).Contains(","), "keyframe message under fr-FR");
            // Measured 2026-10-23: millisecond arguments rounded up past a 2.566667 s stream and a 17.999917 s wav were refused.
            Assert(!OutputRules.SourceRangeExceeded(0, 2.567, 1, 2.566667), "2.567 s on a 2.566667 s stream is rounding");
            Assert(!OutputRules.SourceRangeExceeded(0, 18, 1, 17.999917), "18 s on a 17.999917 s wav is rounding");
            Assert(!OutputRules.SourceRangeExceeded(4.5, 5.5, 1, 10), "exact end");
            Assert(OutputRules.SourceRangeExceeded(0, 2.568, 1, 2.566667), "1.3 ms over is a bad range");
            Assert(OutputRules.SourceRangeExceeded(0, 5, 2, 9), "rate counts");
            Assert(OutputRules.AudioTrackMessage(new List<int> { 10, 11 }).EndsWith("the audio tracks are 10, 11."), "audio tracks listed");
            Assert(OutputRules.AudioTrackMessage(new List<int>()).EndsWith("has no audio track."), "no audio track");
            string mp4 = Path.Combine(Path.GetTempPath(), "cutbridge-mp4-" + Guid.NewGuid().ToString("N") + ".mp4");
            try
            {
                byte[] ftyp = new byte[] { 0, 0, 0, 12, (byte)'f', (byte)'t', (byte)'y', (byte)'p', 0, 0, 0, 0 };
                byte[] mdat = new byte[] { 0, 0, 0, 12, (byte)'m', (byte)'d', (byte)'a', (byte)'t', 1, 2, 3, 4 };
                byte[] moov = new byte[] { 0, 0, 0, 8, (byte)'m', (byte)'o', (byte)'o', (byte)'v' };
                File.WriteAllBytes(mp4, ftyp.Concat(mdat).ToArray());
                Assert(OutputRules.Mp4Problem(mp4, ".mp4") != null, "mp4 without moov is unreadable");
                File.WriteAllBytes(mp4, ftyp.Concat(mdat).Concat(moov).ToArray());
                Assert(OutputRules.Mp4Problem(mp4, ".mp4") == null, "moov after mdat is fine");
                File.WriteAllBytes(mp4, ftyp.Concat(moov).Concat(mdat).ToArray());
                Assert(OutputRules.Mp4Problem(mp4, ".MOV") == null, "moov first is fine");
                File.WriteAllBytes(mp4, new byte[] { 0, 0, 0, 4, 1, 2, 3, 4 });
                Assert(OutputRules.Mp4Problem(mp4, ".mp4").Contains("atom of 4 bytes"), "malformed atom named");
                Assert(OutputRules.Mp4Problem(mp4, ".wav") == null, "non-video containers are not judged");
                Assert(OutputRules.Mp4Problem(mp4, ".avi") != null, "corrupt avi is rejected");
                Assert(OutputRules.Mp4Problem(mp4 + ".missing", ".mp4") != null, "missing file is not reported readable");
            }
            finally { try { File.Delete(mp4); } catch (IOException) { } }
            // CB-03: effect parameter values enter the fingerprint culture-free and unambiguous.
            Equal("0.25", OutputRules.FingerprintValue(0.25), "double under fr-FR");
            Equal("[1.5,2]", OutputRules.FingerprintValue(new double[] { 1.5, 2 }), "vector under fr-FR");
            Equal("7", OutputRules.FingerprintValue(7), "integer");
            Equal("True", OutputRules.FingerprintValue(true), "boolean");
            Equal("~", OutputRules.FingerprintValue(null), "no value");
            Assert(OutputRules.FingerprintValue("a,b") != OutputRules.FingerprintValue("a") + "," + OutputRules.FingerprintValue("b"), "a string cannot imitate two values");
            Assert(OutputRules.FingerprintValue(0.1) != OutputRules.FingerprintValue(0.1000001), "a small parameter change changes the fingerprint");
            Assert(!OutputRules.EnvelopeProblem(1, 0, 2, new List<double[]> { new double[] { 1.5, 6.5 } }).Contains(","), "envelope message under fr-FR");
            string frSub = OutputRules.SubtitleConflict(new List<double[]> { new double[] { 5.5, 6.5 }, new double[] { 1.25, 2.5 } }, new List<double[]>());
            Assert(frSub.Contains("1.25 s") && frSub.Contains("5.5 s") && !frSub.Contains("1,25") && !frSub.Contains("5,5"), "subtitle out-of-order message uses invariant decimals under fr-FR");
            int[] frMatched;
            Assert(!OutputRules.MatchKeyframeTimes(new[] { 1.25 }, new[] { 0.0 }, 0.0005, out frMatched).Contains(","), "keyframe match message under fr-FR");
            Assert(OutputRules.FrameRateVerdict(59.94, 60) == 1, "frame rate verdict under fr-FR");
            string frOffGrid = OutputRules.OffGridStartWarning(22.708, 60000.0 / 1001, 0, "baked.mp4");
            Assert(frOffGrid != null && frOffGrid.Contains("22.708 s") && !frOffGrid.Contains("22,708"), "A1: off-grid warning uses invariant decimals under fr-FR");
            string frCard = OutputRules.PreflightCardNote(new Dictionary<string, object> { { "problems", 1 }, { "first_problem", "Gap at 1.5 s" } });
            Assert(frCard != null && frCard.Contains("1 problem."), "B9: approval card preflight note works under fr-FR");
            Thread.CurrentThread.CurrentCulture = CultureInfo.InvariantCulture; Thread.CurrentThread.CurrentUICulture = CultureInfo.InvariantCulture;
        }

        private static void Advice()
        {
            string m = "boom.";
            Assert(OutputRules.FailureAdvice(m, false, null, false) == m, "render/save failure: message only");
            Assert(OutputRules.FailureAdvice(m, true, false, true) == m, "refused mutation (timeline unchanged)");
            string both = OutputRules.FailureAdvice(m, true, true, true);
            Assert(both.Contains("revision_before") && both.Contains("revision_after"), "changed timeline names both fields");
            string unknown = OutputRules.FailureAdvice(m, true, null, false);
            Assert(unknown.Contains("revision_before") && !unknown.Contains("compare revision_before and revision_after"), "unknown change does not promise revision_after");
            Assert(!OutputRules.FailureAdvice(m, false, null, false).Contains("revision"), "no field named when none exists");
        }

        // ripple planning (ticks of 100 ns) and the batch's reference and action rules
        private static RippleEvent Ev(long id, int track, long start, long end, bool scope = true, long group = 0, bool locked = false, string name = "")
        {
            return new RippleEvent { Id = id, Track = track, Start = start, End = end, InScope = scope, Group = group, Locked = locked, Name = name };
        }

        private static RipplePlan Plan(long start, long delta, bool closeGap, bool allTracks, IList<RippleEvent> events, IList<RippleTrack> tracks = null,
            IList<long> markers = null, IList<long[]> regions = null, double frame = 1e7 / 24.0)
        {
            return RipplePlanner.Plan(start, delta, closeGap, allTracks, frame, events, tracks ?? new List<RippleTrack>(),
                markers ?? new List<long>(), regions ?? new List<long[]>(), new List<long>());
        }

        private static void RippleAndBatch()
        {
            const long S = 10000000L;
            Assert(RipplePlanner.PerSecond == S, "Timecode.Nanos counts hundred-nanosecond units: one second is ten million");
            RipplePlan plan = Plan(10 * S, 5 * S, false, false, new List<RippleEvent> { Ev(1, 0, 0, 10 * S), Ev(2, 0, 10 * S, 20 * S), Ev(3, 1, 10 * S, 20 * S) });
            Assert(plan.Refusal == null && plan.Moves.Count == 2, "positive delta moves the events at or after the point");
            Assert(plan.Moves.TrueForAll(m => m.To == m.From + 5 * S), "every mover shifts by the delta");
            Assert(Plan(5 * S, S, false, false, new List<RippleEvent> { Ev(1, 0, 0, 10 * S) }).Refusal.Contains("crosses"), "an event crossing the point is refused");

            plan = Plan(12 * S, 0, true, false, new List<RippleEvent> { Ev(1, 0, 0, 10 * S), Ev(2, 0, 14 * S, 20 * S) }) ;
            Assert(plan.Refusal == null && plan.GapStart == 10 * S && plan.GapEnd == 14 * S && plan.Shift == -4 * S && plan.Moves.Count == 1 && plan.Moves[0].To == 10 * S,
                "close_gap closes the empty span exactly, to the tick");
            plan = Plan(14 * S + 3000, 0, true, false, new List<RippleEvent> { Ev(1, 0, 0, 10 * S), Ev(2, 0, 14 * S, 20 * S), Ev(3, 0, 20 * S, 21 * S) });
            Assert(plan.Refusal == null && plan.Shift == -4 * S && plan.Moves.Count == 2, "a rounded time on the event after a gap closes the gap before it");
            plan = Plan(10 * S + 3000, 2 * S, false, false, new List<RippleEvent> { Ev(1, 0, 0, 10 * S), Ev(2, 0, 10 * S, 20 * S) });
            Assert(plan.Refusal == null && plan.Point == 10 * S && plan.Moves.Count == 1, "a rounded time means the edge it is less than half a frame from");
            plan = Plan(2 * S, 0, true, false, new List<RippleEvent> { Ev(1, 0, 5 * S, 10 * S) });
            Assert(plan.Refusal == null && plan.GapStart == 0 && plan.Shift == -5 * S, "the gap before the first event counts as a gap");
            Assert(Plan(7 * S, 0, true, false, new List<RippleEvent> { Ev(1, 0, 5 * S, 10 * S), Ev(2, 0, 12 * S, 15 * S) }).Refusal.Contains("crosses"),
                "start inside an event is refused");
            Assert(Plan(12 * S, 0, true, false, new List<RippleEvent> { Ev(1, 0, 0, 10 * S) }).Refusal.Contains("No event starts after"), "a trailing gap is refused");

            Assert(Plan(12 * S, -2 * S, false, false, new List<RippleEvent> { Ev(1, 0, 0, 10 * S), Ev(2, 0, 12 * S, 20 * S) }).Refusal == null,
                "a negative delta into an empty span is allowed");
            Assert(Plan(12 * S, -5 * S, false, false, new List<RippleEvent> { Ev(1, 0, 0, 10 * S), Ev(2, 0, 12 * S, 20 * S) }).Refusal.Contains("inside the span"),
                "an event overlapping the span to close is refused");

            Assert(Plan(10 * S, S, false, false, new List<RippleEvent> { Ev(1, 0, 10 * S, 20 * S, true, 5), Ev(2, 1, 10 * S, 20 * S, false, 5) }).Refusal.Contains("grouped"),
                "a grouped event that would stay behind is refused, naming both");
            Assert(Plan(5 * S, S, false, false, new List<RippleEvent> { Ev(1, 0, 0, 5 * S, true, 1), Ev(2, 1, 0, 5 * S, true, 1), Ev(3, 0, 5 * S, 9 * S, true, 1), Ev(4, 1, 5 * S, 9 * S, true, 1) }).Moves.Count == 2,
                "the halves of a split share a group: the left ones stay, the right ones move");
            Assert(Plan(5 * S, S, false, false, new List<RippleEvent> { Ev(1, 0, 0, 5 * S, true, 1), Ev(2, 1, 0, 5 * S, false, 1), Ev(3, 0, 5 * S, 9 * S, true, 1), Ev(4, 1, 5 * S, 9 * S, false, 1) }).Refusal.Contains("on track 1"),
                "the right half of the sound on a track that was not chosen is still refused");
            Assert(Plan(10 * S, S, false, false, new List<RippleEvent> { Ev(1, 0, 10 * S, 20 * S, true, 5, true) }).Refusal.Contains("locked"), "a locked event is refused");

            Assert(Plan(12 * S, -2 * S, false, true, new List<RippleEvent> { Ev(1, 0, 0, 10 * S), Ev(2, 0, 13 * S, 14 * S) }, null,
                new List<long> { 11 * S }).Refusal.Contains("marker"), "a marker inside the span to close is refused");
            Assert(Plan(12 * S, S, false, true, new List<RippleEvent> { Ev(1, 0, 12 * S, 14 * S) }, null, new List<long> { 12 * S }, new List<long[]> { new long[] { 8 * S, 8 * S } })
                .Refusal == null, "a marker at the point and a region spanning it are accepted");

            List<RippleEvent> gapped = new List<RippleEvent> { Ev(1, 0, 0, 3 * S), Ev(2, 0, 5 * S, 8 * S) };
            plan = Plan(4 * S, 0, true, true, gapped, null, new List<long> { 3 * S, 5 * S }, new List<long[]> { new long[] { 0, 3 * S }, new long[] { 3 * S, 5 * S }, new long[] { 0, 5 * S } });
            Assert(plan.Refusal == null && RipplePlanner.Shifted(3 * S, plan.Point, plan.Shift) == 3 * S && RipplePlanner.Shifted(5 * S, plan.Point, plan.Shift) == 3 * S
                && RipplePlanner.ShiftedEnd(5 * S, plan.Point, plan.Shift) == 3 * S && RipplePlanner.ShiftedEnd(8 * S, plan.Point, plan.Shift) == 6 * S,
                "markers and region edges on the two edges of a gap are kept and closed with it");
            Assert(Plan(4 * S, 0, true, true, gapped, null, null, new List<long[]> { new long[] { 3 * S, 2 * S } }).Refusal.Contains("empty the region"), "a region that is the gap is refused");
            Assert(RipplePlanner.ShiftedEnd(5 * S, 5 * S, S) == 5 * S, "a region that ends where time is inserted keeps its length");

            RippleTrack resting = new RippleTrack { Index = 2 }; resting.MotionKeys.Add(0);
            var levels = new Dictionary<long, Tuple<double, int>> { { 0, Tuple.Create(1.0, 0) } };
            resting.Envelopes.Add(levels);
            Assert(Plan(0, S, false, true, new List<RippleEvent> { Ev(1, 0, 0, S) }, new List<RippleTrack> { resting }).Refusal == null
                && Plan(S, 0, true, true, new List<RippleEvent> { Ev(1, 0, 2 * S, 3 * S) }, new List<RippleTrack> { resting }).Refusal == null,
                "the points every track has at 0 s never block a ripple at the start");
            var scope = new List<RippleTrack> { resting };
            levels[3 * S] = Tuple.Create(1.0, 0);
            levels[5 * S] = Tuple.Create(0.5, 0);
            Assert(Plan(4 * S, 0, true, true, gapped, scope).Refusal.Contains("incompatible"), "closing a gap cannot overwrite a level");
            levels[5 * S] = Tuple.Create(1.0, 1);
            Assert(Plan(5 * S, -2 * S, false, true, gapped, scope).Refusal.Contains("incompatible"), "negative delta cannot overwrite a curve");
            levels[5 * S] = Tuple.Create(1.0, 0);
            Assert(Plan(4 * S, 0, true, true, gapped, scope).Refusal == null, "identical edge points may coalesce");
            levels.Remove(5 * S);
            resting.Envelopes.Add(new Dictionary<long, Tuple<double, int>> { { 5 * S, Tuple.Create(0.5, 1) } });
            Assert(Plan(4 * S, 0, true, true, gapped, scope).Refusal == null, "separate envelopes cannot collide");
            levels[4 * S] = Tuple.Create(1.0, 0);
            Assert(Plan(4 * S, 0, true, true, gapped, scope).Refusal.Contains("inside"), "an interior point still blocks closure");
            RippleTrack motion = new RippleTrack { Index = 3 }; motion.MotionKeys.Add(15 * S);
            Assert(Plan(10 * S, S, false, true, new List<RippleEvent>(), new List<RippleTrack> { motion }).Refusal.Contains("track motion"), "track motion after the point is refused");

            Assert(Plan(10 * S, S, false, false, new List<RippleEvent> { Ev(1, 0, 10 * S, 11 * S) }, null, null, null, 1e7 / 59.94).Warning != null, "an off-grid delta warns");
            Assert(Plan(10 * S, 4 * 400000L, false, false, new List<RippleEvent> { Ev(1, 0, 10 * S, 11 * S) }, null, null, null, 1e7 / 25.0).Warning == null
                && Plan(10 * S, (long)Math.Round(90 * 1e7 * 1001 / 60000), false, false, new List<RippleEvent> { Ev(1, 0, 10 * S, 11 * S) }, null, null, null, 1e7 * 1001 / 60000).Warning == null,
                "a whole number of frames does not warn, at 25 fps and at 60000/1001");
            Assert(Plan(5 * S, S, false, false, new List<RippleEvent> { Ev(1, 0, 0, 10 * S) }).Refusal.Contains("5 s"), "refusals speak in seconds");

            List<double[]> trimmed = OutputRules.TrimEnvelope(new List<double[]> { new double[] { 0, 0 }, new double[] { 9, -12 }, new double[] { 11, 0 } }, 10);
            Assert(trimmed.Count == 3 && trimmed[2][0] == 10 && trimmed[2][1] == -6, "an envelope is cut at the project end at the level it has there");
            Assert(OutputRules.TrimEnvelope(new List<double[]> { new double[] { 0, 0 }, new double[] { 10, -3 } }, 10).Count == 2, "an envelope inside the project is unchanged");
            int applied;
            var duck = new List<double[]> { new double[] { 0, 0 }, new double[] { 9.85, 0 }, new double[] { 10, -12 }, new double[] { 11, -12 }, new double[] { 12, 0 } };
            foreach (double length in new double[] { 5, 10 })
            {
                try { OutputRules.TrimDuck(duck, length, out applied); Assert(false, "future speech must be refused"); }
                catch (ArgumentException error) { Assert(error.Message.Contains("No speech"), "speech at or after the project end"); }
            }
            duck.InsertRange(0, new double[][] { new double[] { 0, -12 }, new double[] { 1, -12 }, new double[] { 2, 0 } });
            duck.RemoveAt(3);
            trimmed = OutputRules.TrimDuck(duck, 9.95, out applied);
            Assert(applied == 1 && trimmed.Last()[1] == 0, "a future attack is omitted and the passage at zero counts");
            trimmed = OutputRules.TrimDuck(duck, 11.5, out applied);
            Assert(applied == 2 && trimmed.Last()[1] == -6, "a partial release is retained");

            // Batch references: "$step.n" names event n of an earlier step's events, in reply order.
            List<List<long>> made = new List<List<long>> { new List<long> { 11, 12 }, new List<long> { 21 } };
            long id;
            Assert(BatchRules.Resolve("$0.1", 2, made, out id) == null && id == 12, "$0.1 is the second event of step 0");
            Assert(BatchRules.Resolve("$1.0", 2, made, out id) == null && id == 21, "$1.0 is the first event of step 1");
            Assert(BatchRules.Resolve("$0.2", 2, made, out id).Contains("names event 2"), "an event number that does not exist is refused");
            Assert(BatchRules.Resolve("$2.0", 2, made, out id).Contains("earlier step"), "a reference to the running step or a later one is refused");
            Assert(BatchRules.Resolve("12", 2, made, out id).Contains("not a $step.n"), "a plain ID is not a reference");

            Assert(BatchRules.StepActions.Length == 20, "vegas_batch allows the twenty edit actions of schemas.BATCH_ACTIONS");
            Assert(BatchRules.Allowed("ripple") && BatchRules.Allowed("add_clips") && BatchRules.Allowed("replace_media"), "edits are allowed");
            Assert(!BatchRules.Allowed("set_project") && !BatchRules.Allowed("merge_project") && !BatchRules.Allowed("undo_last") && !BatchRules.Allowed("batch"),
                "project, merge, undo and batch itself are not allowed in a batch");
            Assert(BatchRules.FailureMessage(3, "add_effect", "boom", "requested", null, 3).Contains("expected_revision")
                && BatchRules.FailureMessage(3, "add_effect", "boom", "requested", null, 3).Contains("Do not replay"), "requested undo text");
            Assert(BatchRules.FailureMessage(3, "add_effect", "boom", "failed", "no", 3).Contains("Ctrl+Z"), "failed undo names the manual undo");
            Assert(BatchRules.Rollback("a", "b", 0) == "undo" && BatchRules.Rollback("a", "b", 2) == "undo", "a visible change is undone");
            Assert(BatchRules.Rollback("a", "a", 0) == "cancel", "nothing ran, nothing changed: no entry is kept");
            Assert(BatchRules.Rollback("a", "a", 1) == "unknown", "completed steps without a visible change are never reported as undone or unneeded");
            Assert(BatchRules.Rollback(null, "a", 1) == "unknown" && BatchRules.Rollback("a", null, 0) == "unknown", "an unread timeline proves nothing");
            Assert(BatchRules.FailureMessage(1, "delete_event", "gone", "unknown", null, 1).Contains("Nothing was undone")
                && BatchRules.FailureMessage(1, "delete_event", "gone", "unknown", null, 1).Contains("Edit > Undo"), "unknown says what is left and where to revert it");
            Assert(BatchRules.FailureMessage(3, "ripple", "It crosses. Nothing was changed.", "requested", null, 3).StartsWith("Step 3 (ripple) failed: It crosses. VEGAS was asked"),
                "the step's own reason, without its claim about the project");
            Assert(BatchRules.FailureMessage(1, "edit_event", "event_id no longer exists. Nothing was changed; inspect get_project again.", "requested", null, 1).StartsWith("Step 1 (edit_event) failed: event_id no longer exists. VEGAS was asked"),
                "whatever follows that claim goes with it");
        }

        private static void UndoBlocks()
        {
            // completed, before, after, expected cancel
            object[][] table = new object[][]
            {
                new object[] { false, "r1", "r1", true },   // failed, nothing changed: no empty entry may remain
                new object[] { false, "r1", "r2", false },  // failed with partial effects: keep the entry for undo_last
                new object[] { true, "r1", "r1", false },   // success never cancels (changes the fingerprint ignores)
                new object[] { true, "r1", "r2", false },
                new object[] { false, null, "r1", false },  // unknown fingerprint: keep
                new object[] { false, "r1", null, false },
                new object[] { false, null, null, false }
            };
            foreach (object[] row in table)
                Assert(OutputRules.ShouldCancelUndoBlock((bool)row[0], (string)row[1], (string)row[2]) == (bool)row[3],
                    "undo block cancel for " + row[0] + "/" + row[1] + "/" + row[2]);
            Assert(OutputRules.UndoNotVisibleMessage.Contains("empty undo entry") && OutputRules.UndoNotVisibleMessage.Contains("undo_last again"), "undo verify text names the cause");

            // CB-03: VEGAS has no readable undo history, so undo_last proceeds only for the latest job, an unchanged
            // fingerprint and no project change reported by VEGAS since the job (a manual effect, preset or name edit).
            Assert(OutputRules.UndoRefusal("j1", "j1", "r2", "r2", false) == null, "normal undo of the latest job is allowed");
            Assert(OutputRules.UndoRefusal("j1", null, "r2", "r2", false).Contains("most recent"), "no recorded job");
            Assert(OutputRules.UndoRefusal("j0", "j1", "r2", "r2", false).Contains("most recent"), "an older job");
            Assert(OutputRules.UndoRefusal("j1", "j1", "r3", "r2", false).Contains("timeline changed"), "fingerprint changed since the job");
            string reported = OutputRules.UndoRefusal("j1", "j1", "r2", "r2", true);
            Assert(reported != null && reported.Contains("VEGAS reported a project change") && reported.Contains("nothing was changed"),
                "a change outside the fingerprint that VEGAS reported refuses the undo instead of consuming another entry");
        }

        // Preflight rules: black gaps, source overrun, blending risks, boxes sized for another source.
        private static void Preflight()
        {
            List<double[]> gaps = OutputRules.Gaps(new List<double[]> { new double[] { 2, 5 }, new double[] { 0, 2 }, new double[] { 5.5, 9 } }, 10, 0.5 / 30);
            Assert(gaps.Count == 2 && gaps[0][0] == 5 && gaps[0][1] == 5.5 && gaps[1][0] == 9 && gaps[1][1] == 10, "holes between and after events, any order");
            Assert(OutputRules.Gaps(new List<double[]> { new double[] { 0, 3 }, new double[] { 3.01, 6 } }, 6, 0.5 / 30).Count == 0, "a gap under half a frame is snapping, not a hole");
            Assert(OutputRules.Gaps(new List<double[]> { new double[] { 0, 6 }, new double[] { 1, 2 } }, 6, 0.5 / 30).Count == 0, "a nested event does not open a gap");
            Assert(OutputRules.Gaps(new List<double[]>(), 4, 0.01).Count == 1, "no video at all is one gap");
            Assert(OutputRules.SourceOverrun(10, 5, 1, 20, 0.02) == null && OutputRules.SourceOverrun(10, 10, 1, 20, 0.02) == null, "inside the source");
            string overrun = OutputRules.SourceOverrun(16, 4, 2, 20, 0.02);
            Assert(overrun != null && overrun.Contains("24") && overrun.Contains("20") && overrun.Contains(" 2 s"), "2x speed needs 8 s of source from 16 s: 2 s of the event past the end");
            string inherited = OutputRules.BlendedFramesWarning("project", 60, 24000.0 / 1001, 1);
            Assert(inherited != null && inherited.Contains("inherits") && inherited.Contains("60 fps source") && inherited.Contains("23.976")
                && inherited.Contains("Project Properties") && !inherited.Contains("VEGAS blends"), "inherited resampling needs verification at 60 to 23.976 fps");
            string slow = OutputRules.BlendedFramesWarning("project", 59.94, 59.94, 0.5);
            Assert(slow.Contains("speed 0.5x") && slow.Contains("inherits"), "slow motion can also inherit an unknown mode");
            foreach (string mode in new[] { "smart", "force" })
            {
                string warning = OutputRules.BlendedFramesWarning(mode, 30, 59.94, 1);
                Assert(warning.Contains(mode) && warning.Contains("30 fps source") && warning.Contains("may blend"), mode + " reports a risk");
                Assert(OutputRules.BlendedFramesWarning(mode, 59.94, 59.94, 1) == null, mode + " at matching rates");
            }
            foreach (string mode in new[] { "disable", "optical_flow", "unknown" })
                Assert(OutputRules.BlendedFramesWarning(mode, 30, 60, 0.5) == null, mode + " does not imply frame blending");
            Assert(OutputRules.BlendedFramesWarning("project", 60, 59.94, 1) == null, "inherited mode keeps the frame rate tolerance");
            Assert(OutputRules.BlendedFramesWarning("smart", 30, 30, 1.0004) == null && OutputRules.BlendedFramesWarning("smart", 30, 30, 1.0006) != null,
                "playback speed tolerance is unchanged");
            Assert(OutputRules.BlendedFramesWarning("smart", 60.0001, 59.94, 1) == null, "60 fps footage in a 59.94 project is close enough");
            Assert(OutputRules.BlendedFramesWarning("project", 60, 24, 1, trackVisible: false) == null, "invisible track skips the blending warning");
            Assert(OutputRules.BlendedFramesWarning("force", 30, 60, 0.5, eventMuted: true) == null, "muted event skips the blending warning");
            double[] reach = OutputRules.VelocityReach(new double[] { 1, 1, 1, 1, 1 }, 0.5);
            Assert(Math.Abs(reach[2] - 2) < 1e-9 && reach[0] == 0 && Math.Abs(reach[1] - 2) < 1e-9, "constant speed 1 for 2 s uses 2 s of source");
            reach = OutputRules.VelocityReach(new double[] { 1, 0.25, -1, -1 }, 1);
            Assert(Math.Abs(reach[1] - 0.625) < 1e-9 && Math.Abs(reach[2] - (-0.75)) < 1e-9 && Math.Abs(reach[0] - (-0.75)) < 1e-9, "a reverse ramp goes back below its start");
            Assert(OutputRules.VelocityProblem(600, 0, 3.75, 654, 0.02) == null, "inside the source");
            Assert(OutputRules.VelocityProblem(1, -2, 0, 654, 0.02).Contains("backwards") && OutputRules.VelocityProblem(650, 0, 6, 654, 0.02).Contains("656"),
                "before the start or past the end is refused, with the needed time");
            Assert(OutputRules.CloseMediaRefusal("snapshot", false) == null && OutputRules.CloseMediaRefusal("snapshot", null) == null, "preference off or unreadable: allowed");
            string closing = OutputRules.CloseMediaRefusal("add_generated", true);
            Assert(closing != null && closing.StartsWith("add_generated is refused") && closing.Contains("Keep media open") && closing.Contains("Nothing was changed"),
                "preference on: refused, naming the button and that nothing changed");
            Assert(OutputRules.ForeignSizeBox(0, 0, 3840, 2160, 3840, 2160) == null && OutputRules.ForeignSizeBox(0, 0, 2000, 1125, 3840, 2160) == null, "own size or a free zoom");
            string box = OutputRules.ForeignSizeBox(0, 0, 2560, 1440, 3840, 2160);
            Assert(box != null && box.Contains("2560x1440") && box.Contains("1.5x"), "a full-frame 2560x1440 box on a 4K source is the 1.5x zoom signature");
            Assert(OutputRules.ForeignSizeBox(960, 540, 1920, 1080, 3840, 2160) == null, "a centred 2x zoom is a choice, not a foreign box");
        }

        // Titles & Text needs RTF: escaping, non-ASCII, line breaks, font and size.
        private static void Titles()
        {
            string plain = OutputRules.TitleRtf("FRAG 03", null, 48);
            Assert(plain.StartsWith("{\\rtf1") && plain.EndsWith("\\par}") && plain.Contains("Verdana;") && plain.Contains("\\fs96 FRAG 03"), "plain text wrapped in RTF, 48 pt = fs96");
            Assert(OutputRules.TitleRtf("a{b}c\\d", "Arial", 30).Contains("a\\{b\\}c\\\\d") && OutputRules.TitleRtf("x", "Arial", 30).Contains("Arial;")
                && OutputRules.TitleRtf("x", "Arial", 30).Contains("\\fs60"), "braces and backslashes escaped; font and size used");
            Assert(OutputRules.TitleRtf("\u00e9t\u00e9", null, 48).Contains("\\u233?t\\u233?"), "accents as RTF unicode escapes");
            Assert(OutputRules.TitleRtf("one\ntwo", null, 48).Contains("one\\par two"), "line break becomes a paragraph");
            Assert(OutputRules.TitleRtf("a\tb\rc", null, 48).Contains("a\\tab b\\par c"), "tab and a lone CR survive as RTF controls");
            Assert(OutputRules.TitleRtf("x", "Bad{Font};", 48).Contains("BadFont;"), "font name cannot break the font table");
            string font; double size;
            Assert(OutputRules.TitleStyle(OutputRules.TitleRtf("one\ntwo {x}", "Arial Black", 30.5), out font, out size) && font == "Arial Black" && size == 30.5,
                "font and size read back from a title CutBridge wrote");
            Assert(OutputRules.TitleStyle(plain, out font, out size) && font == "Verdana" && size == 48, "default font and size read back");
            Assert(!OutputRules.TitleStyle("{\\rtf1\\ansi{\\fonttbl\\f0 Arial;}\\f0\\fs40 hi}", out font, out size) && font == null, "an RTF CutBridge did not write is not read");
            Assert(!OutputRules.TitleStyle("FRAG 03", out font, out size) && !OutputRules.TitleStyle(null, out font, out size), "plain text or nothing is not a title style");

            List<double[]> cues = new List<double[]> { new double[] { 0, 1 }, new double[] { 1, 2.5 } }, free = new List<double[]>();
            Func<string, double> chars = delegate(string s) { return s.Length; };
            Equal("A long subtitle line that runs to about", OutputRules.FitLines("A long subtitle line that runs to about", chars, 42), "a line that fits is kept");
            Equal("A long subtitle\nline that runs to\nabout\nseventy characters", OutputRules.FitLines("A long subtitle line that runs to about\nseventy characters", chars, 18),
                  "only lines that do not fit are broken further, at spaces, keeping the breaks already there");
            Equal("extraordinarily\nlong", OutputRules.FitLines("extraordinarily long", chars, 6), "a word wider than the frame stays whole");
            Equal("", OutputRules.FitLines("", chars, 10), "nothing stays nothing");
            Assert(OutputRules.KeepInside(0.15, 0.09, 0.02) == 0.15, "a block that fits keeps its place");
            Assert(Math.Abs(OutputRules.KeepInside(0.15, 0.32, 0.02) - 0.34) < 1e-9, "a tall block near the bottom moves up just enough");
            Assert(Math.Abs(OutputRules.KeepInside(0.85, 0.32, 0.02) - 0.66) < 1e-9, "a tall block near the top moves down just enough");
            Assert(OutputRules.KeepInside(0.15, 0.6, 0.02) == 0.5, "a block taller than the frame is centred");
            Assert(OutputRules.SubtitleConflict(cues, free) == null, "touching cues on an empty track pass");
            string overlap = OutputRules.SubtitleConflict(new List<double[]> { new double[] { 0, 1.2 }, new double[] { 1, 2 } }, free);
            Assert(overlap != null && overlap.StartsWith("Cue 1") && overlap.Contains("overlaps"), "overlapping cues are refused with an overlap message");
            string unordered = OutputRules.SubtitleConflict(new List<double[]> { new double[] { 5, 6 }, new double[] { 1, 2 } }, free);
            Assert(unordered != null && unordered.StartsWith("Cue 1") && unordered.Contains("out of order") && !unordered.Contains("overlap")
                && unordered.Contains("1 s") && unordered.Contains("5 s"), "B8: non-overlapping out-of-order cues report out-of-order instead of overlap");
            Assert(OutputRules.SubtitleConflict(cues, new List<double[]> { new double[] { 2, 4 } }).Contains("already on that track"), "a clip under a cue is refused");
            Assert(OutputRules.SubtitleConflict(cues, new List<double[]> { new double[] { 2.5, 4 } }) == null, "an event right after the last cue passes");
        }

        // Offline media message, heavy-effect guard, transition overlap and the calibrated size estimate.
        private static void PhaseZero()
        {
            string clip = "C:\\m\\clip_a.mp4", prefix = "VEGAS cannot read media: " + clip;
            Assert(OutputRules.MediaRefusal(clip, true, true, false, true) == null, "usable media is accepted whatever the preference");
            string named = OutputRules.MediaRefusal(clip, true, true, true, true);
            Assert(named.StartsWith(prefix) && named.Contains("media pool entry") && named.Contains("Close media files when not the active application")
                && named.Contains("Keep media open"), "offline pool entry names the preference when it is on");
            string plain = OutputRules.MediaRefusal(clip, false, true, true, false);
            Assert(plain.Contains("offline") && !plain.Contains("Close media files"), "the preference is not blamed when it is off");
            Assert(!OutputRules.MediaRefusal(clip, false, true, true, null).Contains("Close media files"), "unknown preference: not blamed");
            Assert(OutputRules.MediaRefusal(clip, false, false, false, true).StartsWith(prefix + " (VEGAS returned no media object"), "media VEGAS did not create");

            Assert(OutputRules.HeavyEffect("Motion Blur", 2160) != null && OutputRules.HeavyEffect("denoise", 1440) != null
                && OutputRules.HeavyEffect("AI Dehaze", 2160).Contains("allow_heavy"), "measured-slow effects are flagged above 1080p");
            Assert(OutputRules.HeavyEffect("Motion Blur", 1080) == null && OutputRules.HeavyEffect("Unsharp Mask", 2160) == null && OutputRules.HeavyEffect(null, 2160) == null,
                "1080p and other effects pass");

            List<double[]> none = new List<double[]>(), before = new List<double[]> { new double[] { 0, 10.5 } }, after = new List<double[]> { new double[] { 9.5, 20 } };
            Assert(OutputRules.TransitionOverlapWarning("in", 10, 20, 0.5, none).Contains("black"), "no neighbour: dip to black is warned");
            Assert(OutputRules.TransitionOverlapWarning("in", 10, 20, 0.5, before) == null, "previous clip overlaps the fade-in");
            Assert(OutputRules.TransitionOverlapWarning("in", 10, 20, 1.0, before) != null, "overlap shorter than the fade is warned");
            Assert(OutputRules.TransitionOverlapWarning("out", 0, 10, 0.5, after) == null, "next clip overlaps the fade-out");
            Assert(OutputRules.TransitionOverlapWarning("out", 0, 10, 0.5, new List<double[]> { new double[] { 9.8, 20 } }) != null,
                "a clip that starts inside the fade-out does not cover it");

            Assert(OutputRules.EstimateRenderBytes(80000000, 2.002, true) == (long)Math.Round(20020000 * OutputRules.GpuSizeFactor), "GPU estimate is calibrated");
            Assert(OutputRules.EstimateRenderBytes(80000000, 2.002, false) == 20020000L && OutputRules.EstimateRenderBytes(0, 2, true) == null, "CPU estimate is plain; unknown stays unknown");
            long measured = 24145793L, estimate = OutputRules.EstimateRenderBytes(80192000, 2.002, true).Value;
            Assert(Math.Abs(estimate - measured) < measured * 0.05, "the calibrated estimate is within 5 % of the measured NVENC render");
        }

        // The approval card's words and numbers, and the panel's GPU/CPU preference note.
        private static void ExportCard()
        {
            Equal("4K UHD", OutputRules.ResolutionLabel(3840, 2160), "UHD label");
            Equal("4K UHD", OutputRules.ResolutionLabel(4096, 2160), "DCI 4K label");
            Equal("2K QHD 1440p", OutputRules.ResolutionLabel(2560, 1440), "1440p label");
            Equal("Full HD 1080p", OutputRules.ResolutionLabel(1920, 1080), "1080p label");
            Equal("Full HD 1080p (vertical)", OutputRules.ResolutionLabel(1080, 1920), "vertical 1080p label");
            Equal("HD 720p", OutputRules.ResolutionLabel(1280, 720), "720p label");
            Equal("Unknown size", OutputRules.ResolutionLabel(0, 0), "missing size");
            Equal("high", OutputRules.BitrateLevel(80000000, 3840, 2160, 59.94), "80 Mbps UHD60 is high");
            Equal("medium", OutputRules.BitrateLevel(12000000, 1920, 1080, 60), "12 Mbps 1080p60 is medium");
            Equal("low", OutputRules.BitrateLevel(4000000, 1920, 1080, 60), "4 Mbps 1080p60 is low");
            Assert(OutputRules.BitrateLevel(0, 1920, 1080, 60) == null, "unknown bitrate has no level");
            Assert(OutputRules.EstimateBytes(80000000, 121.2) == 1212000000L, "80 Mbps for 121.2 s is 1.212 GB");
            Assert(OutputRules.EstimateBytes(0, 10) == null && OutputRules.EstimateBytes(1000, 0) == null, "no estimate without bitrate or duration");
            Equal("1.2 GB", OutputRules.Bytes(1212000000L), "GB");
            Equal("640 MB", OutputRules.Bytes(640000000L), "MB");
            Equal("412.0 GB", OutputRules.Bytes(412000000000L), "free space");
            Equal("1.5 TB", OutputRules.Bytes(1500000000000L), "TB");
            Equal("unknown", OutputRules.Bytes(null), "unknown size");
            Assert(OutputRules.UsesGpu("Internet UHD 2160p 59.94 fps (NVENC)") && !OutputRules.UsesGpu("Internet HD 1080p 59.94 fps"), "NVENC marks the GPU");
            Assert(OutputRules.PreferenceNote("gpu", "Internet UHD 2160p 59.94 fps (NVENC)") == null
                && OutputRules.PreferenceNote("cpu", "Internet HD 1080p 59.94 fps") == null, "a template that matches the preference needs no note");
            Assert(OutputRules.PreferenceNote("gpu", "Internet HD 1080p 59.94 fps").Contains("prefers GPU")
                && OutputRules.PreferenceNote("cpu", "Internet UHD 2160p 59.94 fps (NVENC)").Contains("prefers CPU"), "a mismatch is stated");
            Assert(OutputRules.GpuNote("AVC (H.264)", "Internet UHD 2160p 59.94 fps (NVENC)") == null
                && OutputRules.GpuNote("AVC (H.264)", "Internet HD 1080p 59.94 fps") != null, "GPU note unchanged");
        }

        private static void RenderReceipt()
        {
            Assert(OutputRules.OverlapSeconds(10, 5, 0, 8) == 0, "event after the region: no overlap");
            Assert(OutputRules.OverlapSeconds(0, 3, 15, 60) == 0, "event before the region: no overlap");
            Assert(Math.Abs(OutputRules.OverlapSeconds(10, 10, 15, 60) - 5) < 1e-9, "event straddling the region start");
            Assert(Math.Abs(OutputRules.OverlapSeconds(0, 100, 20, 10) - 10) < 1e-9, "region inside the event");
            Assert(OutputRules.RealtimeFactor(60, 10.4) == 5.77, "realtime factor 60 s in 10.4 s");
            Assert(OutputRules.RealtimeFactor(60, 0) == 0 && OutputRules.RealtimeFactor(0, 5) == 0, "unusable timing gives 0");
            Assert(OutputRules.GpuNote("AVC (H.264)", "Internet HD 1080p 29.97 fps") != null, "CPU-looking AVC template gets a note");
            Assert(OutputRules.GpuNote("AVC (H.264)", "Internet HD 1080p 29.97 fps (NVENC)") == null, "NVENC template: no note");
            Assert(OutputRules.GpuNote("Wave", "Default Template") == null, "audio renderer: no note");
            Assert(OutputRules.GpuNote(null, "x") == null, "null renderer: no note");
        }

        private static void FrameRates()
        {
            Assert(OutputRules.FrameRateVerdict(60, 59.94) == 1, "60 vs 59.94: note");
            Assert(OutputRules.FrameRateVerdict(59.998, 59.94) == 1, "59.998 vs 59.94: note");
            Assert(OutputRules.FrameRateVerdict(24, 23.976) == 1, "24 vs 23.976: note");
            Assert(OutputRules.FrameRateVerdict(120, 119.88) == 1, "120 vs 119.88: note");
            Assert(OutputRules.FrameRateVerdict(144, 120) == 2, "144 vs 120: warning");
            Assert(OutputRules.FrameRateVerdict(60, 29.97) == 2, "60 in a 29.97 render: warning");
            Assert(OutputRules.FrameRateVerdict(30, 30) == 0, "30 vs 30: nothing");
            Assert(OutputRules.FrameRateVerdict(30, 60) == 0, "slower source: nothing");
            Assert(OutputRules.FrameRateVerdict(0, 30) == 0, "no source");
            double ntsc = 30000.0 / 1001;
            double[] r = OutputRules.FrameRegion(510.6, 2, ntsc, 1000);
            Assert(Math.Abs(r[0] * ntsc - 15303) < 1e-6 && Math.Abs(r[1] * ntsc - 60) < 1e-6, "off-grid start moves to the next frame, 60 frames");
            r = OutputRules.FrameRegion(510.6101, 2, ntsc, 1000);
            Assert(Math.Abs(r[0] * ntsc - 15303) < 1e-6, "a start rounded near a frame stays on that frame");
            Assert(Math.Abs(OutputRules.FrameRegion(510.6, 3.3, ntsc, 1000)[1] * ntsc - 99) < 1e-6, "3.3 s is 99 frames");
            r = OutputRules.FrameRegion(1, 1, 30, 10);
            Assert(r[0] == 1 && r[1] == 1, "an on-grid region is unchanged");
            Assert(Math.Abs(OutputRules.FrameRegion(0, 0.01, 30, 10)[1] - 1 / 30.0) < 1e-12, "at least one frame");
            Assert(Math.Abs(OutputRules.FrameRegion(9.9, 0.1, ntsc, 9.95)[1] * ntsc - 2) < 1e-6, "no frame starts after the project end");
        }

        private static void Merge()
        {
            Assert(OutputRules.MergeLimitProblem(32, 32, 2000) == null, "32 tracks and 2000 events are allowed");
            Assert(OutputRules.MergeLimitProblem(33, 0, 1) != null && OutputRules.MergeLimitProblem(0, 33, 1) != null, "33 typed tracks are refused");
            Assert(OutputRules.MergeLimitProblem(1, 1, 2001).Contains("2001 events"), "2001 events are refused with the count");
            Dictionary<string, int> none = new Dictionary<string, int> { { "track effects", 0 }, { "markers", 0 } };
            Assert(OutputRules.MergeWarnings(1920, 1080, 29.97002997, 1920, 1080, 30000.0 / 1001, none).Count == 0, "29.97 and 30000/1001 are equal");
            List<string> warnings = OutputRules.MergeWarnings(1920, 1080, 30, 1280, 720, 29.97,
                new Dictionary<string, int> { { "track effects", 2 }, { "markers", 1 }, { "regions", 0 } });
            Assert(warnings.Count == 4, "size, fps, track effects and markers: " + string.Join(" | ", warnings.ToArray()));
            Assert(warnings[0].Contains("1280x720") && warnings[1].Contains("29.97 fps"), "size and fps are named");
            Assert(warnings[2].StartsWith("2 track effects", StringComparison.Ordinal) && warnings[3].StartsWith("1 markers", StringComparison.Ordinal), "counts lead");
            // The open project and the merged source are refused as save targets, even with overwrite.
            Predicate<string> dirs = delegate(string s) { return s == "D:\\Out"; };
            Predicate<string> merged = delegate(string s) { return OutputRules.SamePath(s, "D:\\Out\\b.veg"); };
            Equal("Output would overwrite a project media source.", OutputRules.OutputProblem("D:\\Out\\B.VEG", true, true, delegate { return true; }, dirs, merged, null), "merged source kept");
        }

        private static void Palette()
        {
            Assert(Math.Abs(Theme.Contrast(0xFFFFFF, 0x000000) - 21) < 1e-9, "white on black is 21:1");
            Assert(Math.Abs(Theme.Contrast(0x777777, 0xFFFFFF) - 4.478) < 0.001, "#777 on white is 4.48:1");
            foreach (int back in Theme.Surfaces)
            {
                foreach (int fore in Theme.Texts)
                    Assert(Theme.Contrast(fore, back) >= 4.5, "text " + fore.ToString("X6") + " on " + back.ToString("X6") + " is below 4.5:1");
                foreach (int mark in Theme.Marks)
                    Assert(Theme.Contrast(mark, back) >= 3, "mark " + mark.ToString("X6") + " on " + back.ToString("X6") + " is below 3:1");
            }
            foreach (int[] pair in Theme.FilledPairs)
                Assert(Theme.Contrast(pair[0], pair[1]) >= 4.5, "text " + pair[0].ToString("X6") + " on its fill " + pair[1].ToString("X6") + " is below 4.5:1");
        }

        private static byte[] Le32(uint value)
        {
            return new byte[] { (byte)(value & 0xFF), (byte)((value >> 8) & 0xFF), (byte)((value >> 16) & 0xFF), (byte)((value >> 24) & 0xFF) };
        }

        private static void Containers(string directory)
        {
            // C4: AVI (RIFF/AVI with hdrl and movi, including odd-sized chunk padding).
            string avi = Path.Combine(directory, "sample.avi");
            byte[] hdrl = Encoding.ASCII.GetBytes("LIST").Concat(Le32(13)).Concat(Encoding.ASCII.GetBytes("hdrl123456789")).Concat(new byte[] { 0 }).ToArray();
            byte[] movi = Encoding.ASCII.GetBytes("LIST").Concat(Le32(8)).Concat(Encoding.ASCII.GetBytes("movi0000")).ToArray();
            byte[] aviBody = Encoding.ASCII.GetBytes("AVI ").Concat(hdrl).Concat(movi).ToArray();
            File.WriteAllBytes(avi, Encoding.ASCII.GetBytes("RIFF").Concat(Le32((uint)aviBody.Length)).Concat(aviBody).ToArray());
            Assert(OutputRules.Mp4Problem(avi, ".avi") == null, "valid AVI passes");
            File.WriteAllBytes(avi, Encoding.ASCII.GetBytes("RIFF").Concat(Le32((uint)(aviBody.Length + 20))).Concat(aviBody).ToArray());
            Assert(OutputRules.Mp4Problem(avi, ".avi") != null, "truncated AVI fails");
            byte[] noMovi = Encoding.ASCII.GetBytes("AVI ").Concat(hdrl).ToArray();
            File.WriteAllBytes(avi, Encoding.ASCII.GetBytes("RIFF").Concat(Le32((uint)noMovi.Length)).Concat(noMovi).ToArray());
            Assert(OutputRules.Mp4Problem(avi, ".avi") != null, "AVI without movi fails");
            File.WriteAllBytes(avi, Encoding.ASCII.GetBytes("NOT_RIFF_DATA_00"));
            Assert(OutputRules.Mp4Problem(avi, ".avi") != null, "garbage AVI fails");

            // C4: MKV / WebM (EBML header + Matroska Segment).
            string mkv = Path.Combine(directory, "sample.mkv");
            byte[] ebml = new byte[] { 0x1A, 0x45, 0xDF, 0xA3, 0x84, 0x42, 0x86, 0x81, 0x01 };
            byte[] segment = new byte[] { 0x18, 0x53, 0x80, 0x67, 0x85, 0x15, 0x49, 0xA9, 0x66, 0x80 };
            File.WriteAllBytes(mkv, ebml.Concat(segment).ToArray());
            Assert(OutputRules.Mp4Problem(mkv, ".mkv") == null && OutputRules.Mp4Problem(mkv, ".webm") == null, "valid MKV/WebM passes");
            byte[] voidEl = new byte[] { 0xEC, 0x82, 0x00, 0x00 };
            byte[] unknownSeg = new byte[] { 0x18, 0x53, 0x80, 0x67, 0x01, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0x15, 0x49, 0xA9, 0x66, 0x80 };
            File.WriteAllBytes(mkv, ebml.Concat(voidEl).Concat(unknownSeg).ToArray());
            Assert(OutputRules.Mp4Problem(mkv, ".mkv") == null, "MKV with Void and unknown-size Segment passes");
            File.WriteAllBytes(mkv, ebml);
            Assert(OutputRules.Mp4Problem(mkv, ".mkv") != null, "MKV without Segment fails");
            File.WriteAllBytes(mkv, new byte[] { 0x1A, 0x45, 0xDF, 0xA3, 0x84, 0x42, 0x86, 0x81, 0x01, 0x18, 0x53, 0x80, 0x67, 0x90, 0x00 });
            Assert(OutputRules.Mp4Problem(mkv, ".mkv") != null, "truncated MKV Segment fails");
            File.WriteAllBytes(mkv, new byte[] { 0x00, 0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x07 });
            Assert(OutputRules.Mp4Problem(mkv, ".mkv") != null, "garbage MKV fails");

            // C4: MXF (SMPTE ST 377-1 Header Partition Pack KLV, optional run-in, BER length >= 88).
            string mxf = Path.Combine(directory, "sample.mxf");
            byte[] mxfKey = new byte[] { 0x06, 0x0E, 0x2B, 0x34, 0x02, 0x05, 0x01, 0x01, 0x0D, 0x01, 0x02, 0x01, 0x01, 0x02, 0x04, 0x00 };
            byte[] mxfBody = new byte[88];
            File.WriteAllBytes(mxf, mxfKey.Concat(new byte[] { 0x81, 88 }).Concat(mxfBody).ToArray());
            Assert(OutputRules.Mp4Problem(mxf, ".mxf") == null, "valid MXF passes");
            File.WriteAllBytes(mxf, new byte[32].Concat(mxfKey).Concat(new byte[] { 88 }).Concat(mxfBody).ToArray());
            Assert(OutputRules.Mp4Problem(mxf, ".mxf") == null, "valid MXF with run-in and short BER length passes");
            File.WriteAllBytes(mxf, mxfKey.Concat(new byte[] { 0x81, 88 }).Concat(new byte[20]).ToArray());
            Assert(OutputRules.Mp4Problem(mxf, ".mxf") != null, "truncated MXF Partition Pack fails");
            File.WriteAllBytes(mxf, mxfKey.Concat(new byte[] { 40 }).Concat(new byte[100]).ToArray());
            Assert(OutputRules.Mp4Problem(mxf, ".mxf").Contains("too short"), "short MXF Partition Pack (<88 bytes) fails");
            byte[] mxfFooterKey = new byte[] { 0x06, 0x0E, 0x2B, 0x34, 0x02, 0x05, 0x01, 0x01, 0x0D, 0x01, 0x02, 0x01, 0x01, 0x04, 0x04, 0x00 };
            byte[] headerWithFooter = new byte[88];
            headerWithFooter[31] = 106; // FooterPartition offset = 16 + 2 + 88 = 106
            byte[] completeMxf = mxfKey.Concat(new byte[] { 0x81, 88 }).Concat(headerWithFooter).Concat(mxfFooterKey).Concat(new byte[] { 88 }).Concat(new byte[88]).ToArray();
            File.WriteAllBytes(mxf, completeMxf);
            Assert(OutputRules.ContainerProblem(mxf, ".mxf") == null, "valid MXF with Footer Partition Pack passes");
            File.WriteAllBytes(mxf, completeMxf.Take(120).ToArray());
            Assert(OutputRules.ContainerProblem(mxf, ".mxf").Contains("Footer"), "MXF truncated before Footer Partition Pack fails");
            File.WriteAllBytes(mxf, new byte[120]);
            Assert(OutputRules.Mp4Problem(mxf, ".mxf") != null, "garbage MXF fails");

            // C4: MP4 truncated atom and 64-bit extended size (size == 1).
            string mp4Edge = Path.Combine(directory, "edge.mp4");
            byte[] ftyp = new byte[] { 0, 0, 0, 12, (byte)'f', (byte)'t', (byte)'y', (byte)'p', 0, 0, 0, 0 };
            byte[] moov = new byte[] { 0, 0, 0, 8, (byte)'m', (byte)'o', (byte)'o', (byte)'v' };
            byte[] mdat64 = new byte[] { 0, 0, 0, 1, (byte)'m', (byte)'d', (byte)'a', (byte)'t', 0, 0, 0, 0, 0, 0, 0, 20, 1, 2, 3, 4 };
            File.WriteAllBytes(mp4Edge, ftyp.Concat(mdat64).Concat(moov).ToArray());
            Assert(OutputRules.ContainerProblem(mp4Edge, ".mp4") == null, "valid 64-bit mp4 atom passes");
            byte[] truncMdat = new byte[] { 0, 0, 0, 99, (byte)'m', (byte)'d', (byte)'a', (byte)'t', 1, 2, 3, 4 };
            File.WriteAllBytes(mp4Edge, ftyp.Concat(moov).Concat(truncMdat).ToArray());
            Assert(OutputRules.ContainerProblem(mp4Edge, ".mp4").Contains("truncated"), "truncated mp4 atom after moov fails");

            // C5: a held file is retried; still held, it is not refused (the render path deletes what is refused).
            string lockedMp4 = Path.Combine(directory, "locked.mp4");
            byte[] validMp4 = ftyp.Concat(moov).ToArray();
            File.WriteAllBytes(lockedMp4, validMp4);
            using (new FileStream(lockedMp4, FileMode.Open, FileAccess.ReadWrite, FileShare.None))
                Assert(OutputRules.ContainerProblem(lockedMp4, ".mp4", 2) == null, "a held mp4 is left to the other checks: refusing it would delete a finished render");
            File.WriteAllBytes(lockedMp4, ftyp);   // no moov: only the retry can see it
            FileStream transient = new FileStream(lockedMp4, FileMode.Open, FileAccess.ReadWrite, FileShare.None);
            Thread releaser = new Thread(delegate() { Thread.Sleep(120); transient.Dispose(); });
            releaser.Start();
            try { Assert(OutputRules.ContainerProblem(lockedMp4, ".mp4") != null, "a broken mp4 held for a moment is still refused once released"); }
            finally { releaser.Join(10000); }
        }

        private static void SnapshotAndPanelRules()
        {
            // C6: flat frame OR non-flat frame matching a previous snapshot batch after a change or at another timestamp triggers retake.
            Dictionary<string, double> previous = new Dictionary<string, double>(StringComparer.Ordinal) { { "hashA", 5.0 }, { "hashB", 10.0 } };
            Assert(OutputRules.ShouldRetakeSnapshot(0.5, "hashNew", previous, "rev1", "rev1", 1.0), "flat picture always retaken");
            Assert(!OutputRules.ShouldRetakeSnapshot(40.0, "hashNew", previous, "rev1", "rev2", 5.0), "new non-flat picture not retaken");
            Assert(OutputRules.ShouldRetakeSnapshot(40.0, "hashA", previous, "rev1", "rev1", 7.0), "previous batch frame at a different timestamp triggers retake");
            Assert(OutputRules.ShouldRetakeSnapshot(40.0, "hashA", previous, "rev1", "rev2", 5.0), "previous batch frame after a revision change triggers retake");
            Assert(!OutputRules.ShouldRetakeSnapshot(40.0, "hashA", previous, "rev1", "rev1", 5.0), "same frame at same timestamp and unchanged revision does not waste a retake");
            Assert(!OutputRules.ShouldRetakeSnapshot(40.0, "hashA", null, null, "rev1", 5.0), "first batch with no history does not retake non-flat frame");

            // C11: Stop and panel close are allowed while a render waits for approval, blocked only while a command actively runs.
            Assert(OutputRules.CanStopConnector(false, false, false), "stopped connector can start");
            Assert(OutputRules.CanStopConnector(true, false, false), "idle running connector can stop");
            Assert(OutputRules.CanStopConnector(true, true, true), "awaiting-approval render can stop");
            Assert(!OutputRules.CanStopConnector(true, true, false), "actively executing command blocks stop");
            Assert(OutputRules.CanClosePanel(false, false), "idle panel can close");
            Assert(OutputRules.CanClosePanel(true, true), "panel awaiting render approval can close");
            Assert(!OutputRules.CanClosePanel(true, false), "panel blocks close while a command executes");

            // S1: approval card attention fires once on appearance, stops on clearance, and stays silent in preview.
            Assert(OutputRules.ApprovalAttentionChange(false, true, false) == 1, "S1: appearing approval card starts taskbar flash and chime");
            Assert(OutputRules.ApprovalAttentionChange(true, true, false) == 0, "S1: steady waiting approval card does not re-chime");
            Assert(OutputRules.ApprovalAttentionChange(true, false, false) == -1, "S1: cleared approval card stops taskbar flashing");
            Assert(OutputRules.ApprovalAttentionChange(false, false, false) == 0, "S1: idle state needs no attention change");
            Assert(OutputRules.ApprovalAttentionChange(false, true, true) == 0 && OutputRules.ApprovalAttentionChange(true, false, true) == 0,
                "S1: preview window never flashes or chimes");

            // A card that has just appeared takes no answer: a click meant for the control it moved would approve an export.
            Assert(!OutputRules.ApprovalArmed(0) && !OutputRules.ApprovalArmed(1999), "a press right after the approval card appears answers nothing");
            Assert(OutputRules.ApprovalArmed(2000), "the approval card answers after two quiet seconds");

            // S2: Keep media open chip refreshes when KeepMediaAlwaysOpen changes even if CloseMediaOnFocusLoss stays null.
            Assert(OutputRules.ShouldRefreshMediaChip(null, null, true, false),
                "S2: saved Keep media open loaded on Start refreshes chip even when VEGAS preference is unreadable (null -> null)");
            Assert(!OutputRules.ShouldRefreshMediaChip(null, null, true, true),
                "S2: unchanged unreadable preference and toggle skips redundant refresh");
            Assert(OutputRules.ShouldRefreshMediaChip(null, null, false, null),
                "S2: invalidated shownKeepMedia forces refresh even when preference stays null");
            Assert(OutputRules.ShouldRefreshMediaChip(true, false, false, false),
                "S2: changed VEGAS close-media preference refreshes chip");
        }

        private static void MutationValidationAndRollback()
        {
            // A2: effect parameter batch and keyframe validation runs across all parameters before any write.
            Assert(OutputRules.ParameterKeyframeTimeProblem(0, -1, 5) == null && OutputRules.ParameterKeyframeTimeProblem(5.0000005, 0, 5) == null,
                "A2: valid parameter keyframe times pass");
            Assert(OutputRules.ParameterKeyframeTimeProblem(1, 1, 5).Contains("strictly increasing"), "A2: equal parameter keyframe times refused");
            Assert(OutputRules.ParameterKeyframeTimeProblem(6, 1, 5).Contains("beyond the target duration (5 s)"), "A2: parameter keyframe beyond duration refused");

            Dictionary<string, OutputRules.EffectParameterInfo> fxParams = new Dictionary<string, OutputRules.EffectParameterInfo>(StringComparer.Ordinal)
            {
                { "Brightness", new OutputRules.EffectParameterInfo { Type = "Double", CanAnimate = true } },
                { "Mode", new OutputRules.EffectParameterInfo { Type = "Choice", CanAnimate = false, Choices = new[] { "Normal", "Vivid" } } },
                { "Steps", new OutputRules.EffectParameterInfo { Type = "Integer", CanAnimate = false } },
                { "Color", new OutputRules.EffectParameterInfo { Type = "RGBA", CanAnimate = false } },
                { "Tint", new OutputRules.EffectParameterInfo { Type = "RGB", CanAnimate = false } },
                { "Static", new OutputRules.EffectParameterInfo { Type = "Double", CanAnimate = false } },
                { "Enabled", new OutputRules.EffectParameterInfo { Type = "Boolean", CanAnimate = false } },
                { "Location", new OutputRules.EffectParameterInfo { Type = "Double2D", CanAnimate = false } },
                { "Text", new OutputRules.EffectParameterInfo { Type = "String", CanAnimate = false } }
            };
            List<OutputRules.EffectParameterRequest> validBatch = new List<OutputRules.EffectParameterRequest>
            {
                new OutputRules.EffectParameterRequest { Name = "Brightness", Field = "keyframes", KeyframeTimes = new[] { 0.0, 1.5, 4.0 } },
                new OutputRules.EffectParameterRequest { Name = "Mode", Field = "choice", Choice = "Vivid" },
                new OutputRules.EffectParameterRequest { Name = "Steps", Field = "number", Number = 3 },
                new OutputRules.EffectParameterRequest { Name = "Color", Field = "color", Color = new[] { 1.0, 0.5, 0.0, 1.0 } },
                new OutputRules.EffectParameterRequest { Name = "Tint", Field = "color", Color = new[] { 0.2, 0.3, 0.4 } },
                new OutputRules.EffectParameterRequest { Name = "Enabled", Field = "boolean" },
                new OutputRules.EffectParameterRequest { Name = "Location", Field = "point" },
                new OutputRules.EffectParameterRequest { Name = "Text", Field = "text" }
            };
            Assert(OutputRules.ValidateEffectParameters("Glow", true, fxParams, "Available parameters: Brightness.", validBatch, 4.0) == null,
                "A2: valid multi-parameter batch passes upfront validation");
            List<OutputRules.EffectParameterRequest> badThird = new List<OutputRules.EffectParameterRequest>
            {
                new OutputRules.EffectParameterRequest { Name = "Brightness", Field = "number", Number = 0.2 },
                new OutputRules.EffectParameterRequest { Name = "Mode", Field = "choice", Choice = "Normal" },
                new OutputRules.EffectParameterRequest { Name = "Missing", Field = "number", Number = 1 }
            };
            string missingError = OutputRules.ValidateEffectParameters("Glow", true, fxParams, "Available parameters: Brightness, Mode.", badThird, 4.0);
            Assert(missingError != null && missingError.Contains("no parameter 'Missing'") && missingError.Contains("Available parameters"),
                "A2: bad third parameter fails whole batch before any write");
            string badChoice = OutputRules.ValidateEffectParameters("Glow", true, fxParams, "",
                new List<OutputRules.EffectParameterRequest> { new OutputRules.EffectParameterRequest { Name = "Mode", Field = "choice", Choice = "Nope" } }, 4.0);
            Assert(badChoice != null && badChoice.Contains("no choice 'Nope'"), "A2: unknown choice refused upfront");
            string badInt = OutputRules.ValidateEffectParameters("Glow", true, fxParams, "",
                new List<OutputRules.EffectParameterRequest> { new OutputRules.EffectParameterRequest { Name = "Steps", Field = "number", Number = 2.5 } }, 4.0);
            Assert(badInt != null && badInt.Contains("Integer"), "A2: non-integer for Integer parameter refused upfront");
            string badColor = OutputRules.ValidateEffectParameters("Glow", true, fxParams, "",
                new List<OutputRules.EffectParameterRequest> { new OutputRules.EffectParameterRequest { Name = "Color", Field = "color", Color = new[] { 1.2, 0.0, 0.0 } } }, 4.0);
            Assert(badColor != null && badColor.Contains("0..1"), "A2: out-of-range color channel refused upfront");
            string badKeyframe = OutputRules.ValidateEffectParameters("Glow", true, fxParams, "",
                new List<OutputRules.EffectParameterRequest> { new OutputRules.EffectParameterRequest { Name = "Brightness", Field = "keyframes", KeyframeTimes = new[] { 0.0, 2.0, 5.5 } } }, 4.0);
            Assert(badKeyframe != null && badKeyframe.Contains("beyond the target duration"), "A2: late out-of-bounds keyframe fails whole batch before first keyframe");
            string notAnim = OutputRules.ValidateEffectParameters("Glow", true, fxParams, "",
                new List<OutputRules.EffectParameterRequest> { new OutputRules.EffectParameterRequest { Name = "Static", Field = "keyframes", KeyframeTimes = new[] { 0.0 } } }, 4.0);
            Assert(notAnim != null && notAnim.Contains("animatable Double"), "A2: non-animatable Double parameter refuses keyframes upfront");
            string notOfx = OutputRules.ValidateEffectParameters("Legacy", false, fxParams, "",
                new List<OutputRules.EffectParameterRequest> { new OutputRules.EffectParameterRequest { Name = "Brightness", Field = "number", Number = 0 } }, 4.0);
            Assert(notOfx != null && notOfx.Contains("no OFX parameters"), "A2: non-OFX plug-in refused upfront");

            // A4: all requested pan/crop keyframes must match distinct stored VEGAS keyframes before any bounds are mutated.
            int[] matched;
            Assert(OutputRules.MatchKeyframeTimes(new[] { 0.0, 2.0, 4.0 }, new[] { 0.0, 2.0001, 4.0 }, 0.0005, out matched) == null
                && matched[0] == 0 && matched[1] == 1 && matched[2] == 2, "A4: all keyframes within tolerance match distinctly");
            string unmatched = OutputRules.MatchKeyframeTimes(new[] { 0.0, 1.5, 3.0 }, new[] { 0.0, 1.504, 3.0 }, 0.0005, out matched);
            Assert(unmatched != null && unmatched.Contains("1.5 s"), "A4: snapped keyframe outside 0.0005 s fails before mutating keyframe 0");
            string duplicate = OutputRules.MatchKeyframeTimes(new[] { 0.0, 0.0002 }, new[] { 0.0 }, 0.0005, out matched);
            Assert(duplicate != null && duplicate.Contains("0.0002 s"), "A4: two requested keyframes cannot alias one stored keyframe");

            // A3 / A4 / A5 / B7: rollback errors are appended to the primary error instead of swallowed.
            Equal("primary", OutputRules.RollbackFailureMessage("primary", new List<string>()), "A5: clean rollback keeps primary error unchanged");
            string combined = OutputRules.RollbackFailureMessage("audio failed.", new List<string> { "event 42: locked", "event 43: E_FAIL" });
            Assert(combined.StartsWith("audio failed.") && combined.Contains("Rollback also failed") && combined.Contains("event 42: locked") && combined.Contains("event 43: E_FAIL"),
                "A5: failed rollback names every target whose rollback threw");

            // A6 / B5: partial progress note appends count and field name only when count > 0.
            Equal("boom.", OutputRules.PartialProgressMessage("boom.", 0, "event was already added", "events were already added", "added_events"),
                "A6: zero added events leaves error unchanged");
            string oneEvent = OutputRules.PartialProgressMessage("boom.", 1, "event was already added", "events were already added", "added_events");
            Assert(oneEvent.Contains("1 event was already added") && oneEvent.Contains("added_events"), "A6: singular partial event note");
            string sixEvents = OutputRules.PartialProgressMessage("boom.", 6, "event was already added", "events were already added", "added_events");
            Assert(sixEvents.Contains("6 events were already added") && sixEvents.Contains("added_events"), "A6: plural partial event note");
            string twoProxies = OutputRules.PartialProgressMessage("boom.", 2, "proxy was already started", "proxies were already started", "started");
            Assert(twoProxies.Contains("2 proxies were already started") && twoProxies.Contains("started"), "B5: plural partial proxy note");

            // A7: any length or start drift on PlaybackRate change (even below 0.0005 s) is restored.
            Assert(!OutputRules.ShouldRestoreTime(4000000000L, 4000000000L), "A7: exact unchanged timecode skips setter");
            Assert(OutputRules.ShouldRestoreTime(4000400000L, 4000000000L), "A7: 0.4 ms drift (below old 0.5 ms threshold) is restored");
            Assert(OutputRules.ShouldRestoreTime(4000000001L, 4000000000L), "A7: single-tick drift is restored");

            // Revision take-path cache: reused only for the same event and take signature, read again otherwise.
            int reads = 0;
            Func<string> readA = delegate { reads++; return @"C:\a.mp4"; };
            Dictionary<long, string[]> cache = new Dictionary<long, string[]>();
            string sigA = OutputRules.TakeSignature("a.mp4", 0, false);
            cache[7] = OutputRules.TakePath(cache, 7, sigA, readA);
            Assert(reads == 1 && cache[7][1] == @"C:\a.mp4", "take path read once for an unknown event");
            Assert(OutputRules.TakePath(cache, 7, sigA, readA)[1] == @"C:\a.mp4" && reads == 1, "same event and signature reuse the path");
            OutputRules.TakePath(cache, 8, sigA, readA);
            Assert(reads == 2, "another event reads its own path");
            foreach (string changed in new string[] { OutputRules.TakeSignature("b.mp4", 0, false), OutputRules.TakeSignature("a.mp4", 1, false),
                OutputRules.TakeSignature("a.mp4", 0, true), OutputRules.TakeSignature(null, 0, false) })
            {
                int before = reads;
                OutputRules.TakePath(cache, 7, changed, readA);
                Assert(reads == before + 1, "a changed take signature reads the path again: " + changed);
            }
            Assert(OutputRules.TakeSignature("a:1", 0, false) != OutputRules.TakeSignature("a", 10, false), "take signature is length-prefixed");
            OutputRules.TakePath(null, 7, sigA, readA);
            Assert(reads == 7, "no cache reads every path");

            // B6: generated media pool removal tries KeyString first (then distinct FilePath) and refuses mismatched MediaIDs.
            List<string> bothKeys = OutputRules.GeneratedMediaKeys("gen-key-1", "Titles & Text");
            Assert(bothKeys.Count == 2 && bothKeys[0] == "gen-key-1" && bothKeys[1] == "Titles & Text", "B6: KeyString tried before display FilePath");
            List<string> dedupKeys = OutputRules.GeneratedMediaKeys("same", "same");
            Assert(dedupKeys.Count == 1 && dedupKeys[0] == "same", "B6: duplicate key is not tried twice");
            List<string> fallbackKeys = OutputRules.GeneratedMediaKeys("", "C:\\a.png");
            Assert(fallbackKeys.Count == 1 && fallbackKeys[0] == "C:\\a.png", "B6: falls back to FilePath when KeyString is empty");
            Assert(OutputRules.GeneratedMediaKeys("", "").Count == 0 && OutputRules.GeneratedMediaKeys(null, null).Count == 0, "B6: empty when neither key exists");
            Assert(OutputRules.CanRemovePooledMedia(true, "gen-key-1", 42u, 42u), "B6: matching MediaID allows removal");
            Assert(!OutputRules.CanRemovePooledMedia(true, "gen-key-1", 99u, 42u), "B6: mismatched MediaID refuses removal so another pool entry is untouched");
            Assert(!OutputRules.CanRemovePooledMedia(true, "gen-key-1", null, 42u), "B6: unresolved pool key refuses removal");
            Assert(!OutputRules.CanRemovePooledMedia(false, "gen-key-1", 42u, 42u), "B6: invalid media refuses removal");

            // B7: extra takes left by a throwing AddTake are removed back-to-front down to countBefore.
            List<int> none = OutputRules.ExtraTakeIndices(1, 1);
            Assert(none.Count == 0, "B7: no extra takes when count unchanged");
            List<int> oneExtra = OutputRules.ExtraTakeIndices(1, 2);
            Assert(oneExtra.Count == 1 && oneExtra[0] == 1, "B7: single partly-added take indexed at countBefore");
            List<int> twoExtra = OutputRules.ExtraTakeIndices(1, 3);
            Assert(twoExtra.Count == 2 && twoExtra[0] == 2 && twoExtra[1] == 1, "B7: multiple extra takes removed back-to-front");
            Assert(OutputRules.ExtraTakeIndices(-1, 2).Count == 0 && OutputRules.ExtraTakeIndices(2, 1).Count == 0, "B7: invalid or smaller counts yield no removals");
        }

        private static void PlacementAndPreflight()
        {
            // A1: off-grid video clip starts warn (including 59.94 fps 60000/1001), on-grid starts pass.
            double fps5994 = 60000.0 / 1001;
            Assert(OutputRules.OffGridStartWarning(0, fps5994, 0, "a.mp4") == null, "A1: start 0 is on-grid");
            Assert(OutputRules.OffGridStartWarning(1.001, fps5994, 0, "a.mp4") == null, "A1: exact frame 60 at 59.94 fps is on-grid");
            Assert(OutputRules.OffGridStartWarning(1361 / fps5994, fps5994, 0, "baked.mp4") == null, "A1: exact frame 1361 at 59.94 fps is on-grid");
            Assert(OutputRules.OffGridStartWarning(1.5, 30, 0, "a.mp4") == null, "A1: exact frame 45 at 30 fps is on-grid");
            Assert(OutputRules.OffGridStartWarning(22.708, 0, 0, "a.mp4") == null, "A1: non-positive fps skips grid check");
            string off5994 = OutputRules.OffGridStartWarning(22.708, fps5994, 0, "baked.mp4");
            Assert(off5994 != null && off5994.Contains("baked.mp4") && off5994.Contains("22.708 s") && off5994.Contains("1361") && off5994.Contains("frame 1"),
                "A1: 22.708 s at 59.94 fps warns with nearest frame and frame-1 risk");
            string off30 = OutputRules.OffGridStartWarning(1.01, 30, 2, null);
            Assert(off30 != null && off30.StartsWith("Clip 2 ") && off30.Contains("30"), "A1: off-grid at 30 fps warns without label");
            Assert(OutputRules.MoreOffGridWarning(0) == null && OutputRules.MoreOffGridWarning(OutputRules.OffGridWarningsListed) == null,
                "A1: no summary line while every off-grid clip is listed");
            Equal("1 more video clip starts off the frame grid (not listed). Compute start as frame / fps and keep 6 decimals.",
                OutputRules.MoreOffGridWarning(OutputRules.OffGridWarningsListed + 1), "A1: one clip beyond the listed ones is counted");
            Assert(OutputRules.MoreOffGridWarning(256).StartsWith("251 more video clips start "), "A1: 256 off-grid clips give five warnings and one count");

            // B1: Track Motion + mismatched template size is a problem; mismatch without Track Motion is a warning.
            Assert(!OutputRules.HasCustomTrackMotion(false, new List<double[]> { new double[] { 0, 0, 1920, 1080, 0 } }, 1920, 1080),
                "B1: untouched full-frame track has no custom Track Motion");
            Assert(!OutputRules.HasCustomTrackMotion(false, new List<double[]>(), 1920, 1080), "B1: empty keyframe list with HasMotionData=false is default");
            Assert(OutputRules.HasCustomTrackMotion(true, new List<double[]> { new double[] { 0, 0, 1920, 1080, 0 } }, 1920, 1080),
                "B1: HasMotionData=true flags active Track Motion");
            Assert(OutputRules.HasCustomTrackMotion(false, new List<double[]> { new double[] { 500, 250, 640, 360, 0 } }, 1920, 1080),
                "B1: PiP box detects custom Track Motion");
            Assert(OutputRules.HasCustomTrackMotion(false, new List<double[]> { new double[] { 0, 0, 1920, 1080, 0 }, new double[] { 10, 0, 1920, 1080, 0 } }, 1920, 1080),
                "B1: multiple keyframes detect custom Track Motion");
            Assert(OutputRules.HasCustomTrackMotion(false, new List<double[]> { new double[] { 0, 0, 1920, 1080, 15 } }, 1920, 1080),
                "B1: rotated Track Motion detected");
            string code, severity;
            Assert(OutputRules.TemplateSizeFinding(1920, 1080, 1920, 1080, true, out code, out severity) == null && code == null && severity == null,
                "B1: matching project and template sizes produce no finding");
            Assert(OutputRules.TemplateSizeFinding(1920, 1080, 0, 0, true, out code, out severity) == null, "B1: unknown template size produces no finding");
            string pipProblem = OutputRules.TemplateSizeFinding(1920, 1080, 3840, 2160, true, out code, out severity);
            Assert(pipProblem != null && severity == "problem" && code == "track_motion_template_size" && pipProblem.Contains("3840x2160") && pipProblem.Contains("1920x1080") && pipProblem.Contains("output units"),
                "B1: Track Motion + larger template is a problem");
            string plainMismatch = OutputRules.TemplateSizeFinding(1080, 1920, 3840, 2160, false, out code, out severity);
            Assert(plainMismatch != null && severity == "warning" && code == "template_size_mismatch" && plainMismatch.Contains("3840x2160") && plainMismatch.Contains("1080x1920"),
                "B1: mismatched template without Track Motion stays a warning (9:16-on-UHD workflow)");
            string unreadMotion = OutputRules.UnreadableTrackMotionWarning(1920, 1080, 3840, 2160, "E_UNEXPECTED");
            Assert(unreadMotion.Contains("Track Motion") && unreadMotion.Contains("3840x2160") && unreadMotion.Contains("E_UNEXPECTED"),
                "B1: unreadable Track Motion produces explicit warning");

            // B2: only SrcAlpha / SrcAlpha3D tracks cover a black backdrop; Multiply track gaps over lower footage are problems.
            Assert(OutputRules.CoversBackdrop("SrcAlpha") && OutputRules.CoversBackdrop("SrcAlpha3D"), "B2: SrcAlpha modes cover backdrop");
            foreach (string mode in new[] { "Multiply", "Add", "Subtract", "Screen", "Overlay", "HardLight", "Dodge", "Burn", "Darken", "Lighten", "Difference", "DifferenceSquared", "Cut", "Custom", "Invalid", "", null })
                Assert(!OutputRules.CoversBackdrop(mode), "B2: " + (mode ?? "<null>") + " does not cover a black backdrop");
            List<double[]> mGaps = OutputRules.MultiplyGaps(
                new List<double[]> { new double[] { 2, 4 } },
                new List<double[]> { new double[] { 0, 5 }, new double[] { 6, 10 } },
                10, 0.5 / 60);
            Assert(mGaps.Count == 3
                && Math.Abs(mGaps[0][0] - 0) < 1e-9 && Math.Abs(mGaps[0][1] - 2) < 1e-9
                && Math.Abs(mGaps[1][0] - 4) < 1e-9 && Math.Abs(mGaps[1][1] - 5) < 1e-9
                && Math.Abs(mGaps[2][0] - 6) < 1e-9 && Math.Abs(mGaps[2][1] - 10) < 1e-9,
                "B2: Multiply gaps intersect with lower covered footage without double-reporting the footage gap [5, 6]");
            Assert(OutputRules.MultiplyGaps(new List<double[]> { new double[] { 0, 10 } }, new List<double[]> { new double[] { 0, 10 } }, 10, 0.5 / 60).Count == 0,
                "B2: Multiply track filled with white solids has no multiply_gap");
            Assert(OutputRules.MultiplyGaps(new List<double[]> { new double[] { 2, 4 } }, new List<double[]>(), 10, 0.5 / 60).Count == 0,
                "B2: Multiply track with no lower covered footage reports no multiply_gap");

            // B3: unreadable velocity envelope emits a warning instead of skipping silently.
            string vWarn = OutputRules.UnreadableVelocityWarning("E_FAIL");
            Assert(vWarn.Contains("Velocity envelope") && vWarn.Contains("E_FAIL") && vWarn.Contains("source overrun"),
                "B3: unreadable velocity warning names error and unchecked overrun");
            Assert(OutputRules.UnreadableVelocityWarning(null).Contains("Velocity envelope"), "B3: handles empty error message");

            // B4: track insertion index bounds 0..trackCount.
            Assert(OutputRules.TrackInsertProblem(0, 0) == null && OutputRules.TrackInsertProblem(0, 3) == null
                && OutputRules.TrackInsertProblem(1, 3) == null && OutputRules.TrackInsertProblem(3, 3) == null,
                "B4: insertion indices 0..trackCount are valid");
            Assert(OutputRules.TrackInsertProblem(-1, 3).Contains("out of range") && OutputRules.TrackInsertProblem(4, 3).Contains("0..3"),
                "B4: out-of-range insertion indices are refused");

            // B9: PreflightSummary error keeps null counts + error, and ApprovalCard formats it visibly instead of staying silent.
            Dictionary<string, object> errSummary = OutputRules.PreflightSummaryError("COM failure");
            Assert(errSummary.ContainsKey("problems") && errSummary["problems"] == null
                && errSummary.ContainsKey("warnings") && errSummary["warnings"] == null
                && errSummary.ContainsKey("first_problem") && errSummary["first_problem"] == null
                && (string)errSummary["error"] == "COM failure",
                "B9: PreflightSummaryError sets honest null counts and error text");
            string errCard = OutputRules.PreflightCardNote(errSummary);
            Assert(errCard != null && errCard.Contains("Preflight failed") && errCard.Contains("COM failure"),
                "B9: ApprovalCard shows preflight failure warning instead of approving blind");
            string legacyErrCard = OutputRules.PreflightCardNote(new Dictionary<string, object> { { "error", "boom" } });
            Assert(legacyErrCard != null && legacyErrCard.Contains("boom"), "B9: error-only dictionary still surfaces warning");
            string probCard = OutputRules.PreflightCardNote(new Dictionary<string, object> { { "problems", 2 }, { "warnings", 1 }, { "first_problem", "Gap at 1 s" } });
            Equal("Preflight: 2 problems. Gap at 1 s", probCard, "B9: problem count and first problem formatted");
            Assert(OutputRules.PreflightCardNote(new Dictionary<string, object> { { "problems", 0 }, { "warnings", 2 }, { "first_problem", null } }) == null,
                "B9: clean preflight returns null note");
            Assert(OutputRules.PreflightCardNote(null) == null, "B9: missing preflight returns null note");
        }

        private sealed class FakePanel
        {
            internal bool Disposed;
            internal int Activated;
        }

        private static void RevisionAndPanelLifecycle()
        {
            // R1: track revision header must distinguish mute and solo on both video and audio tracks.
            string v00 = OutputRules.TrackHeader(0, true, 3, false, false);
            string v10 = OutputRules.TrackHeader(0, true, 3, true, false);
            string v01 = OutputRules.TrackHeader(0, true, 3, false, true);
            string v11 = OutputRules.TrackHeader(0, true, 3, true, true);
            HashSet<string> videoStates = new HashSet<string> { v00, v10, v01, v11 };
            Assert(videoStates.Count == 4, "R1: all four mute/solo states produce distinct video track headers");
            string a00 = OutputRules.TrackHeader(0, false, 3, false, false);
            string a10 = OutputRules.TrackHeader(0, false, 3, true, false);
            string a01 = OutputRules.TrackHeader(0, false, 3, false, true);
            string a11 = OutputRules.TrackHeader(0, false, 3, true, true);
            HashSet<string> audioStates = new HashSet<string> { a00, a10, a01, a11 };
            Assert(audioStates.Count == 4 && !videoStates.Contains(a00), "R1: all four mute/solo states produce distinct audio track headers, distinct from video");
            Assert(OutputRules.TrackHeader(0, true, 3, false, false) != OutputRules.TrackHeader(1, true, 3, false, false), "R1: track index changes header");
            Assert(OutputRules.TrackHeader(0, true, 3, false, false) != OutputRules.TrackHeader(0, true, 4, false, false), "R1: event count changes header");

            // W1: failed Show/StartBridge disposes the newly created panel and leaves slot null; failed Activate keeps live panel.
            FakePanel slot = null;
            List<FakePanel> created = new List<FakePanel>();
            bool threw = false;
            try
            {
                OutputRules.OpenPanel(
                    ref slot,
                    delegate(FakePanel p) { return p.Disposed; },
                    delegate { FakePanel p = new FakePanel(); created.Add(p); return p; },
                    delegate(FakePanel p) { throw new InvalidOperationException("show failed"); },
                    delegate(FakePanel p) { p.Activated++; },
                    delegate(FakePanel p) { p.Disposed = true; });
            }
            catch (InvalidOperationException error) { threw = error.Message == "show failed"; }
            Assert(threw && slot == null && created.Count == 1 && created[0].Disposed,
                "W1: failed open disposes created panel, keeps slot null, and rethrows original error");

            // Dispose throwing must not mask the primary open error.
            threw = false;
            try
            {
                OutputRules.OpenPanel(
                    ref slot,
                    delegate(FakePanel p) { return p.Disposed; },
                    delegate { FakePanel p = new FakePanel(); created.Add(p); return p; },
                    delegate(FakePanel p) { throw new InvalidOperationException("primary open error"); },
                    delegate(FakePanel p) { p.Activated++; },
                    delegate(FakePanel p) { p.Disposed = true; throw new ObjectDisposedException("secondary"); });
            }
            catch (InvalidOperationException error) { threw = error.Message == "primary open error"; }
            Assert(threw && slot == null && created.Count == 2 && created[1].Disposed,
                "W1: dispose error does not mask primary open failure");

            // Subsequent open succeeds and commits the slot; second call activates instead of creating a duplicate.
            OutputRules.OpenPanel(
                ref slot,
                delegate(FakePanel p) { return p.Disposed; },
                delegate { FakePanel p = new FakePanel(); created.Add(p); return p; },
                delegate(FakePanel p) { },
                delegate(FakePanel p) { p.Activated++; },
                delegate(FakePanel p) { p.Disposed = true; });
            Assert(slot != null && slot == created[2] && !slot.Disposed && slot.Activated == 0, "W1: successful open commits slot");
            OutputRules.OpenPanel(
                ref slot,
                delegate(FakePanel p) { return p.Disposed; },
                delegate { FakePanel p = new FakePanel(); created.Add(p); return p; },
                delegate(FakePanel p) { },
                delegate(FakePanel p) { p.Activated++; },
                delegate(FakePanel p) { p.Disposed = true; });
            Assert(created.Count == 3 && slot.Activated == 1, "W1: existing live panel is activated rather than duplicated");

            // A failing Activate on an already-live panel does not clear or dispose the live panel.
            threw = false;
            try
            {
                OutputRules.OpenPanel(
                    ref slot,
                    delegate(FakePanel p) { return p.Disposed; },
                    delegate { FakePanel p = new FakePanel(); created.Add(p); return p; },
                    delegate(FakePanel p) { },
                    delegate(FakePanel p) { throw new InvalidOperationException("activate failed"); },
                    delegate(FakePanel p) { p.Disposed = true; });
            }
            catch (InvalidOperationException error) { threw = error.Message == "activate failed"; }
            Assert(threw && slot == created[2] && !slot.Disposed, "W1: failed Activate preserves live panel slot");

            // Once the panel is disposed (user closed it), a later open creates a replacement.
            slot.Disposed = true;
            OutputRules.OpenPanel(
                ref slot,
                delegate(FakePanel p) { return p.Disposed; },
                delegate { FakePanel p = new FakePanel(); created.Add(p); return p; },
                delegate(FakePanel p) { },
                delegate(FakePanel p) { p.Activated++; },
                delegate(FakePanel p) { p.Disposed = true; });
            Assert(created.Count == 4 && slot == created[3] && !slot.Disposed, "W1: disposed panel is replaced on next open");
        }
    }
}
