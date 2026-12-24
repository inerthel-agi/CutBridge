using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Text;
using System.Text.RegularExpressions;
using System.Web.Script.Serialization;

namespace CutBridge.VegasConnector
{
    internal static class Protocol
    {
        internal const string Version = "1.5.0";
        internal const int MaxJsonBytes = 1048576;
        internal static readonly Regex IdPattern = new Regex("^[0-9a-f]{32}$", RegexOptions.CultureInvariant);

        // VEGAS shows "<N>% - <project> - VEGAS Pro 23.0" in its main window title while it renders, and
        // "0% (2 of 108) - Opening project" or "<N>% - Building peaks..." while it loads or builds peaks.
        // Only the VEGAS main window may be read or have a Cancel pressed, never a dialog (Preferences, File Open, Render As, #32770).
        internal static readonly Regex ProgressTitlePattern = new Regex(@"^(\d{1,3})\s?%(\s*\([^)]*\))?\s-\s", RegexOptions.CultureInvariant);

        private static readonly string[] ExternalOperationPrefixes = { "Building peak", "Opening project", "Loading project", "Saving project", "Conforming media" };

        private static bool IsExternalOperationTitle(string rest)
        {
            string trimmed = (rest ?? "").TrimStart();
            foreach (string prefix in ExternalOperationPrefixes)
                if (trimmed.StartsWith(prefix, StringComparison.OrdinalIgnoreCase)) return true;
            return false;
        }

        // className is the window class (VEGAS main window: "Vegas.Class..."); loading is true for "(n of m)" or known operation prefixes.
        internal static bool IsMainWindowProgress(string className, string title, out double percent, out bool loading)
        {
            percent = -1; loading = false;
            if (className == null || title == null) return false;
            if (!className.StartsWith("Vegas.Class", StringComparison.OrdinalIgnoreCase)) return false;
            Match match = ProgressTitlePattern.Match(title);
            if (!match.Success) return false;
            percent = Double.Parse(match.Groups[1].Value, CultureInfo.InvariantCulture);
            loading = match.Groups[2].Success || IsExternalOperationTitle(title.Substring(match.Length));
            return true;
        }

        private static readonly Regex ProgressWindowTitle = new Regex(@"\d\s?%\s*$", RegexOptions.CultureInvariant);

        // Is this top-level VEGAS window a dialog that blocks the main window? A Win32 dialog (#32770: Open, Preferences,
        // Low on Memory) always counts. VEGAS 23 shows Missing Media as a WPF window (class "HwndWrapper[VEGAS Domain;;<guid>]",
        // measured 2026-12-06): it counts while it is enabled and the main window is disabled. The render progress window has
        // the same class ("Writing MP4 File: 36%") and is no dialog; WPF popups have no title.
        internal static bool IsModalDialogWindow(string className, string title, bool enabled, bool mainEnabled)
        {
            if (className == "#32770") return true;
            if (className == null || !className.StartsWith("HwndWrapper[", StringComparison.Ordinal) || !enabled || mainEnabled) return false;
            return !System.String.IsNullOrWhiteSpace(title) && !ProgressWindowTitle.IsMatch(title);
        }

        internal static string Home()
        {
            return ResolveHome(Environment.GetEnvironmentVariable("CUTBRIDGE_HOME"),
                Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments));
        }

        internal static string ResolveHome(string configured, string documents)
        {
            if (!System.String.IsNullOrWhiteSpace(configured)) return AbsolutePath(configured.Trim(), true);
            string sidecar = Path.Combine(documents, "Vegas Application Extensions", "CutBridge.home");
            if (!File.Exists(sidecar))
                throw new FileNotFoundException("CutBridge mailbox is not configured. Run scripts/Install-Vegas.ps1 to create CutBridge.home.", sidecar);
            if (new FileInfo(sidecar).Length > 8192) throw new ArgumentException("CutBridge.home exceeds the supported path length.");
            return AbsolutePath(File.ReadAllText(sidecar, new UTF8Encoding(false, true)).Trim(), true);
        }

        // True when the mailbox comes from CutBridge.home rather than from CUTBRIDGE_HOME.
        internal static bool HomeFromSidecar()
        {
            return System.String.IsNullOrWhiteSpace(Environment.GetEnvironmentVariable("CUTBRIDGE_HOME"));
        }

