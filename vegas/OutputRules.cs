using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;

namespace CutBridge.VegasConnector
{
    // Pure rules with no VEGAS types: compiled into the connector and tested offline by OutputRulesTests.
    internal static class OutputRules
    {
        // Numbers in messages: invariant (a French Windows must not print "0,71"), finer than 1 ms.
        internal static string N(double value) { return value.ToString("0.######", CultureInfo.InvariantCulture); }

        internal static double Linear(double db) { return Math.Pow(10, db / 20); }

        // ---- Render output files -------------------------------------------------------------------------

        // A render writes to a sibling temporary file; the visible output path is written only by a complete render.
        internal static string RenderPartialPath(string finalPath, string jobId)
        {
            string directory = Path.GetDirectoryName(finalPath);
            string name = Path.GetFileNameWithoutExtension(finalPath) + ".cutbridge-" + jobId + ".partial" + Path.GetExtension(finalPath);
            return String.IsNullOrEmpty(directory) ? name : Path.Combine(directory, name);
        }

        // True for a file name produced by RenderPartialPath (orphans left by a crash).
        private static readonly Regex PartialName = new Regex(@"\.cutbridge-[0-9a-f]{32}\.partial(\.[^.\\/]*)?$",
            RegexOptions.CultureInvariant | RegexOptions.IgnoreCase);
        internal static bool IsRenderPartial(string path) { return path != null && PartialName.IsMatch(path); }

        // Moves the finished temporary file onto the final path (File.Replace when the target exists), retrying briefly
        // while a scanner or shell holds either file. Returns null on success or the last error message.
        internal static string Promote(string temp, string finalPath, int attempts)
        {
            string last = "unknown error";
            for (int attempt = 0; attempt < attempts; attempt++)
            {
                try
                {
                    if (File.Exists(finalPath)) File.Replace(temp, finalPath, null); else File.Move(temp, finalPath);
                    return null;
                }
                catch (IOException error) { last = error.Message; }
                catch (UnauthorizedAccessException error) { last = error.Message; }
                if (attempt + 1 < attempts) System.Threading.Thread.Sleep(25);
            }
            return last;
        }

        // Message of a render that did not produce a complete file. tempExisted/tempRemoved describe the temporary file only;
        // an existing file at the final path is never touched by a failed render.
        internal static string RenderFailureMessage(string status, bool cancelled, bool tempExisted, bool tempRemoved,
            string finalPath, string tempPath, bool finalExisted)
        {
            string head = cancelled ? "The render was cancelled (in VEGAS or by vegas_cancel_render)."
                : status == "Complete" && !tempExisted
                    ? "VEGAS reported Complete but wrote no file at " + tempPath + " (the temporary name for " + finalPath
                        + "); the template may write a different file name or several files. Inspect the output folder."
                    : "VEGAS render finished with status " + status + ".";
            string tail = finalExisted ? " The existing file at " + finalPath + " was not touched." : "";
            if (tempExisted) tail += tempRemoved ? " The partial output was removed." : " A partial output remains: " + tempPath;
            return head + tail;
        }

        // ---- Paths ---------------------------------------------------------------------------------------

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern uint GetLongPathName(string shortPath, StringBuilder buffer, uint size);

        private static string LongName(string path)
        {
            try
            {
                StringBuilder buffer = new StringBuilder(1024);
                uint length = GetLongPathName(path, buffer, (uint)buffer.Capacity);
                return length > 0 && length < buffer.Capacity ? buffer.ToString() : null;
            }
            catch (Exception) { return null; }
        }

        // Full path, no trailing separator (except a root), 8.3 names expanded when the file or its folder exists.
        internal static string CanonicalPath(string path)
        {
            string full = Path.GetFullPath(path);
            string root = Path.GetPathRoot(full);
            if (full.Length > root.Length) full = full.TrimEnd('\\', '/');
            string expanded = LongName(full);
            if (expanded == null && full.Length > root.Length)
            {
                string parent = LongName(Path.GetDirectoryName(full) ?? "");
                if (parent != null) expanded = Path.Combine(parent, Path.GetFileName(full));
            }
            return expanded ?? full;
        }

