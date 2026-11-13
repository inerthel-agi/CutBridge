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

        // Other files a template wrote next to the temporary render, named after it (measured: XAVC S wrote
        // "<name>.cutbridge-<job>.partialM01.xml"). The job id in the stem keeps this to CutBridge's own files.
        internal static List<string> RenderSidecars(string temp)
        {
            List<string> found = new List<string>();
            string directory = Path.GetDirectoryName(temp), stem = Path.GetFileNameWithoutExtension(temp);
            if (String.IsNullOrEmpty(directory) || !Directory.Exists(directory) || !IsRenderPartial(temp)) return found;
            foreach (string file in Directory.GetFiles(directory, stem + "*"))
                if (!String.Equals(file, temp, StringComparison.OrdinalIgnoreCase)) found.Add(file);
            return found;
        }

        // The sidecar's name for the final output: the temporary stem replaced by the final one.
        internal static string SidecarFinalPath(string sidecar, string temp, string finalPath)
        {
            string tail = Path.GetFileName(sidecar).Substring(Path.GetFileNameWithoutExtension(temp).Length);
            return Path.Combine(Path.GetDirectoryName(finalPath), Path.GetFileNameWithoutExtension(finalPath) + tail);
        }

        internal const string PromoteConflict = "a file now exists at the output path and overwrite is false";

        // Moves the finished temporary file onto the final path, retrying briefly while a scanner or shell holds either file.
        // Without overwrite, File.Move refuses an existing target on every attempt, so a file created during the render or
        // between retries is never replaced (CB-01). With overwrite, File.Replace replaces it. Returns null on success or the
        // last error message; `replaced` says whether an existing file was actually replaced. The temporary file is kept on failure.
        internal static string Promote(string temp, string finalPath, int attempts, bool overwrite, out bool replaced)
        {
            replaced = false;
            string last = "unknown error";
            for (int attempt = 0; attempt < attempts; attempt++)
            {
                bool exists = File.Exists(finalPath);
                if (exists && !overwrite) return PromoteConflict;
                try
                {
                    if (exists) File.Replace(temp, finalPath, null); else File.Move(temp, finalPath);
                    replaced = exists;
                    return null;
                }
                catch (IOException error) { last = error.Message; }
                catch (UnauthorizedAccessException error) { last = error.Message; }
                if (!overwrite && File.Exists(finalPath)) return PromoteConflict;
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

        // One effect parameter value as it enters the timeline fingerprint: invariant text, length-prefixed strings.
        internal static string FingerprintValue(object value)
        {
            if (value == null) return "~";
            double[] numbers = value as double[];
            if (numbers != null) return "[" + String.Join(",", Array.ConvertAll(numbers, n => n.ToString("R", CultureInfo.InvariantCulture))) + "]";
            string text = value as string;
            if (text != null) return "s" + text.Length + ":" + text;
            if (value is double) return ((double)value).ToString("R", CultureInfo.InvariantCulture);
            IFormattable formattable = value as IFormattable;
            return formattable != null ? formattable.ToString(null, CultureInfo.InvariantCulture) : value.ToString();
        }

        // ---- Messages ------------------------------------------------------------------------------------

        // Times arrive in whole milliseconds, so a clip cut to the very end of a source can overrun it by a fraction of one: 2.567 s asked
        // for a 2.566667 s stream, 18 s for a 17.999917 s wav (measured 2026-10-23). Half a millisecond is rounding, not a bad range.
        internal const double SourceRangeTolerance = 0.0005;

        internal static bool SourceRangeExceeded(double offset, double duration, double rate, double sourceLength)
        {
            return offset + duration * rate > sourceLength + SourceRangeTolerance;
        }

        internal static string AudioTrackMessage(List<int> audioTracks)
        {
            return "track_index must designate an audio track (absolute project index, video tracks count first); "
                + (audioTracks.Count == 0 ? "this project has no audio track." : "the audio tracks are " + String.Join(", ", audioTracks.ConvertAll(i => i.ToString(CultureInfo.InvariantCulture)).ToArray()) + ".");
        }

        // A render can report Complete and still leave an unreadable mp4/mov: measured 2026-10-23, the "Default Template" of AVC (H.264) wrote a file
        // without its moov atom (ffprobe: "moov atom not found") after 2 s. Returns what is wrong with the container, or null when it is
        // fine, is not an mp4/mov, or cannot be read (the other checks then decide).
        internal static string Mp4Problem(string file, string extension)
        {
            string ext = (extension ?? "").ToLowerInvariant();
            if (ext != ".mp4" && ext != ".m4v" && ext != ".mov") return null;
            try
            {
                using (FileStream stream = new FileStream(file, FileMode.Open, FileAccess.Read, FileShare.ReadWrite))
                {
                    long length = stream.Length, position = 0;
                    byte[] head = new byte[16];
                    while (position + 8 <= length)
                    {
                        stream.Position = position;
                        if (stream.Read(head, 0, 8) < 8) break;
                        long size = ((long)head[0] << 24) | ((long)head[1] << 16) | ((long)head[2] << 8) | head[3];
                        string type = Encoding.ASCII.GetString(head, 4, 4);
                        if (size == 1)
                        {
                            if (stream.Read(head, 8, 8) < 8) break;
                            size = 0;
                            for (int i = 8; i < 16; i++) size = (size << 8) | head[i];
                        }
                        else if (size == 0) size = length - position;
                        if (size < 8) return "an atom of " + size + " bytes at offset " + position;
                        if (type == "moov") return null;
                        position += size;
                    }
                    return "no 'moov' atom (the file cannot be opened)";
                }
            }
            catch (IOException) { return null; }
        }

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

        // undo_last calls the generic Project.Undo(): VEGAS 23 exposes no undo history, so the latest entry can be attributed
        // to the recorded job only indirectly. Refused unless it is the latest CutBridge mutation, the fingerprint is unchanged
        // since, and VEGAS reported no project change since (CB-03). A change VEGAS does not report and the fingerprint does not
        // cover (effect parameter values) remains undetectable. Null means allowed.
        internal static string UndoRefusal(string job, string lastJob, string current, string lastAfter, bool hostReportedChange)
        {
            if (lastJob == null || job != lastJob)
                return "Only the most recent completed CutBridge timeline mutation in this project can be undone. Nothing was changed.";
            if (current != lastAfter)
                return "The timeline changed after that job (by VEGAS, the user or another command). Undo refused; nothing was changed.";
            if (hostReportedChange)
                return "VEGAS reported a project change after that job (an edit in VEGAS, or a media or marker change), so the latest undo entry "
                    + "may not be CutBridge's. Undo refused; nothing was changed. Inspect get_project and revert with an explicit edit instead.";
            return null;
        }

        internal const string UndoNotVisibleMessage = "Undo was requested; VEGAS applies it after this reply. Call get_project and compare its revision with expected_revision. "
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
            if (UsesGpu(templateName)) return null;
            return "Note: template '" + templateName + "' has no hardware-encoder marker (NVENC, QSV, AMF), so it probably encodes on the CPU. "
                + "Templates ending in (NVENC) use an NVIDIA GPU and are usually much faster.";
        }

        private static readonly string[] GpuMarkers = { "NVENC", "QSV", "AMF", "VCE", "Quick Sync" };

        internal static bool UsesGpu(string templateName)
        {
            if (templateName == null) return false;
            foreach (string marker in GpuMarkers)
                if (templateName.IndexOf(marker, StringComparison.OrdinalIgnoreCase) >= 0) return true;
            return false;
        }

        // ---- Render approval card ----------------------------------------------------------------------------

        // The name people use for a frame size, from its short side so a vertical 1080x1920 reads "Full HD 1080p (vertical)".
        internal static string ResolutionLabel(int width, int height)
        {
            if (width <= 0 || height <= 0) return "Unknown size";
            int side = Math.Min(width, height);
            string name = side >= 4320 ? "8K" : side >= 2160 ? "4K UHD" : side >= 1440 ? "2K QHD 1440p" : side >= 1080 ? "Full HD 1080p" : side >= 720 ? "HD 720p" : "SD " + side + "p";
            return height > width ? name + " (vertical)" : name;
        }

        // Bits per pixel and frame (YouTube's own recommendations sit near 0.1 for SDR): under 0.06 low, under 0.12 medium,
        // otherwise high. Null when VEGAS does not state the bitrate. ponytail: one scale for every codec; HEVC needs less.
        internal static string BitrateLevel(long bitsPerSecond, int width, int height, double fps)
        {
            if (bitsPerSecond <= 0 || width <= 0 || height <= 0 || fps <= 0) return null;
            double perPixel = bitsPerSecond / (width * (double)height * fps);
            return perPixel < 0.06 ? "low" : perPixel < 0.12 ? "medium" : "high";
        }

        // Size of a render of `seconds` at the template's average bitrate; null when the bitrate is unknown.
        internal static long? EstimateBytes(long bitsPerSecond, double seconds)
        {
            if (bitsPerSecond <= 0 || seconds <= 0) return null;
            return (long)Math.Round(bitsPerSecond / 8.0 * seconds);
        }

        // Calibration knob: a 2 s "Internet UHD 2160p 59.94 fps (NVENC)" render of game footage was 24,145,793 bytes for an
        // average-bitrate estimate of 20,068,048 (x1.20, 2026-10-21). GPU encoders ran above their template average; CPU
        // templates are not measured yet, so they keep the plain estimate. Re-measure and adjust when more renders are known.
        internal const double GpuSizeFactor = 1.2;

        internal static long? EstimateRenderBytes(long bitsPerSecond, double seconds, bool gpu)
        {
            long? plain = EstimateBytes(bitsPerSecond, seconds);
            return plain == null || !gpu ? plain : (long)Math.Round(plain.Value * GpuSizeFactor);
        }

        // ---- Generated titles -------------------------------------------------------------------------------------

        // Why a subtitle batch is refused, or null: cues {start, end} in timeline seconds must be in order and must not overlap
        // each other or an event already on the target track (two titles overlapping on one track crossfade). Touching is fine.
        internal static string SubtitleConflict(List<double[]> cues, List<double[]> occupied)
        {
            const double slack = 1e-6;
            for (int i = 1; i < cues.Count; i++)
                if (cues[i][0] < cues[i - 1][1] - slack)
                    return "Cue " + i + " starts at " + N(cues[i][0]) + " s, before cue " + (i - 1) + " ends at " + N(cues[i - 1][1]) + " s.";
            foreach (double[] cue in cues)
                foreach (double[] ev in occupied)
                    if (cue[0] < ev[1] - slack && ev[0] < cue[1] - slack)
                        return "The cue at " + N(cue[0]) + " s overlaps an event already on that track (" + N(ev[0]) + " s to " + N(ev[1]) + " s); omit video_track for a new track.";
            return null;
        }

        // The Text parameter of VEGAS's Titles & Text generator is RTF: plain text was stored but rendered nothing (probe
        // 2026-10-21; the RTF title rendered). Backslash and braces are escaped, characters beyond ASCII become \uN? (RTF's
        // signed 16-bit form, with ? as the fallback), line breaks become \par. Size is in points (RTF \fs counts half-points).
        // Breaks each line further, at spaces, until none measures more than maxWidth: a portrait frame holds fewer characters
        // than the server's max_line_chars at the same size (measured in VEGAS 23: a 39-character line ran past both edges of a
        // 1080x1920 frame). Lines that fit and the breaks already there are kept; a single word wider than maxWidth stays whole.
        internal static string FitLines(string text, Func<string, double> width, double maxWidth)
        {
            List<string> lines = new List<string>();
            foreach (string line in (text ?? "").Replace("\r\n", "\n").Replace('\r', '\n').Split('\n'))
            {
                if (width(line) <= maxWidth) { lines.Add(line); continue; }
                string current = "";
                foreach (string word in line.Split(new[] { ' ' }, StringSplitOptions.RemoveEmptyEntries))
                {
                    string longer = current.Length == 0 ? word : current + " " + word;
                    if (current.Length > 0 && width(longer) > maxWidth) { lines.Add(current); current = word; }
                    else current = longer;
                }
                lines.Add(current);
            }
            return String.Join("\n", lines.ToArray());
        }

        // A block centred at y (a frame fraction, counted from the bottom like Location) whose half height is `half`, moved just
        // enough to stay `margin` inside the frame; centred when it is taller than the frame (measured in VEGAS 23: a 7-line
        // portrait subtitle centred at 0.15 ran past the bottom edge).
        internal static double KeepInside(double y, double half, double margin)
        {
            if (2 * (half + margin) >= 1) return 0.5;
            return Math.Max(half + margin, Math.Min(1 - half - margin, y));
        }

        internal static string TitleRtf(string text, string font, double sizePoints)
        {
            StringBuilder body = new StringBuilder();
            foreach (char c in (text ?? "").Replace("\r\n", "\n").Replace('\r', '\n'))
            {
                if (c == '\\' || c == '{' || c == '}') body.Append('\\').Append(c);
                else if (c == '\n') body.Append("\\par ");
                else if (c == '\t') body.Append("\\tab "); // RTF readers drop a raw tab
                else if (c < 128) body.Append(c);
                else body.Append("\\u").Append(((int)(short)c).ToString(CultureInfo.InvariantCulture)).Append('?');
            }
            string face = String.IsNullOrEmpty(font) ? "Verdana" : font.Replace("\\", "").Replace("{", "").Replace("}", "").Replace(";", "");
            int half = (int)Math.Round(Math.Max(1, Math.Min(1000, sizePoints)) * 2);
            return "{\\rtf1\\ansi\\ansicpg1252\\deff0{\\fonttbl{\\f0\\fnil\\fcharset0 " + face + ";}}\\viewkind4\\uc1\\pard\\qc\\lang1033\\f0\\fs"
                + half.ToString(CultureInfo.InvariantCulture) + " " + body + "\\par}";
        }

        private static readonly Regex TitleHead = new Regex(@"^\{\\rtf1\\ansi\\ansicpg1252\\deff0\{\\fonttbl\{\\f0\\fnil\\fcharset0 ([^;{}\\]+);\}\}"
            + @"\\viewkind4\\uc1\\pard\\qc\\lang1033\\f0\\fs([0-9]{1,4}) [\s\S]*\\par\}$");

        // The font and size of a title text TitleRtf wrote; false (font null) for any other RTF, which may hold several fonts or sizes.
        internal static bool TitleStyle(string rtf, out string font, out double sizePoints)
        {
            Match match = rtf == null ? Match.Empty : TitleHead.Match(rtf);
            font = match.Success ? match.Groups[1].Value : null;
            sizePoints = match.Success ? Int32.Parse(match.Groups[2].Value, CultureInfo.InvariantCulture) / 2.0 : 0;
            return match.Success;
        }

        // ---- Media and effects ---------------------------------------------------------------------------------

        // Why OpenMedia refuses what VEGAS returned for a path, or null when it is usable. From the IL of ScriptPortal.Vegas 23:
        // Measured 2026-10-22 with "Close media files when not the active application" on and VEGAS in the background: every
        // snapshot blocked the UI about 20 s and wrote nothing, and add_generated in an empty project left VEGAS spinning one
        // core, unresponsive, until it was killed. The actions that draw frames or create generated media are refused while
        // the preference is on (null: unreadable, allowed). Media already pooled is covered by MediaRefusal.
        internal static string CloseMediaRefusal(string action, bool? closesMediaOnFocusLoss)
        {
            if (closesMediaOnFocusLoss != true) return null;
            return action + " is refused while VEGAS's preference 'Close media files when not the active application' is on: with it, "
                + "snapshots failed after about 20 s each and add_generated froze VEGAS (measured with VEGAS in the background). Ask the "
                + "user to turn on Keep media open in the CutBridge panel, then retry. Nothing was changed.";
        }

        // IsValid() is NodeID != 0, so an entry MediaPool.Find returns is valid and only IsOffline() can refuse it. The usual
        // cause of an intact file reported offline is the preference "Close media files when not the active application"
        // (measured 2026-10-18: pooled media went offline as soon as another window was active), so it is named when it is on.
        internal static string MediaRefusal(string path, bool pooled, bool valid, bool offline, bool? closesMediaOnFocusLoss)
        {
            if (valid && !offline) return null;
            string message = "VEGAS cannot read media: " + path;
            if (!valid) return message + " (VEGAS returned no media object for it)";
            message += pooled ? " (VEGAS reports this project's media pool entry for the file offline, although the file exists on disk)"
                : " (VEGAS reports it offline)";
            if (closesMediaOnFocusLoss == true)
                message += ". The VEGAS preference \"Close media files when not the active application\" is on: VEGAS releases media while "
                    + "another window is active. Ask the user to turn on \"Keep media open\" in the CutBridge panel (or untick it in Options > "
                    + "Preferences > General) and to click into VEGAS once, then try again.";
            return message;
        }

        // Plug-ins measured unusable in UHD (2026-10-18, VEGAS 23 build 302, RTX 5070 Ti): Denoise rendered 1 % of 4 s in
        // 5 min 40 s; AI Dehaze was at 57 % of 2 s after 90 s; Motion Blur produced no frame for 6 minutes and reported no
        // progress, so cancel_render could not stop it and VEGAS had to be restarted. Prevention is the only reliable guard.
        private static readonly string[] HeavyPlugIns = { "Denoise", "AI Dehaze", "Motion Blur" };

        internal static string HeavyEffect(string plugIn, int projectHeight)
        {
            if (plugIn == null || projectHeight <= 1080) return null;
            foreach (string heavy in HeavyPlugIns)
                if (String.Equals(plugIn, heavy, StringComparison.OrdinalIgnoreCase))
                    return "'" + plugIn + "' was measured far too slow above 1080p (Denoise: 1 % of 4 s in 5 min 40 s; AI Dehaze: 57 % of 2 s "
                        + "after 90 s; Motion Blur: no frame and no progress for 6 min, so the render could not be cancelled). Nothing was "
                        + "added. Pass allow_heavy=true only if the user accepts a very long or blocked render.";
            return null;
        }

        // A transition blends with the neighbour that overlaps the fade; without one it blends with the tracks below (often black).
        // neighbours are [start, end] of the other events on the same track. Null when a neighbour overlaps the whole fade.
        internal static string TransitionOverlapWarning(string side, double start, double end, double fade, IList<double[]> neighbours)
        {
            double from = side == "in" ? start : end - fade, to = side == "in" ? start + fade : end;
            foreach (double[] other in neighbours)
                if (other[0] <= from + 0.0005 && other[1] >= to - 0.0005) return null;
            return "No other event on this track overlaps the whole " + (side == "in" ? "fade-in" : "fade-out") + " (" + N(from) + " s to " + N(to)
                + " s), so the transition blends with the tracks below, usually black. To blend two clips, lengthen or move one with "
                + "edit_event so they overlap by " + N(fade) + " s.";
        }

        // ---- Preflight ------------------------------------------------------------------------------------------------

        // Stretches of [0, end) that no visible video event covers and that last longer than minimum (half a frame: cuts are
        // snapped to frames, so a real hole lasts at least one). covered holds [start, end] pairs in any order.
        internal static List<double[]> Gaps(IList<double[]> covered, double end, double minimum)
        {
            List<double[]> sorted = new List<double[]>(covered);
            sorted.Sort(delegate (double[] a, double[] b) { return a[0].CompareTo(b[0]); });
            List<double[]> gaps = new List<double[]>();
            double reached = 0;
            foreach (double[] span in sorted)
            {
                if (span[0] - reached > minimum) gaps.Add(new double[] { reached, span[0] });
                reached = Math.Max(reached, span[1]);
            }
            if (end - reached > minimum) gaps.Add(new double[] { reached, end });
            return gaps;
        }

        // The event needs more source than the file holds. offset and sourceLength are source seconds; length is timeline seconds.
        internal static string SourceOverrun(double offset, double length, double rate, double sourceLength, double frame)
        {
            double need = offset + length * rate;
            if (sourceLength <= 0 || rate <= 0 || need <= sourceLength + frame) return null;
            return "The event needs its source up to " + N(need) + " s but the file ends at " + N(sourceLength) + " s: its last "
                + N((need - sourceLength) / rate) + " s repeat the start of the file (VEGAS loops events) or show nothing. Shorten it with edit_event.";
        }

        // VEGAS blends neighbouring source frames (ghosting) when an event's frames do not line up with the project's: a rate other
        // than 1 or another source frame rate, under smart, force, or project (the project setting, Smart unless the user changed it).
        internal static string BlendedFramesWarning(string mode, double sourceFps, double projectFps, double rate)
        {
            if (mode != "project" && mode != "smart" && mode != "force") return null;
            bool rateDiffers = Math.Abs(rate - 1) > 0.0005;
            // 0.2 %: 60 fps footage in a 59.94 project (0.1 % apart, the usual OBS-to-NTSC case) blends about one frame in a
            // thousand; warning on every such clip would bury the cases that ghost on every frame.
            bool fpsDiffers = sourceFps > 0 && projectFps > 0 && Math.Abs(sourceFps / projectFps - 1) > 0.002;
            if (!rateDiffers && !fpsDiffers) return null;
            return "Resample mode " + mode + " with " + (rateDiffers ? "speed " + N(rate) + "x" : "a " + N(sourceFps) + " fps source in a " + N(projectFps) + " fps project")
                + ": VEGAS blends neighbouring frames (ghosting). edit_event resample_mode disable shows each source frame as is (repeated frames "
                + "on slow motion); optical_flow interpolates new ones.";
        }

        private static readonly int[][] StandardSizes = { new[] { 1280, 720 }, new[] { 1920, 1080 }, new[] { 2560, 1440 }, new[] { 3840, 2160 }, new[] { 7680, 4320 } };

        // A full-frame pan/crop box of another source: anchored at 0,0 with exactly a standard frame size that is not this
        // source's. That is the signature of keyframes written in the pixels of another file (2026-10: full-frame boxes made for
        // 2560x1440 footage zoomed 3840x2160 files by 1.5x). A centred box of a standard size is usually a chosen zoom (a 2x zoom
        // on 4K is 1920x1080 at 960,540, flagged by the first version in the live check of 2026-10-22), so it is not reported.
        internal static string ForeignSizeBox(double x, double y, double boxWidth, double boxHeight, int sourceWidth, int sourceHeight)
        {
            if (sourceWidth <= 0 || sourceHeight <= 0 || boxWidth <= 0 || Math.Abs(x) > 0.5 || Math.Abs(y) > 0.5) return null;
            if (Math.Abs(boxWidth - sourceWidth) <= 0.5 && Math.Abs(boxHeight - sourceHeight) <= 0.5) return null;
            foreach (int[] size in StandardSizes)
                if (Math.Abs(boxWidth - size[0]) <= 0.5 && Math.Abs(boxHeight - size[1]) <= 0.5)
                    return "Pan/crop box of exactly " + size[0] + "x" + size[1] + " on a " + sourceWidth + "x" + sourceHeight + " source ("
                        + N(sourceWidth / boxWidth) + "x zoom): keyframes may have been written for a source of another size. Boxes are in source pixels.";
            return null;
        }

        // Source seconds a speed ramp consumes: the integral of the velocity (1 = normal speed, negative = reverse) over the event,
        // by the trapezoid rule on samples taken every `step` seconds (probe 2026-10-22: frames matched this integral within one
        // source frame at 0.5, 1.5, 2.5 and 3.5 s of a 1 / linear 0.25 / smooth 2 ramp). Returns {lowest, highest, end} as
        // offsets from the event's source offset.
        internal static double[] VelocityReach(IList<double> samples, double step)
        {
            double position = 0, lowest = 0, highest = 0;
            for (int i = 1; i < samples.Count; i++)
            {
                position += (samples[i - 1] + samples[i]) / 2 * step;
                lowest = Math.Min(lowest, position); highest = Math.Max(highest, position);
            }
            return new double[] { lowest, highest, position };
        }

        // Null when a ramp stays inside its source: never before the file's start, never past its end (half a frame of slack).
        internal static string VelocityProblem(double offset, double lowest, double highest, double sourceLength, double frame)
        {
            if (offset + lowest < -frame)
                return "The ramp runs backwards past the start of the source (it would need " + N(offset + lowest) + " s). Raise the reverse speeds or the offset.";
            if (offset + highest > sourceLength + frame)
                return "The ramp needs the source up to " + N(offset + highest) + " s but the file ends at " + N(sourceLength) + " s. Lower the speeds or shorten the event.";
            return null;
        }

        // Decimal units, as Windows Explorer's "size on disk" reads to most people: 1.2 GB, 640 MB.
        internal static string Bytes(long? bytes)
        {
            if (bytes == null || bytes < 0) return "unknown";
            double value = bytes.Value;
            if (value >= 1e12) return (value / 1e12).ToString("0.0", CultureInfo.InvariantCulture) + " TB";
            if (value >= 1e9) return (value / 1e9).ToString("0.0", CultureInfo.InvariantCulture) + " GB";
            if (value >= 1e6) return (value / 1e6).ToString("0", CultureInfo.InvariantCulture) + " MB";
            return Math.Max(1, (long)Math.Round(value / 1e3)).ToString(CultureInfo.InvariantCulture) + " KB";
        }

        // The panel's GPU/CPU choice is a preference for the agent, never a reason to refuse: this states a mismatch.
        internal static string PreferenceNote(string preference, string templateName)
        {
            bool gpu = UsesGpu(templateName);
            if (preference == "gpu" && !gpu) return "The CutBridge panel prefers GPU encoding, but template '" + templateName + "' probably encodes on the CPU. Pick a template marked (NVENC), QSV or AMF.";
            if (preference == "cpu" && gpu) return "The CutBridge panel prefers CPU encoding, but template '" + templateName + "' uses a hardware (GPU) encoder. Pick a template without NVENC, QSV or AMF.";
            return null;
        }

        // ---- Project merge ---------------------------------------------------------------------------------

        // One merge job runs on the VEGAS UI thread; beyond these sizes it would freeze VEGAS for too long.
        internal const int MergeTrackLimit = 32, MergeEventLimit = 2000;

        internal static string MergeLimitProblem(int videoTracks, int audioTracks, int events)
        {
            if (videoTracks > MergeTrackLimit || audioTracks > MergeTrackLimit)
                return "The source has more than " + MergeTrackLimit + " video or audio tracks. Nothing was changed; merge it in VEGAS instead.";
            if (events > MergeEventLimit)
                return "The source has " + events + " events; one merge copies at most " + MergeEventLimit + " so VEGAS stays responsive. Nothing was changed; merge it in VEGAS instead.";
            return null;
        }

        // What a merge does not carry over, in plain words. notCopied maps a description to a count in the source.
        internal static List<string> MergeWarnings(int width, int height, double fps, int sourceWidth, int sourceHeight, double sourceFps,
            IDictionary<string, int> notCopied)
        {
            List<string> warnings = new List<string>();
            if (width != sourceWidth || height != sourceHeight)
                warnings.Add("The source is " + sourceWidth + "x" + sourceHeight + " and the open project " + width + "x" + height + ": check the framing of the merged clips.");
            if (Math.Abs(fps - sourceFps) > 0.0005)
                warnings.Add("The source runs at " + N(sourceFps) + " fps and the open project at " + N(fps) + " fps: merged clips keep their times, so cuts may fall between frames.");
            foreach (KeyValuePair<string, int> item in notCopied)
                if (item.Value > 0) warnings.Add(item.Value + " " + item.Key + " of the source not carried over: a merge rebuilds clips only.");
            return warnings;
        }

        // A render region on the project frame grid. VEGAS renders every frame the region touches, so an off-grid start
        // added a leading frame, black when an event starts there (measured 2026-10-18: 61 frames for 2 s from 510.6 s,
        // 60 from the next frame). Start: the first frame at or after start (1/100 frame tolerance for rounded inputs);
        // length: round(duration x fps) frames, at least one, none starting after the project end.
        internal static double[] FrameRegion(double start, double duration, double fps, double projectEnd)
        {
            if (fps <= 0) return new[] { start, duration };
            long first = (long)Math.Ceiling(start * fps - 0.01);
            long frames = Math.Max(1, (long)Math.Round(duration * fps, MidpointRounding.AwayFromZero));
            while (frames > 1 && (first + frames - 1) / fps > projectEnd + 0.000001) frames--;
            return new[] { first / fps, frames / fps };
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

    // The window palette (0xRRGGBB): Apple's dark system colours over graphite. It lives here, without drawing types,
    // so a test can prove that every text colour reaches 4.5:1 and every state mark 3:1 on each surface.
    internal static class Theme
    {
        internal const int Base = 0x1C1C1E, Chrome = 0x2A2A2D, ChromeLow = 0x222225, CardTop = 0x2C2C2E, Card = 0x242426,
            Hover = 0x313133, Well = 0x161618, Hair = 0x3A3A3C, Ink = 0xFFFFFF, Muted = 0xAEAEB2, Faint = 0x7C7C80,
            Blue = 0x0A84FF, BlueText = 0x409CFF, Green = 0x30D158, Orange = 0xFF9F0A, Red = 0xFF453A, RedText = 0xFF6961;

        internal static readonly int[] Surfaces = { Base, Chrome, ChromeLow, CardTop, Card, Hover, Well };
        internal static readonly int[] Texts = { Ink, Muted, BlueText, Green, Orange, RedText };
        internal static readonly int[] Marks = { Blue, Green, Orange, Red, Faint };
        // Text drawn on a filled background, {text, fill}: the primary button at rest and hovered, a checked chip.
        internal static readonly int[][] FilledPairs = { new[] { Base, Blue }, new[] { Base, BlueText }, new[] { Base, Ink } };

        // WCAG 2 contrast ratio of two sRGB colours.
        internal static double Contrast(int a, int b)
        {
            double la = Luminance(a), lb = Luminance(b);
            return (Math.Max(la, lb) + 0.05) / (Math.Min(la, lb) + 0.05);
        }

        private static double Luminance(int rgb) { return 0.2126 * Channel(rgb >> 16) + 0.7152 * Channel(rgb >> 8) + 0.0722 * Channel(rgb); }

        private static double Channel(int value)
        {
            double c = (value & 0xFF) / 255.0;
            return c <= 0.03928 ? c / 12.92 : Math.Pow((c + 0.055) / 1.055, 2.4);
        }
    }
}