        // A sidecar that names a missing folder, or a leftover ...\work\bridge whose repo moved away
        // (missing sibling cutbridge\), must not be connected to silently.
        internal static string SidecarHomeProblem(string home, Predicate<string> directoryExists)
        {
            if (!directoryExists(home))
                return "Mailbox folder not found: " + home + ". Run scripts/Install-Vegas.ps1 from the current CutBridge folder.";
            string full = Path.GetFullPath(home).TrimEnd('\\', '/');
            if (System.String.Equals(Path.GetFileName(full), "bridge", StringComparison.OrdinalIgnoreCase))
            {
                string parent = Path.GetDirectoryName(full);
                if (!System.String.IsNullOrEmpty(parent) && System.String.Equals(Path.GetFileName(parent), "work", StringComparison.OrdinalIgnoreCase))
                {
                    string repo = Path.GetDirectoryName(parent);
                    if (!System.String.IsNullOrEmpty(repo) && !directoryExists(Path.Combine(repo, "cutbridge")))
                        return "Mailbox folder " + home + " has no CutBridge checkout next to it (missing " + Path.Combine(repo, "cutbridge")
                            + "). The repository appears to have moved; run scripts/Install-Vegas.ps1 from the current CutBridge folder.";
                }
            }
            return null;
        }

        // The path stored in CutBridge.home, or null when it is missing or unreadable.
        internal static string SidecarHome(string documents)
        {
            try
            {
                string sidecar = Path.Combine(documents, "Vegas Application Extensions", "CutBridge.home");
                if (!File.Exists(sidecar) || new FileInfo(sidecar).Length > 8192) return null;
                return File.ReadAllText(sidecar, new UTF8Encoding(false, true)).Trim();
            }
            catch (IOException) { return null; }
            catch (UnauthorizedAccessException) { return null; }
            catch (ArgumentException) { return null; }
        }

        internal const string OpenRequest = "open-panel.request";
        internal const double OpenRequestSeconds = 300;

        // True once for a request left by scripts/Start-Vegas.ps1 in the last five minutes. The file is removed either way; one that
        // cannot be removed counts as no request, so the panel never opens again by itself on a later start.
        internal static bool TakeOpenRequest(string home, DateTime nowUtc)
        {
            string path = Path.Combine(home, OpenRequest);
            if (!File.Exists(path)) return false;
            double age = (nowUtc - File.GetLastWriteTimeUtc(path)).TotalSeconds;
            return DeleteQuietly(path) && age >= -5 && age <= OpenRequestSeconds;
        }

        internal static JavaScriptSerializer Serializer()
        {
            return new JavaScriptSerializer { MaxJsonLength = MaxJsonBytes, RecursionLimit = 32 };
        }

        internal static bool IsRequestFile(string path)
        {
            return System.String.Equals(Path.GetExtension(path), ".json", StringComparison.OrdinalIgnoreCase)
                && IdPattern.IsMatch(Path.GetFileNameWithoutExtension(path));
        }

        internal static Dictionary<string, object> ReadObject(string path)
        {
            if (new FileInfo(path).Length > MaxJsonBytes) throw new ArgumentException("Request exceeds 1 MiB.");
            return Object(Serializer().DeserializeObject(File.ReadAllText(path, new UTF8Encoding(false, true))), "request");
        }

        // A value whose JSON does not fit MaxJsonBytes (the limit Python also enforces when reading).
        internal sealed class OversizeException : InvalidOperationException
        {
            internal OversizeException(string message) : base(message) { }
        }

        internal static byte[] Encode(object value)
        {
            string json;
            try { json = Serializer().Serialize(value); }
            catch (InvalidOperationException) { throw new OversizeException("JSON exceeds the 1 MiB limit."); }
            catch (ArgumentException) { throw new OversizeException("JSON exceeds the nesting or size limit."); }
            byte[] bytes = new UTF8Encoding(false).GetBytes(json);
            if (bytes.Length > MaxJsonBytes) throw new OversizeException("JSON exceeds the 1 MiB limit.");
            return bytes;
        }

        // Liveness files: advisory, so no flush to disk and one attempt; the next heartbeat replaces a missed one.
        internal static void WriteAdvisory(string path, object value) { WriteFile(path, Encode(value), false, 0); }