        // Same file by name: case-insensitive on canonical full paths. Aliases only the file system knows (hard links,
        // junctions, a mapped drive for a UNC share) are not detected.
        internal static bool SamePath(string a, string b)
        {
            if (String.IsNullOrEmpty(a) || String.IsNullOrEmpty(b)) return false;
            try { return String.Equals(CanonicalPath(a), CanonicalPath(b), StringComparison.OrdinalIgnoreCase); }
            catch (ArgumentException) { return false; }
            catch (NotSupportedException) { return false; }
            catch (PathTooLongException) { return false; }
        }

        // Refusal text for an output path, or null. Existence and source checks are injected so the rules run without a project.
        internal static string OutputProblem(string path, bool projectFile, bool overwrite, Predicate<string> fileExists,
            Predicate<string> directoryExists, Predicate<string> isMediaSource, string projectFilePath)
        {
            string extension = Path.GetExtension(path);
            if (projectFile && !extension.Equals(".veg", StringComparison.OrdinalIgnoreCase)) return "Project output must use the .veg extension.";
            if (!projectFile && extension.Equals(".veg", StringComparison.OrdinalIgnoreCase)) return "Render output must not use a project extension.";
            string parent = Path.GetDirectoryName(path);
            if (parent == null || !directoryExists(parent)) return "Output parent directory must already exist.";
            if (directoryExists(path)) return "Output path is a directory.";
            if (fileExists(path) && !overwrite) return "Output exists; overwrite is false: " + path;
            if (isMediaSource(path)) return "Output would overwrite a project media source.";
            if (!projectFile && SamePath(path, projectFilePath)) return "Render output would overwrite the project.";
            return null;
        }

        // ---- Keyframes and envelopes ---------------------------------------------------------------------

        // Keyframe time rules (seconds from the event start). `count` is the number of keyframes already accepted.
        internal static string KeyframeTimeProblem(int count, double time, double previous, double duration)
        {
            if (count == 0 && time != 0) return "The first keyframe must be at time 0.";
            if (time <= previous) return "Keyframe times must be strictly increasing.";
            if (time > duration + 0.000001) return "Keyframe time " + N(time) + " s is beyond the event duration (" + N(duration) + " s).";
            return null;
        }

        internal static string EnvelopeTimeProblem(double time, double previous, double projectLength)
        {
            if (time <= previous) return "Envelope times must be strictly increasing.";
            if (time > projectLength + 0.000001) return "Envelope time " + N(time) + " s is beyond the project end (" + N(projectLength) + " s).";
            return null;
        }

        // points: {seconds, dB}. Levels are written as linear gain; null when the scale and every level are acceptable.
        internal static string EnvelopeProblem(double neutral, double min, double max, IList<double[]> points)
        {
            if (Math.Abs(neutral - 1.0) > 0.000001) return "unsupported scale (neutral " + N(neutral) + ")";
            foreach (double[] point in points)
                if (Linear(point[1]) > max + 0.000001 || Linear(point[1]) < min - 0.000001)
                    return N(point[1]) + " dB at " + N(point[0]) + " s is outside the envelope range "
                        + (min <= 0 ? "-inf" : N(20 * Math.Log10(min))) + ".." + N(20 * Math.Log10(max)) + " dB";
            return null;
        }

        // One keyframe as it enters the timeline fingerprint: invariant, so "1,5,2" cannot mean two different things.
        internal static string MotionKey(long positionNanos, float topLeftX, float topLeftY, float bottomRightX, float bottomRightY, double rotation)
        {
            return "M" + positionNanos.ToString(CultureInfo.InvariantCulture)
                + "," + topLeftX.ToString("R", CultureInfo.InvariantCulture) + "," + topLeftY.ToString("R", CultureInfo.InvariantCulture)
                + "," + bottomRightX.ToString("R", CultureInfo.InvariantCulture) + "," + bottomRightY.ToString("R", CultureInfo.InvariantCulture)
                + "," + rotation.ToString("R", CultureInfo.InvariantCulture);
        }

