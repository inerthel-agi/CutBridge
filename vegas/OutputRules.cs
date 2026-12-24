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

        // A read-only target fails only when the finished file is moved onto it, after the whole render (live check 4,
        // 2026-12-06), so it is refused first. Reads the disk; an unreadable attribute is left to the write itself.
        internal static string ReadOnlyProblem(string path)
        {
            try
            {
                return File.Exists(path) && (File.GetAttributes(path) & FileAttributes.ReadOnly) != 0
                    ? "Output file is read-only: " + path + ". Nothing was written; clear its read-only attribute or choose a new name." : null;
            }
            catch (IOException) { return null; }
            catch (UnauthorizedAccessException) { return null; }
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

        // ducking.py reaches depth at the start of each merged passage, after a neutral attack point (except at zero).
        internal static List<double[]> TrimDuck(List<double[]> points, double projectLength, out int intervals)
        {
            intervals = 0;
            for (int i = 0; i < points.Count; i++)
            {
                if (points[i][1] >= 0 || (i > 0 && points[i - 1][1] < 0)) continue;
                if (points[i][0] >= projectLength)
                {
                    // Even the attack of a future passage must not lower the music before the last frame.
                    if (intervals > 0) points = points.GetRange(0, i);
                    break;
                }
                intervals++;
            }
            if (intervals == 0) throw new ArgumentException("No speech falls inside the project. Check shift and within. Nothing was written.");
            return TrimEnvelope(points, projectLength);
        }

        // Points {seconds, dB} up to the end of the project: those after it are dropped and the level reached there is kept.
        internal static List<double[]> TrimEnvelope(List<double[]> points, double projectLength)
        {
            List<double[]> kept = new List<double[]>();
            foreach (double[] point in points)
            {
                if (point[0] <= projectLength) { kept.Add(point); continue; }
                if (kept.Count == 0) throw new ArgumentException("Every envelope point is beyond the project end (" + N(projectLength) + " s).");
                double[] last = kept[kept.Count - 1];
                if (last[0] < projectLength) kept.Add(new double[] { projectLength, last[1] + (point[1] - last[1]) * (projectLength - last[0]) / (point[0] - last[0]) });
                break;
            }
            return kept;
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
        internal static string MotionKey(long positionNanos, float topLeftX, float topLeftY, float bottomRightX, float bottomRightY, double rotation,
            string type, double smoothness)
        {
            return "M" + positionNanos.ToString(CultureInfo.InvariantCulture)
                + "," + topLeftX.ToString("R", CultureInfo.InvariantCulture) + "," + topLeftY.ToString("R", CultureInfo.InvariantCulture)
                + "," + bottomRightX.ToString("R", CultureInfo.InvariantCulture) + "," + bottomRightY.ToString("R", CultureInfo.InvariantCulture)
                + "," + rotation.ToString("R", CultureInfo.InvariantCulture) + "," + type + "," + smoothness.ToString("R", CultureInfo.InvariantCulture);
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

        // A render can report Complete and still leave an unreadable file: measured 2026-10-23, the "Default Template" of AVC (H.264) wrote an mp4
        // without its moov atom (ffprobe: "moov atom not found") after 2 s. Checks ISO BMFF (.mp4/.m4v/.mov), RIFF AVI (.avi), Matroska/WebM
        // (.mkv/.webm) and MXF (.mxf). Retries briefly when a scanner holds the file; returns what is wrong, or null when valid, unchecked
        // or still held: a lock is not a broken file, and the caller deletes what this refuses.
        internal static string Mp4Problem(string file, string extension) { return ContainerProblem(file, extension); }

        internal static string ContainerProblem(string file, string extension, int attempts = 40)
        {
            string ext = (extension ?? "").ToLowerInvariant();
            bool mp4 = ext == ".mp4" || ext == ".m4v" || ext == ".mov";
            bool avi = ext == ".avi";
            bool mkv = ext == ".mkv" || ext == ".webm";
            bool mxf = ext == ".mxf";
            if (!mp4 && !avi && !mkv && !mxf) return null;
            int tries = Math.Max(1, attempts);
            for (int attempt = 0; attempt < tries; attempt++)
            {
                try
                {
                    using (FileStream stream = new FileStream(file, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
                    {
                        if (mp4) return CheckMp4(stream);
                        if (avi) return CheckAvi(stream);
                        if (mkv) return CheckMatroska(stream);
                        return CheckMxf(stream);
                    }
                }
                catch (FileNotFoundException error) { return "file could not be read (" + error.Message + ")"; }
                catch (DirectoryNotFoundException error) { return "file could not be read (" + error.Message + ")"; }
                catch (IOException) { }
                catch (UnauthorizedAccessException) { }
                if (attempt + 1 < tries) System.Threading.Thread.Sleep(25);
            }
            return null;
        }

        private static bool ReadExact(Stream stream, byte[] buffer, int offset, int count)
        {
            int total = 0;
            while (total < count)
            {
                int read = stream.Read(buffer, offset + total, count - total);
                if (read <= 0) return false;
                total += read;
            }
            return true;
        }

        private static long ReadLe32(byte[] buffer, int offset)
        {
            return (long)buffer[offset] | ((long)buffer[offset + 1] << 8) | ((long)buffer[offset + 2] << 16) | ((long)buffer[offset + 3] << 24);
        }

        private static string CheckMp4(FileStream stream)
        {
            long length = stream.Length, position = 0;
            byte[] head = new byte[16];
            bool hasMoov = false;
            while (position + 8 <= length)
            {
                stream.Position = position;
                if (!ReadExact(stream, head, 0, 8)) break;
                long size = ((long)head[0] << 24) | ((long)head[1] << 16) | ((long)head[2] << 8) | head[3];
                string type = Encoding.ASCII.GetString(head, 4, 4);
                long minSize = 8;
                if (size == 1)
                {
                    if (!ReadExact(stream, head, 8, 8)) return "a truncated 64-bit '" + type + "' atom at offset " + position;
                    ulong wide = 0;
                    for (int i = 8; i < 16; i++) wide = (wide << 8) | head[i];
                    if (wide < 16 || wide > (ulong)(length - position)) return "an atom of " + wide + " bytes at offset " + position;
                    size = (long)wide;
                    minSize = 16;
                }
                else if (size == 0) size = length - position;
                if (size < minSize) return "an atom of " + size + " bytes at offset " + position;
                if (size > length - position) return "a truncated '" + type + "' atom at offset " + position;
                if (type == "moov") hasMoov = true;
                position += size;
            }
            return hasMoov ? null : "no 'moov' atom (the file cannot be opened)";
        }

        private static string CheckAvi(FileStream stream)
        {
            long length = stream.Length;
            if (length < 12) return "too short for an AVI header";
            byte[] head = new byte[12];
            if (!ReadExact(stream, head, 0, 12)) return "too short for an AVI header";
            if (Encoding.ASCII.GetString(head, 0, 4) != "RIFF" || Encoding.ASCII.GetString(head, 8, 4) != "AVI ")
                return "missing RIFF/AVI header (the file cannot be opened)";
            long riffSize = ReadLe32(head, 4);
            if (riffSize < 4) return "invalid AVI RIFF size (" + riffSize + " bytes)";
            long riffEnd = 8L + riffSize;
            if (riffEnd > length) return "truncated AVI RIFF container (declared " + riffEnd + " bytes, file has " + length + ")";
            long position = 12;
            bool hasHdrl = false, hasMovi = false;
            byte[] chunk = new byte[8], listType = new byte[4];
            while (position + 8 <= riffEnd)
            {
                stream.Position = position;
                if (!ReadExact(stream, chunk, 0, 8)) return "truncated AVI chunk header at offset " + position;
                string fourCC = Encoding.ASCII.GetString(chunk, 0, 4);
                long chunkSize = ReadLe32(chunk, 4);
                if (chunkSize > riffEnd - (position + 8)) return "truncated '" + fourCC + "' chunk in AVI at offset " + position;
                if (fourCC == "LIST")
                {
                    if (chunkSize < 4 || !ReadExact(stream, listType, 0, 4)) return "malformed LIST chunk in AVI at offset " + position;
                    string kind = Encoding.ASCII.GetString(listType, 0, 4);
                    if (kind == "hdrl") hasHdrl = true;
                    else if (kind == "movi") hasMovi = true;
                }
                position += 8L + chunkSize + (chunkSize & 1L);
            }
            if (!hasHdrl) return "no 'hdrl' header list in AVI (the file cannot be opened)";
            if (!hasMovi) return "no 'movi' data list in AVI (the file cannot be opened)";
            return null;
        }

        private static bool ReadEbmlVint(Stream stream, bool maskMarker, out ulong value, out bool unknown)
        {
            value = 0; unknown = false;
            int first = stream.ReadByte();
            if (first <= 0) return false;
            int zeros = 0;
            while (zeros < 8 && (first & (0x80 >> zeros)) == 0) zeros++;
            if (zeros >= 8) return false;
            int count = zeros + 1;
            value = maskMarker ? (ulong)(first & ((1 << (7 - zeros)) - 1)) : (ulong)first;
            for (int i = 0; i < zeros; i++)
            {
                int next = stream.ReadByte();
                if (next < 0) return false;
                value = (value << 8) | (uint)next;
            }
            if (maskMarker)
            {
                ulong allOnes = count == 8 ? 0x00FFFFFFFFFFFFFFUL : ((1UL << (7 * count)) - 1UL);
                unknown = value == allOnes;
            }
            return true;
        }

        private static string CheckMatroska(FileStream stream)
        {
            long length = stream.Length;
            if (length < 12) return "too short for a Matroska/WebM header";
            byte[] magic = new byte[4];
            if (!ReadExact(stream, magic, 0, 4) || magic[0] != 0x1A || magic[1] != 0x45 || magic[2] != 0xDF || magic[3] != 0xA3)
                return "missing EBML header (not a valid Matroska/WebM file)";
            ulong headerSize; bool headerUnknown;
            if (!ReadEbmlVint(stream, true, out headerSize, out headerUnknown) || headerUnknown || headerSize > (ulong)(length - stream.Position))
                return "malformed or truncated EBML header";
            stream.Position += (long)headerSize;
            for (int i = 0; i < 16 && stream.Position < length; i++)
            {
                ulong id, size; bool idUnknown, sizeUnknown;
                if (!ReadEbmlVint(stream, false, out id, out idUnknown)) return "malformed Matroska element at offset " + stream.Position;
                if (!ReadEbmlVint(stream, true, out size, out sizeUnknown)) return "malformed Matroska element size at offset " + stream.Position;
                if (id == 0x18538067UL)
                {
                    long remaining = length - stream.Position;
                    if (remaining <= 0) return "empty Matroska Segment";
                    if (!sizeUnknown && (size == 0 || size > (ulong)remaining))
                        return "truncated Matroska Segment (declared " + size + " bytes, " + remaining + " available)";
                    ulong childId, childSize; bool childIdUnknown, childSizeUnknown;
                    if (!ReadEbmlVint(stream, false, out childId, out childIdUnknown) || !ReadEbmlVint(stream, true, out childSize, out childSizeUnknown))
                        return "malformed element inside Matroska Segment";
                    if (!childSizeUnknown && childSize > (ulong)(length - stream.Position))
                        return "truncated element inside Matroska Segment";
                    return null;
                }
                if (id == 0xECUL)
                {
                    if (sizeUnknown || size > (ulong)(length - stream.Position)) return "malformed Void element before Matroska Segment";
                    stream.Position += (long)size;
                    continue;
                }
                return "unexpected top-level element before Matroska Segment";
            }
            return "no Matroska Segment element (the file cannot be opened)";
        }

        private static readonly byte[] MxfHeaderPartitionPrefix =
            { 0x06, 0x0E, 0x2B, 0x34, 0x02, 0x05, 0x01, 0x01, 0x0D, 0x01, 0x02, 0x01, 0x01, 0x02 };
        private static readonly byte[] MxfFooterPartitionPrefix =
            { 0x06, 0x0E, 0x2B, 0x34, 0x02, 0x05, 0x01, 0x01, 0x0D, 0x01, 0x02, 0x01, 0x01, 0x04 };

        private static ulong ReadBe64(byte[] buffer, int offset)
        {
            ulong value = 0;
            for (int i = 0; i < 8; i++) value = (value << 8) | buffer[offset + i];
            return value;
        }

        private static bool ReadBerLength(Stream stream, out ulong value)
        {
            value = 0;
            int first = stream.ReadByte();
            if (first < 0) return false;
            if ((first & 0x80) == 0) { value = (ulong)first; return true; }
            int count = first & 0x7F;
            if (count == 0 || count > 8) return false;
            for (int i = 0; i < count; i++)
            {
                int next = stream.ReadByte();
                if (next < 0) return false;
                value = (value << 8) | (uint)next;
            }
            return true;
        }

        private static bool MatchPrefix(byte[] buffer, int offset, byte[] prefix)
        {
            for (int i = 0; i < prefix.Length; i++) if (buffer[offset + i] != prefix[i]) return false;
            return true;
        }

        private static string CheckMxf(FileStream stream)
        {
            long length = stream.Length;
            if (length < 105) return "too short for an MXF Header Partition Pack";
            int scanLimit = (int)Math.Min(length, 65536 + 16);
            byte[] buffer = new byte[scanLimit];
            if (!ReadExact(stream, buffer, 0, scanLimit)) return "could not read MXF header";
            int found = -1;
            for (int i = 0; i <= scanLimit - 16; i++)
            {
                if (buffer[i] != 0x06 || buffer[i + 1] != 0x0E) continue;
                if (MatchPrefix(buffer, i, MxfHeaderPartitionPrefix) && buffer[i + 14] >= 0x01 && buffer[i + 14] <= 0x04 && buffer[i + 15] == 0x00)
                { found = i; break; }
            }
            if (found < 0) return "no MXF Header Partition Pack (not a valid MXF container)";
            stream.Position = found + 16;
            ulong berLength;
            if (!ReadBerLength(stream, out berLength)) return "invalid MXF Header Partition Pack length";
            if (berLength < 88) return "MXF Header Partition Pack is too short (" + berLength + " bytes)";
            long valueStart = stream.Position;
            if (berLength > (ulong)(length - valueStart)) return "truncated MXF Header Partition Pack";
            byte[] body = new byte[88];
            if (!ReadExact(stream, body, 0, 88)) return "truncated MXF Header Partition Pack";
            long afterPack = valueStart + (long)berLength;
            ulong footerPartition = ReadBe64(body, 24);
            ulong headerByteCount = ReadBe64(body, 32);
            ulong indexByteCount = ReadBe64(body, 40);
            if (headerByteCount > (ulong)(length - afterPack)) return "truncated MXF header metadata";
            if (indexByteCount > (ulong)(length - afterPack)) return "truncated MXF index table";
            if (footerPartition > 0)
            {
                if (footerPartition > (ulong)(length - found) || found + (long)footerPartition + 16 > length)
                    return "truncated MXF (missing Footer Partition Pack)";
                stream.Position = found + (long)footerPartition;
                byte[] footerKey = new byte[16];
                if (!ReadExact(stream, footerKey, 0, 16) || !MatchPrefix(footerKey, 0, MxfFooterPartitionPrefix)
                    || footerKey[14] < 0x01 || footerKey[14] > 0x04 || footerKey[15] != 0x00)
                    return "invalid MXF Footer Partition Pack";
                ulong footerLength;
                if (!ReadBerLength(stream, out footerLength) || footerLength < 88 || footerLength > (ulong)(length - stream.Position))
                    return "truncated MXF Footer Partition Pack";
            }
            return null;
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
            {
                if (cues[i][0] < cues[i - 1][0] - slack)
                    return "Cue " + i + " is out of order: it starts at " + N(cues[i][0]) + " s, before cue " + (i - 1) + " starts at " + N(cues[i - 1][0]) + " s. Sort cues by start time.";
                if (cues[i][0] < cues[i - 1][1] - slack)
                    return "Cue " + i + " overlaps cue " + (i - 1) + ": it starts at " + N(cues[i][0]) + " s, before cue " + (i - 1) + " ends at " + N(cues[i - 1][1]) + " s.";
            }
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

        // ProjectLevel tells us the event inherits its setting. The VEGAS 23 API does not expose the effective project mode.
        internal static string BlendedFramesWarning(string mode, double sourceFps, double projectFps, double rate,
            bool trackVisible = true, bool eventMuted = false)
        {
            if (!trackVisible || eventMuted) return null;
            if (mode != "project" && mode != "smart" && mode != "force") return null;
            bool rateDiffers = Math.Abs(rate - 1) > 0.0005;
            // Tolerate small differences such as 60 fps footage in a 59.94 fps project.
            bool fpsDiffers = sourceFps > 0 && projectFps > 0 && Math.Abs(sourceFps / projectFps - 1) > 0.002;
            if (!rateDiffers && !fpsDiffers) return null;
            string reason = rateDiffers ? "speed " + N(rate) + "x" : N(sourceFps) + " fps source in a " + N(projectFps) + " fps project";
            if (mode == "project")
                return "This event inherits the project's resample mode (" + reason + "). Frame blending depends on the setting in Project Properties. "
                    + "Check that setting or inspect a short render for ghosting before changing the event.";
            return "Resample mode " + mode + " may blend neighbouring frames (" + reason + "). Check a short render for ghosting before changing the event.";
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

        // True when a snapshot should be retaken after UpdateUI: either a flat image (luma spread < 1),
        // or a non-flat frame whose 32x18 grid matches a frame from the previous snapshot batch when either
        // the timeline revision changed or the timestamp differs (same unchanged revision + same time is expected).
        internal static bool ShouldRetakeSnapshot(double? lumaSpread, string gridHash,
            IDictionary<string, double> previousBatch, string previousRevision, string currentRevision, double time)
        {
            if (lumaSpread != null && lumaSpread.Value < 1.0) return true;
            if (String.IsNullOrEmpty(gridHash) || previousBatch == null || previousBatch.Count == 0) return false;
            double previousTime;
            if (!previousBatch.TryGetValue(gridHash, out previousTime)) return false;
            return !String.Equals(previousRevision, currentRevision, StringComparison.Ordinal) || Math.Abs(previousTime - time) > 0.001;
        }

        // Stop and window close stay blocked only while an active VEGAS command runs, not while a render waits for approval.
        internal static bool CanStopConnector(bool running, bool busy, bool awaitingApproval)
        {
            return !running || !busy || awaitingApproval;
        }

        internal static bool CanClosePanel(bool busy, bool awaitingApproval)
        {
            return !busy || awaitingApproval;
        }

        // S1: approval card attention transition (1 = flash panel + VEGAS and chime, -1 = stop flashing, 0 = no change).
        internal static int ApprovalAttentionChange(bool hadApproval, bool hasApproval, bool preview)
        {
            if (preview) return 0;
            if (!hadApproval && hasApproval) return 1;
            if (hadApproval && !hasApproval) return -1;
            return 0;
        }

        // An approval card grows the window and moves what is below it: a click meant for another button can land on Export or Refuse.
        // They answer only once the card has been shown, without a press, for this long.
        internal const int ApprovalQuietMilliseconds = 2000;
        internal static bool ApprovalArmed(long quietMilliseconds) { return quietMilliseconds >= ApprovalQuietMilliseconds; }

        // S2: refresh the Keep media open chip whenever either VEGAS's close-media preference or the saved toggle changed.
        internal static bool ShouldRefreshMediaChip(bool? closeMedia, bool? shownCloseMedia, bool keepMedia, bool? shownKeepMedia)
        {
            return closeMedia != shownCloseMedia || shownKeepMedia == null || keepMedia != shownKeepMedia.Value;
        }

        // ---- Validation and rollback rules (Batch 6) ------------------------------------------------------

        internal sealed class EffectParameterInfo
        {
            internal string Type;
            internal bool CanAnimate;
            internal string[] Choices;
        }

        internal sealed class EffectParameterRequest
        {
            internal string Name, Field;
            internal double Number;
            internal string Choice;
            internal double[] Color;
            internal double[] KeyframeTimes;
        }

        // Parameter keyframe times (seconds from the event start): strictly increasing and inside the target duration.
        internal static string ParameterKeyframeTimeProblem(double time, double previous, double duration)
        {
            if (time <= previous) return "Parameter keyframe times must be strictly increasing.";
            if (time > duration + 0.000001) return "Parameter keyframe time " + N(time) + " s is beyond the target duration (" + N(duration) + " s).";
            return null;
        }

        // Validates every parameter in a batch against the effect's OFX descriptors before any preset or parameter is written.
        internal static string ValidateEffectParameters(string plugInName, bool isOfx,
            IDictionary<string, EffectParameterInfo> available, string availableText,
            IList<EffectParameterRequest> requests, double duration)
        {
            if (requests == null || requests.Count == 0) return null;
            if (!isOfx) return "Plug-in '" + plugInName + "' has no OFX parameters; use a preset.";
            foreach (EffectParameterRequest req in requests)
            {
                EffectParameterInfo info;
                if (available == null || !available.TryGetValue(req.Name, out info) || info == null)
                    return "Plug-in '" + plugInName + "' has no parameter '" + req.Name + "'." + (String.IsNullOrEmpty(availableText) ? "" : " " + availableText);
                string wrong = "Parameter '" + req.Name + "' is " + info.Type + "; supply a matching value field.";
                if (req.Field == "keyframes")
                {
                    if (info.Type != "Double" || !info.CanAnimate)
                        return "Only animatable Double parameters take keyframes. " + wrong;
                    double previous = -1;
                    if (req.KeyframeTimes != null)
                        foreach (double time in req.KeyframeTimes)
                        {
                            string problem = ParameterKeyframeTimeProblem(time, previous, duration);
                            if (problem != null) return problem;
                            previous = time;
                        }
                }
                else if (req.Field == "number")
                {
                    if (info.Type != "Double" && !(info.Type == "Integer" && req.Number == Math.Floor(req.Number) && req.Number >= Int32.MinValue && req.Number <= Int32.MaxValue))
                        return wrong;
                }
                else if (req.Field == "boolean")
                {
                    if (info.Type != "Boolean") return wrong;
                }
                else if (req.Field == "choice")
                {
                    if (info.Type != "Choice") return wrong;
                    bool found = false;
                    if (info.Choices != null)
                        foreach (string candidate in info.Choices)
                            if (candidate == req.Choice) { found = true; break; }
                    if (!found) return "Parameter '" + req.Name + "' has no choice '" + req.Choice + "'.";
                }
                else if (req.Field == "color")
                {
                    if (req.Color == null || req.Color.Length < 3 || req.Color.Length > 4) return "color needs 3 or 4 numbers.";
                    foreach (double channel in req.Color)
                        if (channel < 0 || channel > 1) return "color channels are 0..1.";
                    if (info.Type != "RGBA" && info.Type != "RGB") return wrong;
                }
                else if (req.Field == "text")
                {
                    if (info.Type != "String") return wrong;
                }
                else if (req.Field == "point")
                {
                    if (info.Type != "Double2D") return wrong;
                }
                else return wrong;
            }
            return null;
        }

        // Matches every requested pan/crop keyframe time to a distinct stored VEGAS keyframe within tolerance (seconds)
        // before any keyframe bounds are written.
        internal static string MatchKeyframeTimes(IList<double> requested, IList<double> stored, double tolerance, out int[] matchedIndices)
        {
            matchedIndices = new int[requested.Count];
            bool[] used = new bool[stored.Count];
            for (int i = 0; i < requested.Count; i++)
            {
                int best = -1; double bestDiff = tolerance;
                for (int j = 0; j < stored.Count; j++)
                {
                    if (used[j]) continue;
                    double diff = Math.Abs(stored[j] - requested[i]);
                    if (diff < bestDiff) { best = j; bestDiff = diff; }
                }
                if (best < 0) return "VEGAS did not keep the keyframe at " + N(requested[i]) + " s.";
                used[best] = true;
                matchedIndices[i] = best;
            }
            return null;
        }

        // Combines a primary action error with any rollback failures so partial cleanup errors are never swallowed.
        internal static string RollbackFailureMessage(string primaryError, IList<string> rollbackErrors)
        {
            if (rollbackErrors == null || rollbackErrors.Count == 0) return primaryError;
            string[] parts = new string[rollbackErrors.Count];
            for (int i = 0; i < rollbackErrors.Count; i++) parts[i] = rollbackErrors[i];
            return primaryError + " Rollback also failed: " + String.Join("; ", parts) + ".";
        }

        // Appends a short note when a mid-loop failure leaves earlier items in place (add_clips) or running (generate_proxies).
        internal static string PartialProgressMessage(string primaryError, int count, string singular, string plural, string field)
        {
            if (count <= 0) return primaryError;
            string noun = count == 1 ? singular : plural;
            return primaryError + " " + count.ToString(CultureInfo.InvariantCulture) + " " + noun + " before this failure (see " + field + ").";
        }

        // Exact timecode comparison (nanoseconds): any drift on PlaybackRate change is restored so sub-0.5 ms error never accumulates.
        internal static bool ShouldRestoreTime(long currentNanos, long expectedNanos)
        {
            return currentNanos != expectedNanos;
        }

        // What must hold for a cached take path to be reused: a switched or added take differs in name, stream or kind.
        internal static string TakeSignature(string name, int streamIndex, bool generated)
        {
            return (name == null ? -1 : name.Length) + ":" + name + "/" + streamIndex + (generated ? "g" : "f");
        }

        // Revision(): an event's take path as {signature, path}, read again (read is Take.MediaPath) only when the
        // event is not in known or its take signature changed.
        internal static string[] TakePath(Dictionary<long, string[]> known, long eventId, string signature, Func<string> read)
        {
            string[] entry;
            if (known != null && known.TryGetValue(eventId, out entry) && entry[0] == signature) return entry;
            return new string[] { signature, read() };
        }

        // Candidate keys for removing a generated Media from VEGAS's MediaPool: try KeyString first, then FilePath if distinct.
        internal static List<string> GeneratedMediaKeys(string keyString, string filePath)
        {
            List<string> keys = new List<string>();
            if (!String.IsNullOrEmpty(keyString)) keys.Add(keyString);
            if (!String.IsNullOrEmpty(filePath) && !keys.Contains(filePath)) keys.Add(filePath);
            return keys;
        }

        // Guard before MediaPool.Remove(key): only remove when the pool entry resolved for `key` has the exact MediaID we created.
        internal static bool CanRemovePooledMedia(bool valid, string key, uint? foundMediaId, uint createdMediaId)
        {
            return valid && !String.IsNullOrEmpty(key) && foundMediaId != null && foundMediaId.Value == createdMediaId;
        }

        // Indices of extra takes added after `countBefore`, ordered back-to-front (VEGAS invalidates later Take indices on removal).
        internal static List<int> ExtraTakeIndices(int countBefore, int countAfter)
        {
            List<int> indices = new List<int>();
            if (countBefore < 0 || countAfter <= countBefore) return indices;
            for (int i = countAfter - 1; i >= countBefore; i--) indices.Add(i);
            return indices;
        }

        // ---- Placement and preflight rules (Batch 7) ------------------------------------------------------

        // Off-grid video clip start warning (A1 / F7): VEGAS shows frame 1 first when an event starts between two project frames.
        // Returns null when start is within 0.01 frames of the project frame grid (matching FrameRegion), else an invariant-culture warning.
        internal static string OffGridStartWarning(double start, double fps, int clipIndex, string label)
        {
            if (fps <= 0) return null;
            double exact = start * fps;
            long nearest = (long)Math.Round(exact, MidpointRounding.AwayFromZero);
            if (Math.Abs(exact - nearest) <= 0.01) return null;
            double frameTime = nearest / fps;
            string who = String.IsNullOrEmpty(label)
                ? "Clip " + clipIndex.ToString(CultureInfo.InvariantCulture)
                : "Clip " + clipIndex.ToString(CultureInfo.InvariantCulture) + " ('" + label + "')";
            return who + " starts at " + N(start) + " s, off the " + N(fps) + " fps project frame grid (nearest frame "
                + nearest.ToString(CultureInfo.InvariantCulture) + " at " + N(frameTime)
                + " s): VEGAS may skip frame 0 and show frame 1 first.";
        }

        // Millisecond-rounded frame times warn for two clips in three at 59.94 fps: the receipt lists the first few clips
        // and counts the rest, so 256 clips cannot put 49 KB of warnings in one reply.
        internal const int OffGridWarningsListed = 5;

        internal static string MoreOffGridWarning(int offGrid)
        {
            int more = offGrid - OffGridWarningsListed;
            if (more <= 0) return null;
            return more.ToString(CultureInfo.InvariantCulture) + " more video " + (more == 1 ? "clip starts" : "clips start")
                + " off the frame grid (not listed). Compute start as frame / fps and keep 6 decimals.";
        }

        // True when a video track has non-default Track Motion (PiP, offset, scaling, rotation, or multiple keyframes).
        // Each keyframe entry is { x, y, width, height, rotationZ }.
        internal static bool HasCustomTrackMotion(bool hasMotionData, IList<double[]> keyframes, int projectWidth, int projectHeight)
        {
            if (hasMotionData) return true;
            if (keyframes == null || keyframes.Count == 0) return false;
            if (keyframes.Count > 1) return true;
            double[] k = keyframes[0];
            if (k == null || k.Length < 5) return false;
            return Math.Abs(k[0]) > 0.5 || Math.Abs(k[1]) > 0.5
                || (projectWidth > 0 && Math.Abs(k[2] - projectWidth) > 0.5)
                || (projectHeight > 0 && Math.Abs(k[3] - projectHeight) > 0.5)
                || Math.Abs(k[4]) > 0.0001;
        }

        // Compares project and render template dimensions (B1 / G10): a size mismatch with Track Motion is a problem because
        // VEGAS switches Track Motion to output units; without Track Motion it stays a warning (9:16-on-UHD workflow).
        internal static string TemplateSizeFinding(int projectWidth, int projectHeight, int templateWidth, int templateHeight,
            bool hasTrackMotion, out string code, out string severity)
        {
            code = null; severity = null;
            if (projectWidth <= 0 || projectHeight <= 0 || templateWidth <= 0 || templateHeight <= 0) return null;
            if (templateWidth == projectWidth && templateHeight == projectHeight) return null;
            string tpl = templateWidth.ToString(CultureInfo.InvariantCulture) + "x" + templateHeight.ToString(CultureInfo.InvariantCulture);
            string proj = projectWidth.ToString(CultureInfo.InvariantCulture) + "x" + projectHeight.ToString(CultureInfo.InvariantCulture);
            if (hasTrackMotion)
            {
                code = "track_motion_template_size";
                severity = "problem";
                return "Track has Track Motion (Picture-in-Picture), and render template size " + tpl + " differs from project size "
                    + proj + ": VEGAS evaluates Track Motion in output units when the template size differs, shifting and rescaling the track. "
                    + "Match the project and template sizes or remove Track Motion.";
            }
            code = "template_size_mismatch";
            severity = "warning";
            return "Render template size " + tpl + " differs from project size " + proj + ". Match the project size unless scaling or cropping afterwards.";
        }

        internal static string UnreadableTrackMotionWarning(int projectWidth, int projectHeight, int templateWidth, int templateHeight, string error)
        {
            string tpl = templateWidth.ToString(CultureInfo.InvariantCulture) + "x" + templateHeight.ToString(CultureInfo.InvariantCulture);
            string proj = projectWidth.ToString(CultureInfo.InvariantCulture) + "x" + projectHeight.ToString(CultureInfo.InvariantCulture);
            return "Could not read Track Motion while checking render template size " + tpl + " against project size " + proj
                + (String.IsNullOrEmpty(error) ? "" : " (" + error + ")") + ": inspect this track in VEGAS.";
        }

        internal static readonly string[] CompositeNames = { "normal", "add", "subtract", "multiply", "screen", "overlay", "hard_light", "dodge", "burn", "darken",
            "lighten", "difference", "cut" };

        // Only normal source-alpha tracks cover a black backdrop on their own (B2); Multiply and other blend/mask modes do not hide gaps beneath them.
        internal static bool CoversBackdrop(string compositeMode)
        {
            return String.Equals(compositeMode, "SrcAlpha", StringComparison.OrdinalIgnoreCase)
                || String.Equals(compositeMode, "SrcAlpha3D", StringComparison.OrdinalIgnoreCase);
        }

        // Stretches inside [0, end) covered by lower video tracks where a visible Multiply track above has no event (longer than minimum):
        // VEGAS renders black there (docs/vegas-api-notes.md). Intersecting with lowerCovered avoids double-reporting plain footage gaps.
        internal static List<double[]> MultiplyGaps(IList<double[]> multiplyEvents, IList<double[]> lowerCovered, double end, double minimum)
        {
            List<double[]> result = new List<double[]>();
            if (lowerCovered == null || lowerCovered.Count == 0 || end <= 0) return result;
            List<double[]> sortedLower = new List<double[]>();
            foreach (double[] span in lowerCovered)
            {
                double lo = Math.Max(0, span[0]), hi = Math.Min(end, span[1]);
                if (hi > lo) sortedLower.Add(new double[] { lo, hi });
            }
            if (sortedLower.Count == 0) return result;
            sortedLower.Sort(delegate (double[] a, double[] b) { return a[0].CompareTo(b[0]); });
            List<double[]> merged = new List<double[]>();
            double curStart = sortedLower[0][0], curEnd = sortedLower[0][1];
            for (int i = 1; i < sortedLower.Count; i++)
            {
                if (sortedLower[i][0] <= curEnd) curEnd = Math.Max(curEnd, sortedLower[i][1]);
                else { merged.Add(new double[] { curStart, curEnd }); curStart = sortedLower[i][0]; curEnd = sortedLower[i][1]; }
            }
            merged.Add(new double[] { curStart, curEnd });
            foreach (double[] gap in Gaps(multiplyEvents ?? new List<double[]>(), end, minimum))
                foreach (double[] cover in merged)
                {
                    double lo = Math.Max(gap[0], cover[0]), hi = Math.Min(gap[1], cover[1]);
                    if (hi - lo > minimum) result.Add(new double[] { lo, hi });
                }
            return result;
        }

        // B3: emitted when Velocity(video) or RampReach throws so preflight never silently skips source-overrun checks.
        internal static string UnreadableVelocityWarning(string error)
        {
            return "Velocity envelope could not be read" + (String.IsNullOrEmpty(error) ? "" : " (" + error + ")")
                + ": source overrun was not checked for this event. Inspect the ramp in VEGAS.";
        }

        // B4: validates an absolute project track insertion index (0 = top, trackCount = bottom).
        internal static string TrackInsertProblem(int index, int trackCount)
        {
            if (index < 0 || index > trackCount)
                return "Track insertion index " + index.ToString(CultureInfo.InvariantCulture) + " is out of range (0.."
                    + trackCount.ToString(CultureInfo.InvariantCulture) + "). Inspect get_project again. Nothing was changed.";
            return null;
        }

        // B9: honest summary shape when Preflight throws inside RenderSummary (null counts instead of missing/zero).
        internal static Dictionary<string, object> PreflightSummaryError(string message)
        {
            return new Dictionary<string, object>
            {
                { "problems", null }, { "warnings", null }, { "first_problem", null },
                { "error", String.IsNullOrEmpty(message) ? "unknown error" : message }
            };
        }

        // B9: approval-card preflight line (shown in orange), surfacing both preflight errors and problem counts.
        internal static string PreflightCardNote(IDictionary<string, object> preflight)
        {
            if (preflight == null) return null;
            object errorValue;
            if (preflight.TryGetValue("error", out errorValue) && errorValue != null)
            {
                string text = Convert.ToString(errorValue, CultureInfo.InvariantCulture);
                if (!String.IsNullOrEmpty(text))
                    return "Preflight failed: " + text + ". Check the timeline in VEGAS before exporting.";
            }
            object countValue, firstValue;
            if (preflight.TryGetValue("problems", out countValue) && countValue != null)
            {
                int problems = Convert.ToInt32(countValue, CultureInfo.InvariantCulture);
                if (problems > 0)
                {
                    string first = preflight.TryGetValue("first_problem", out firstValue) && firstValue != null
                        ? Convert.ToString(firstValue, CultureInfo.InvariantCulture) : "";
                    return "Preflight: " + problems.ToString(CultureInfo.InvariantCulture) + (problems == 1 ? " problem. " : " problems. ") + first;
                }
            }
            return null;
        }

        // ---- Revision and panel lifecycle rules (Batch 9) -------------------------------------------------

        // R1: track header for the revision fingerprint, covering index, kind, event count, mute and solo state.
        internal static string TrackHeader(int index, bool isVideo, int eventCount, bool mute, bool solo)
        {
            return "T" + index.ToString(CultureInfo.InvariantCulture) + (isVideo ? "v" : "a")
                + eventCount.ToString(CultureInfo.InvariantCulture) + "," + (mute ? "1" : "0") + "," + (solo ? "1" : "0") + "|";
        }

        // W1: create and open a panel without leaking it on failure or dropping a live panel when Activate fails.
        internal static void OpenPanel<T>(ref T slot, Func<T, bool> isDisposed, Func<T> create, Action<T> open, Action<T> activate, Action<T> dispose) where T : class
        {
            if (slot == null || isDisposed(slot))
            {
                T created = create();
                try
                {
                    open(created);
                }
                catch (Exception)
                {
                    if (created != null) { try { dispose(created); } catch (Exception) { } }
                    throw;
                }
                slot = created;
            }
            else
            {
                activate(slot);
            }
        }
    }

    // The window palette (0xRRGGBB): quiet slate surfaces, and a tally band that takes the state's colour. It lives here,
    // without drawing types, so a test can prove that every text colour reaches 4.5:1 and every state mark 3:1 on each surface.
    // A ripple event as planning sees it (times in ticks of Timecode.Nanos, 100 ns: RipplePlanner.PerSecond). Group is the smallest EventID of its group, 0 when ungrouped.
    internal sealed class RippleEvent
    {
        internal long Id, Start, End, Group;
        internal int Track;
        internal bool Locked, InScope;
        internal string Name, Label;      // Label: how to name an event that has no ID yet (a forecast's "$0.0"); null for the ID
    }

    // The envelope point times and track motion keyframe times of one track in scope.
    internal sealed class RippleTrack
    {
        internal int Index;
        internal List<Dictionary<long, Tuple<double, int>>> Envelopes = new List<Dictionary<long, Tuple<double, int>>>();
        internal List<long> MotionKeys = new List<long>();
    }

    internal sealed class RippleMove
    {
        internal long Id, From, To;
    }

    internal sealed class RipplePlan
    {
        internal string Refusal, Warning;
        internal long Point, Shift, GapStart, GapEnd;
        internal List<RippleMove> Moves = new List<RippleMove>();
    }

    // Pure planning for vegas_ripple and the ripple step of vegas_batch. Actions.Ripple reads VEGAS, plans here, then applies
    // the plan: events move by Shift from Point on; markers, regions and envelope points follow the same shift.
    internal static class RipplePlanner
    {
        // Timecode.Nanos counts hundred-nanosecond units despite its name (ScriptPortal.Vegas.xml, FromNanos; ToMilliseconds
        // multiplies it by 0.0001).
        internal const double PerSecond = 10000000.0;

        private static string S(long time) { return OutputRules.N(time / PerSecond) + " s"; }

        internal static RipplePlan Plan(long start, long delta, bool closeGap, bool allTracks, double frameTicks,
            IList<RippleEvent> events, IList<RippleTrack> tracks, IList<long> markers, IList<long[]> regions, IList<long> commands)
        {
            RipplePlan plan = new RipplePlan();
            // A time read from get_project and rounded is off the event's edge by less than half a frame: that edge is meant.
            long nearest = (long)(frameTicks / 2), asked = start;
            foreach (RippleEvent ev in events)
                if (ev.InScope)
                    foreach (long edge in new long[] { ev.Start, ev.End })
                        if (Math.Abs(edge - asked) < nearest) { nearest = Math.Abs(edge - asked); start = edge; }
            long point = start, shift = delta;
            if (closeGap)
            {
                // The empty span that contains start, on the chosen tracks, closed exactly in nanoseconds.
                long gapStart = 0, gapEnd = long.MaxValue;
                bool after = false;
                foreach (RippleEvent ev in events)
                {
                    if (!ev.InScope) continue;
                    if (ev.Start < start && start < ev.End) { plan.Refusal = "Event " + Describe(ev) + " crosses start (" + S(start) + "): split it there first."; return plan; }
                    if (ev.End <= start) gapStart = Math.Max(gapStart, ev.End);
                    else if (ev.Start >= start) { after = true; gapEnd = Math.Min(gapEnd, ev.Start); }
                }
                if (!after) { plan.Refusal = "No event starts after start on the chosen tracks: there is no gap to close after it."; return plan; }
                if (gapEnd <= gapStart) { plan.Refusal = "The span around start has no length on the chosen tracks: nothing to close."; return plan; }
                point = gapEnd; shift = gapStart - gapEnd;
                plan.GapStart = gapStart; plan.GapEnd = gapEnd;
            }
            else if (shift == 0) { plan.Refusal = "delta must not be zero."; return plan; }
            plan.Point = point; plan.Shift = shift;
            if (!closeGap)
            {
                double quotient = shift / frameTicks;   // not refused: a sub-frame move is reported and kept
                if (Math.Abs(quotient - Math.Round(quotient)) > 0.001)   // a tick is 0.000006 frame at 59.94 fps
                    plan.Warning = "delta is not a whole number of frames: the moved events keep their sub-frame position on the frame grid; "
                        + "use close_gap to close a gap exactly.";
            }
            long holeStart = shift < 0 ? point + shift : point;
            if (holeStart < 0) { plan.Refusal = "The span to close would start before 0 s."; return plan; }
            foreach (RippleEvent ev in events)
                if (ev.InScope && ev.Start < point && point < ev.End) { plan.Refusal = "Event " + Describe(ev) + " crosses " + S(point) + ": split it there first."; return plan; }
            if (shift < 0)
                foreach (RippleEvent ev in events)
                    if (ev.InScope && ev.Start < point && ev.End > holeStart)
                    { plan.Refusal = "Event " + Describe(ev) + " lies inside the span to close (" + S(holeStart) + " to " + S(point) + ")."; return plan; }
            HashSet<long> movedIds = new HashSet<long>();
            Dictionary<long, RippleEvent> movedByGroup = new Dictionary<long, RippleEvent>();
            foreach (RippleEvent ev in events)
            {
                if (!ev.InScope || ev.Start < point) continue;
                if (ev.Locked) { plan.Refusal = "Event " + Describe(ev) + " is locked."; return plan; }
                plan.Moves.Add(new RippleMove { Id = ev.Id, From = ev.Start, To = ev.Start + shift });
                movedIds.Add(ev.Id);
                if (ev.Group != 0 && !movedByGroup.ContainsKey(ev.Group)) movedByGroup.Add(ev.Group, ev);
            }
            // A partner that ends before the point stays without harm: VEGAS keeps both halves of a split in one group (live,
            // 2026-12-22), and splitting before inserting time is the usual case. One that lies after it would lose its sync.
            foreach (RippleEvent ev in events)
            {
                RippleEvent mover;
                if (ev.Group == 0 || ev.End <= point || movedIds.Contains(ev.Id) || !movedByGroup.TryGetValue(ev.Group, out mover)) continue;
                plan.Refusal = "Event " + Describe(ev) + " is grouped with event " + Describe(mover) + ", which would move; "
                    + "add track " + ev.Track + " to track_indices, or ungroup them.";
                return plan;
            }
            // What sits exactly where the span starts belongs to what comes before it, and stays.
            foreach (long time in markers)
                if (time > holeStart && time < point) { plan.Refusal = "A marker at " + S(time) + " lies inside the span to close."; return plan; }
            foreach (long time in commands)
                if (time > holeStart && time < point) { plan.Refusal = "A caption marker at " + S(time) + " lies inside the span to close."; return plan; }
            foreach (long[] region in regions)
            {
                long end = region[0] + region[1];
                if ((region[0] > holeStart && region[0] < point) || (end > holeStart && end < point))
                { plan.Refusal = "A region edge lies inside the span to close (region at " + S(region[0]) + ")."; return plan; }
                if (region[1] > 0 && ShiftedEnd(end, point, shift) <= Shifted(region[0], point, shift))
                { plan.Refusal = "Closing the span would empty the region at " + S(region[0]) + "."; return plan; }
            }
            foreach (RippleTrack track in tracks)
            {
                foreach (var envelope in track.Envelopes)
                {
                    foreach (long time in envelope.Keys)
                        if (time > holeStart && time < point)
                        { plan.Refusal = "Track " + track.Index + " has an envelope point at " + S(time) + " inside the span to close."; return plan; }
                    // Only the two edges can coincide once the open interval is empty.
                    if (shift < 0 && envelope.ContainsKey(holeStart) && envelope.ContainsKey(point) && !envelope[holeStart].Equals(envelope[point]))
                    {
                        plan.Refusal = "Track " + track.Index + " has incompatible envelope points at " + S(holeStart) + " and " + S(point) + " (different values or curves).";
                        return plan;
                    }
                }
                // The keyframe at 0 s is the track's resting place.
                foreach (long time in track.MotionKeys)
                    if (time > 0 && time >= holeStart) { plan.Refusal = "Track " + track.Index + " has track motion keyframes at or after the point: move them with vegas_set_track_motion first."; return plan; }
            }
            return plan;
        }

        internal static long Shifted(long time, long point, long shift) { return time >= point ? time + shift : time; }

        // The end of a region: one that ends where time is inserted keeps its length, one that ends with a closed gap ends sooner.
        internal static long ShiftedEnd(long end, long point, long shift) { return end > point || (shift < 0 && end == point) ? end + shift : end; }

        private static string Describe(RippleEvent ev)
        {
            return (ev.Label ?? ev.Id.ToString(CultureInfo.InvariantCulture)) + (string.IsNullOrEmpty(ev.Name) ? "" : " (" + ev.Name + ")") + " on track " + ev.Track;
        }
    }

    // Pure rules of vegas_batch: which actions a step may run, and "$step.n" references to events an earlier step made.
    internal static class BatchRules
    {
        // The edits a batch step may run: every one is undone by the batch's one VEGAS undo. set_project and merge_project stay apart.
        internal static readonly string[] StepActions =
        {
            "add_clips", "edit_event", "split_event", "delete_event", "ripple", "set_audio", "set_event_speed", "set_event_motion",
            "set_event_velocity", "set_track_motion", "add_effect", "set_effect", "remove_effect", "set_transition", "set_markers",
            "set_captions", "add_generated", "add_subtitles", "add_adjustment_track", "replace_media"
        };

        private static readonly System.Text.RegularExpressions.Regex Reference = new System.Text.RegularExpressions.Regex(
            @"^\$(\d{1,2})\.(\d{1,4})$", System.Text.RegularExpressions.RegexOptions.CultureInvariant);

        internal static bool Allowed(string action)
        {
            return action != null && Array.IndexOf(StepActions, action) >= 0;
        }

        // Returns null and the ID, or the refusal. produced[i] holds the event IDs step i made, in reply order.
        internal static string Resolve(string text, int step, List<List<long>> produced, out long id)
        {
            id = 0;
            System.Text.RegularExpressions.Match match = Reference.Match(text ?? "");
            if (!match.Success) return "event_id " + text + " is not a $step.n reference.";
            int from = int.Parse(match.Groups[1].Value, CultureInfo.InvariantCulture), number = int.Parse(match.Groups[2].Value, CultureInfo.InvariantCulture);
            if (from >= step || from >= produced.Count) return "event_id " + text + " must name an earlier step.";
            if (number >= produced[from].Count) return "event_id " + text + " names event " + number + " of step " + from + ", which made " + produced[from].Count + " event(s).";
            id = produced[from][number];
            return null;
        }

        // What to do with a failed batch's undo block. "undo": the fingerprint changed. "cancel": it did not and no step had completed.
        // "unknown": it could not be read, or steps completed without a change it shows. A property it does not cover may then have
        // changed, so the block is kept; an undo is not sent either, for a block VEGAS found empty may have left no entry of its own.
        internal static string Rollback(string before, string after, int applied)
        {
            if (before == null || after == null) return "unknown";
            if (before != after) return "undo";
            return applied == 0 ? "cancel" : "unknown";
        }

        // The reply's text for a failed batch. rollback: "not_needed" (no change), "requested" (VEGAS undo sent), "failed", "unknown".
        internal static string FailureMessage(int step, string action, string error, string rollback, string undoError, long applied)
        {
            // A tool's own "Nothing was changed." is about its step alone, and would mislead here.
            string head = "Step " + step + " (" + action + ") failed: " + System.Text.RegularExpressions.Regex.Replace(error ?? "", @"\s*Nothing was changed[^.]*\.?", "").TrimEnd('.', ' ') + ". ";
            if (rollback == "not_needed") return head + "No step changed the timeline; nothing was undone.";
            if (rollback == "requested")
                return head + "VEGAS was asked to undo the whole batch (" + applied + " step(s) had applied). Confirm with get_project that the revision "
                    + "is expected_revision. Do not replay the batch.";
            if (rollback == "failed")
                return head + "The undo could not be requested (" + undoError + "). Inspect get_project; one Ctrl+Z in VEGAS reverts the batch. Do not replay it.";
            return head + "Nothing was undone: what the " + applied + " applied step(s) changed could not be established. Inspect get_project; what the "
                + "batch did is one entry in Edit > Undo of VEGAS.";
        }
    }

    internal static class Theme
    {
        internal const int Base = 0x102732, Card = 0x204452, Hover = 0x183945, Well = 0x081E29, Hair = 0x234553,
            Ink = 0xEDF3F4, Muted = 0xA9C2CE, Faint = 0x86A7B6,
            Blue = 0xEF88B0, BlueText = 0xF4A6C6, Green = 0x4CDFD2, Orange = 0xF0B23A, Red = 0xF0706A, RedText = 0xFF9E99;
        // The tally band: its fill in each state (WorkRest is the part of a render not yet done) and the ink drawn on it.
        internal const int ReadyBand = 0x081E29, WorkBand = 0x12646B, WorkRest = 0x103442, AskBand = 0xF0B23A, OffBand = 0x3B4048,
            FailBand = 0xB93A36, BandInk = 0xFFFFFF, AskInk = 0x1C1A14;

        internal static readonly int[] Surfaces = { Base, Card, Hover, Well };
        internal static readonly int[] Texts = { Ink, Muted, BlueText, Green, Orange, RedText };
        internal static readonly int[] Marks = { Blue, Green, Orange, Red, Faint };
        // Text drawn on a filled background, {text, fill}: the tally band in each state (its buttons use the same pair, inverted).
        internal static readonly int[][] FilledPairs = { new[] { BandInk, ReadyBand }, new[] { BandInk, WorkBand }, new[] { BandInk, WorkRest },
            new[] { AskInk, AskBand }, new[] { Ink, OffBand }, new[] { BandInk, FailBand } };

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