        internal static void WriteAtomic(string path, object value) { WriteFile(path, Encode(value), true, 40); }

        internal static void WriteAtomicBytes(string path, byte[] bytes) { WriteFile(path, bytes, true, 40); }

        private static void WriteFile(string path, byte[] bytes, bool durable, int retries)
        {
            string temp = path + "." + Guid.NewGuid().ToString("N") + ".tmp";
            try
            {
                using (FileStream stream = new FileStream(temp, FileMode.CreateNew, FileAccess.Write, FileShare.None))
                {
                    stream.Write(bytes, 0, bytes.Length);
                    if (durable) stream.Flush(true);
                }
                // Readers that do not share delete access (Python's open on Windows) make
                // ReplaceFile fail transiently; their reads last microseconds, so retry briefly.
                for (int attempt = 0; ; attempt++)
                {
                    try
                    {
                        if (File.Exists(path)) File.Replace(temp, path, null);
                        else File.Move(temp, path);
                        break;
                    }
                    catch (IOException) { if (attempt >= retries) throw; System.Threading.Thread.Sleep(25); }
                    catch (UnauthorizedAccessException) { if (attempt >= retries) throw; System.Threading.Thread.Sleep(25); }
                }
            }
            finally { if (File.Exists(temp)) File.Delete(temp); }
        }

        // Deleting a mailbox file can collide with a Python reader that does not share delete access (a poll of
        // the job). The job's terminal reply is already written, so a failed delete must never stop the connector:
        // retry briefly, then leave the file; recovery on the next start sees the terminal reply and removes it.
        internal static bool DeleteQuietly(string path)
        {
            for (int attempt = 0; attempt <= 40; attempt++)
            {
                try { File.Delete(path); return true; }
                catch (IOException) { if (attempt == 40) return false; System.Threading.Thread.Sleep(25); }
                catch (UnauthorizedAccessException) { if (attempt == 40) return false; System.Threading.Thread.Sleep(25); }
            }
            return false;
        }

        private static readonly Regex StatePrefix = new Regex("^\\{\"id\":\"[0-9a-f]{32}\",\"state\":\"([a-z]+)\"", RegexOptions.CultureInvariant);