        // ---- Messages ------------------------------------------------------------------------------------

        internal static string SourceRangeMessage(string stream, double offset, double duration, double rate, double sourceLength, string path)
        {
            return "Clip extends beyond source duration: offset " + N(offset) + " s + " + N(duration) + " s x rate " + N(rate)
                + " needs " + N(offset + duration * rate) + " s, the " + stream + " stream has " + N(sourceLength) + " s: " + path;
        }

        // Advice appended to a failed job. It names only fields the same reply carries (UX-01).
        internal static string FailureAdvice(string message, bool timelineAction, bool? timelineChanged, bool hasRevisionAfter)
        {
            if (!timelineAction || timelineChanged == false) return message;
            return message + (hasRevisionAfter
                ? " Inspect the timeline before another edit; compare revision_before and revision_after."
                : " Inspect the timeline before another edit; revision_after could not be read, so compare revision_before with get_project.");
        }

        // ---- Undo ----------------------------------------------------------------------------------------

        // A failed UndoBlock is cancelled only when the timeline fingerprint is provably unchanged: an empty entry left on
        // the VEGAS undo stack would be consumed by the next Project.Undo() instead of the previous job (REL-11). An unknown
        // fingerprint (null) or a changed one keeps the entry, so partial effects stay undoable.
        internal static bool ShouldCancelUndoBlock(bool completed, string before, string after)
        {
            return !completed && before != null && after != null && before == after;
        }

        internal const string UndoNotVisibleMessage = "Undo was requested but is not yet visible. Call get_project and compare its revision with expected_revision. "
            + "If the effect is still there, a failed job may have left an empty undo entry that Undo consumed; the job stays undoable, call undo_last again.";

        // Seconds of an event [start, start+length) that fall inside the render region [regionStart, regionStart+regionLength).
        internal static double OverlapSeconds(double start, double length, double regionStart, double regionLength)
        {
            double a = Math.Max(start, regionStart), b = Math.Min(start + length, regionStart + regionLength);
            return b > a ? b - a : 0;
        }

        // Rendered seconds per wall-clock second (2 decimals); 0 when the elapsed time is not usable.
        internal static double RealtimeFactor(double renderedSeconds, double elapsedSeconds)
        {
            if (renderedSeconds <= 0 || elapsedSeconds <= 0.001) return 0;
            return Math.Round(renderedSeconds / elapsedSeconds, 2);
        }

        // A template name without a hardware-encoder marker probably encodes on the CPU. A hint only: names are not a guarantee.
        internal static string GpuNote(string rendererName, string templateName)
        {
            if (rendererName == null || templateName == null) return null;
            if (rendererName.IndexOf("AVC", StringComparison.OrdinalIgnoreCase) < 0 && rendererName.IndexOf("HEVC", StringComparison.OrdinalIgnoreCase) < 0) return null;
            string[] markers = { "NVENC", "QSV", "AMF", "VCE", "Quick Sync" };
            foreach (string marker in markers)
                if (templateName.IndexOf(marker, StringComparison.OrdinalIgnoreCase) >= 0) return null;
            return "Note: template '" + templateName + "' has no hardware-encoder marker (NVENC, QSV, AMF), so it probably encodes on the CPU. "
                + "Templates ending in (NVENC) use an NVIDIA GPU and are usually much faster.";
        }

        // 0 = nothing to say, 1 = informational note (sub-percent difference, e.g. 60 vs 59.94), 2 = warning
        // (the source runs faster than the render, so motion is dropped).
        internal static int FrameRateVerdict(double sourceFps, double renderFps)
        {
            if (sourceFps <= 0 || renderFps <= 0) return 0;
            if (sourceFps > renderFps + 0.5) return 2;
            double relative = Math.Abs(sourceFps - renderFps) / renderFps;
            return relative >= 0.0005 && relative <= 0.002 ? 1 : 0;
        }
    }
}
