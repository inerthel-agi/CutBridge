using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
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
                FailureMessages();
                Paths(directory);
                OutputProblems();
                Keyframes();
                FrenchCulture();
                Advice();
                FrameRates();
                RenderReceipt();
                UndoBlocks();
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

        private static void Promotion(string directory)
        {
            string target = Path.Combine(directory, "final.mp4"), temp = OutputRules.RenderPartialPath(target, "j1");
            File.WriteAllText(temp, "new");
            Assert(OutputRules.Promote(temp, target, 3) == null && File.ReadAllText(target) == "new" && !File.Exists(temp), "move onto an absent path");
            File.WriteAllText(temp, "newer");
            Assert(OutputRules.Promote(temp, target, 3) == null && File.ReadAllText(target) == "newer" && !File.Exists(temp), "replace an existing file");
            // A held target: the previous file stays and the finished temporary file is kept.
            File.WriteAllText(temp, "kept");
            using (new FileStream(target, FileMode.Open, FileAccess.Read, FileShare.None))
                Assert(OutputRules.Promote(temp, target, 2) != null, "a held target is reported");
            Assert(File.ReadAllText(target) == "newer" && File.ReadAllText(temp) == "kept", "failed promotion keeps both files");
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
            string french = OutputRules.MotionKey(1500000000L, 1.5f, 2f, 1921.5f, 1081f, 0.25);
            Equal("M1500000000,1.5,2,1921.5,1081,0.25", french, "keyframe text under fr-FR");
            Assert(OutputRules.MotionKey(0, 1.5f, 2f, 0, 0, 0) != OutputRules.MotionKey(0, 1f, 5.2f, 0, 0, 0), "(1.5; 2) and (1; 5.2) differ");
            Equal("M-5,0,0,0,0,0", OutputRules.MotionKey(-5L, 0, 0, 0, 0, 0), "negative nanos");
            Equal("0.71", OutputRules.N(0.71), "N under fr-FR");
            Equal("10.0049", OutputRules.N(10.0049), "N keeps sub-ms digits");
            Equal("0.000001", OutputRules.N(0.000001), "N microsecond");
            string range = OutputRules.SourceRangeMessage("video", 4.5, 5.5004, 1, 10.0004, "C:\\a.mp4");
            Equal("Clip extends beyond source duration: offset 4.5 s + 5.5004 s x rate 1 needs 10.0004 s, the video stream has 10.0004 s: C:\\a.mp4", range, "range message");
            Assert(!OutputRules.KeyframeTimeProblem(1, 7.25, 0, 5).Contains(","), "keyframe message under fr-FR");
            Assert(!OutputRules.EnvelopeProblem(1, 0, 2, new List<double[]> { new double[] { 1.5, 6.5 } }).Contains(","), "envelope message under fr-FR");
            Assert(OutputRules.FrameRateVerdict(59.94, 60) == 1, "frame rate verdict under fr-FR");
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
        }
    }
}