        // State of a reply file. The connector writes id then state first, so a short prefix is enough;
        // anything else falls back to the full parse (which throws what ReadObject throws).
        internal static string ResponseState(string path)
        {
            byte[] head = new byte[160]; int count;
            using (FileStream stream = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
                count = stream.Read(head, 0, head.Length);
            Match match = StatePrefix.Match(Encoding.UTF8.GetString(head, 0, count));
            return match.Success ? match.Groups[1].Value : String(ReadObject(path), "state");
        }

        internal static Dictionary<string, object> Object(object value, string label)
        {
            Dictionary<string, object> result = value as Dictionary<string, object>;
            if (result == null) throw new ArgumentException(label + " must be an object.");
            return result;
        }

        internal static void Keys(Dictionary<string, object> value, params string[] names)
        {
            HashSet<string> allowed = new HashSet<string>(names, StringComparer.Ordinal);
            foreach (string key in value.Keys)
                if (!allowed.Contains(key)) throw new ArgumentException("Unknown field: " + key);
        }

        internal static object Required(Dictionary<string, object> value, string name)
        {
            object result;
            if (!value.TryGetValue(name, out result) || result == null) throw new ArgumentException("Missing field: " + name);
            return result;
        }

        internal static string String(Dictionary<string, object> value, string name)
        {
            string result = Required(value, name) as string;
            if (System.String.IsNullOrWhiteSpace(result)) throw new ArgumentException(name + " must be a nonempty string.");
            return result;
        }

        internal static bool Boolean(Dictionary<string, object> value, string name, bool fallback)
        {
            object result;
            if (!value.TryGetValue(name, out result)) return fallback;
            if (!(result is bool)) throw new ArgumentException(name + " must be a boolean.");
            return (bool)result;
        }

        internal static double Number(Dictionary<string, object> value, string name, double min, double max)
        {
            object raw = Required(value, name);
            if (!(raw is int || raw is long || raw is double || raw is decimal || raw is float))
                throw new ArgumentException(name + " must be a number.");
            double result = Convert.ToDouble(raw, CultureInfo.InvariantCulture);
            if (Double.IsNaN(result) || Double.IsInfinity(result) || result < min || result > max)
                throw new ArgumentException(name + " is outside its supported range.");
            return result;
        }

        internal static double Seconds(Dictionary<string, object> value, string name, double fallback)
        {
            return value.ContainsKey(name) ? Number(value, name, 0, 2592000) : fallback;
        }

        internal static int Integer(Dictionary<string, object> value, string name, int min, int max, int fallback)
        {
            if (!value.ContainsKey(name)) return fallback;
            double number = Number(value, name, min, max);
            if (number != Math.Truncate(number)) throw new ArgumentException(name + " must be an integer.");
            return (int)number;
        }

        internal static void CheckPreviewFiles(Dictionary<string, object> parameters)
        {
            if (!parameters.ContainsKey("file_guards")) return;
            foreach (object raw in Array(parameters, "file_guards", 64 * 256))
            {
                var guard = Object(raw, "file_guard");
                Keys(guard, "path", "bytes", "modified_ns");
                var file = new FileInfo(AbsolutePath(String(guard, "path")));
                var culture = System.Globalization.CultureInfo.InvariantCulture;
                if (!file.Exists || file.Length.ToString(culture) != String(guard, "bytes") ||
                    ((file.LastWriteTimeUtc.Ticks - 621355968000000000L) * 100L).ToString(culture) != String(guard, "modified_ns"))
                    throw new ArgumentException("Preview media changed or disappeared: " + file.FullName + ". Nothing was changed. Inspect the files and preview again.");
            }
        }

        internal static object[] Array(Dictionary<string, object> value, string name, int max)
        {
            object[] result = Required(value, name) as object[];
            if (result == null || result.Length == 0 || result.Length > max)
                throw new ArgumentException(name + " must be a nonempty array with at most " + max + " items.");
            return result;
        }

        internal static HashSet<int> Indices(Dictionary<string, object> value, string name, int max)
        {
            HashSet<int> result = new HashSet<int>();
            foreach (object item in Array(value, name, max))
                result.Add(Integer(new Dictionary<string, object> { { name, item } }, name, 0, 100000, -1));
            return result;
        }

        // Event IDs travel as decimal strings: JavaScript clients lose precision above 2^53.
        internal static long EventId(Dictionary<string, object> value, string name)
        {
            string text = String(value, name); long result;
            if (text.Length > 19 || !Regex.IsMatch(text, "^[0-9]+$")
                || !Int64.TryParse(text, NumberStyles.None, CultureInfo.InvariantCulture, out result))
                throw new ArgumentException(name + " must be a decimal event ID from get_project.");
            return result;
        }

        // Removes an optional string so per-action field whitelists stay unchanged.
        internal static string TakeOptional(Dictionary<string, object> value, string name)
        {
            if (!value.ContainsKey(name)) return null;
            string result = String(value, name); value.Remove(name); return result;
        }

        internal static string Fingerprint(string canonical)
        {
            using (System.Security.Cryptography.SHA256 sha = System.Security.Cryptography.SHA256.Create())
            {
                byte[] hash = sha.ComputeHash(new UTF8Encoding(false).GetBytes(canonical));
                StringBuilder text = new StringBuilder(16);
                for (int i = 0; i < 8; i++) text.Append(hash[i].ToString("x2", CultureInfo.InvariantCulture));
                return text.ToString();
            }
        }

        // Half-open intervals: an event ending exactly at `from` is outside the window.
        internal static bool Overlaps(double start, double length, double from, double to)
        {
            return start < to && start + length > from;
        }

        // Network (UNC) hosts are allowed only through CUTBRIDGE_UNC_HOSTS (comma separated); same rules as cutbridge/schemas.py.
        internal static string AbsolutePath(string path) { return AbsolutePath(path, false); }

        // trusted skips the network-path policy: only for operator settings (the mailbox home).
        internal static string AbsolutePath(string path, bool trusted)
        {
            return AbsolutePath(path, trusted, Environment.GetEnvironmentVariable("CUTBRIDGE_UNC_HOSTS"));
        }

        internal static string AbsolutePath(string path, bool trusted, string uncHosts)
        {
            if (System.String.IsNullOrWhiteSpace(path)) throw new ArgumentException("An absolute Windows file path is required.");
            // Decided on the string alone: Windows contacts a remote host as soon as it resolves a UNC path.
            if (!trusted) CheckPathText(path, uncHosts);
            if (!Regex.IsMatch(path.Replace('/', '\\'), @"^(?:[A-Za-z]:\\|\\\\[^\\]+\\[^\\]+\\)"))
                throw new ArgumentException("An absolute Windows file path is required.");
            return Path.GetFullPath(path);
        }

        internal static void CheckPathText(string path, string uncHosts)
        {
            string text = path.Replace('/', '\\');
            if (text.StartsWith(@"\\?\", StringComparison.Ordinal) || text.StartsWith(@"\\.\", StringComparison.Ordinal))
                throw new ArgumentException(@"Device and extended-length paths (\\?\ and \\.\) are not accepted. Use a drive-letter path such as D:\Media\clip.mp4.");
            if (!text.StartsWith(@"\\", StringComparison.Ordinal)) return;
            List<string> parts = new List<string>();
            foreach (string part in text.Substring(2).Split('\\')) if (part.Length > 0) parts.Add(part);
            string host = parts.Count > 0 ? parts[0] : "";
            string lowered = text.ToLowerInvariant();
            if (host.Length == 0 || parts.Count < 2 || host.IndexOf('@') >= 0 || lowered.Contains("davwwwroot") || lowered.Contains("@ssl"))
                throw new ArgumentException(@"Network paths need \\host\share, without WebDAV or port syntax.");
            bool allowed = false;
            if (uncHosts != null)
                foreach (string name in uncHosts.Split(','))
                    if (name.Trim().Length > 0 && name.Trim().Equals(host, StringComparison.OrdinalIgnoreCase)) allowed = true;
            if (!allowed)
                throw new ArgumentException("Network (UNC) paths are refused unless the host is listed in CUTBRIDGE_UNC_HOSTS (host: " + host + ").");
        }

        internal static DateTime Expiry(Dictionary<string, object> request, string id)
        {
            Keys(request, "id", "created_utc", "expires_utc", "action", "params");
            if (!IdPattern.IsMatch(id) || String(request, "id") != id)
                throw new ArgumentException("Request ID does not match its filename.");
            DateTime created = UtcTime(String(request, "created_utc"));
            DateTime expires = UtcTime(String(request, "expires_utc"));
            if (created >= expires) throw new ArgumentException("expires_utc must follow created_utc.");
            EnsureFresh(expires);
            return expires;
        }

        internal static DateTime UtcTime(string value)
        {
            DateTimeOffset result;
            if (!value.EndsWith("Z", StringComparison.Ordinal)
                || !DateTimeOffset.TryParse(value, CultureInfo.InvariantCulture, DateTimeStyles.None, out result))
                throw new ArgumentException("Timestamps must use ISO 8601 UTC with a Z suffix.");
            return result.UtcDateTime;
        }

        // expires_utc bounds the wait in the queue (120 s from the client). Once the request is claimed, execution
        // gets its own budget measured from the claim, never shorter than expires_utc, so slow media opens do not
        // fail as "expired" half way. EnsureFresh(deadline) then guards the start of each step.
        internal const double ExecutionBudgetSeconds = 600;

        internal static DateTime ExecutionDeadline(DateTime claimedUtc, DateTime expires)
        {
            DateTime budget = claimedUtc.AddSeconds(ExecutionBudgetSeconds);
            return budget > expires ? budget : expires;
        }

        internal static void EnsureFresh(DateTime expires)
        {
            if (DateTime.UtcNow >= expires) throw new ArgumentException("Request expired before execution; no timeline action was started.");
        }

        internal static void Fades(double duration, double fadeIn, double fadeOut)
        {
            if (duration <= 0 || fadeIn < 0 || fadeOut < 0 || fadeIn > duration || fadeOut > duration)
                throw new ArgumentException("Duration must be positive; fades must be between zero and duration.");
        }

        internal static Dictionary<string, object> Reply(string id, string state, object result, string error)
        {
            return new Dictionary<string, object> { { "id", id }, { "state", state }, { "result", result ?? new object() }, { "error", error } };
        }
    }
}
