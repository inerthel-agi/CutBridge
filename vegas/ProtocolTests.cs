using System;
using System.Collections.Generic;
using System.IO;
using System.Text;

namespace CutBridge.VegasConnector
{
    // Compile this file with Protocol.cs as a standalone offline test executable.
    internal static class ProtocolTests
    {
        private static int checks;
        private static void Assert(bool value, string message)
        {
            checks++; if (!value) throw new Exception(message);
        }
        private static void Reject(Action action, string message)
        {
            try { action(); } catch (ArgumentException) { checks++; return; }
            throw new Exception("Expected rejection: " + message);
        }
        private static Dictionary<string, object> Value(string key, object value)
        {
            return new Dictionary<string, object> { { key, value } };
        }
        internal static int Main()
        {
            try
            {
                Reject(delegate { Protocol.Number(Value("n", true), "n", 0, 10); }, "boolean number");
                Reject(delegate { Protocol.Number(Value("n", "2"), "n", 0, 10); }, "string number");
                Reject(delegate { Protocol.Number(Value("n", Double.NaN), "n", 0, 10); }, "NaN");
                Reject(delegate { Protocol.Number(Value("n", Double.PositiveInfinity), "n", 0, 10); }, "Infinity");
                Reject(delegate { Protocol.Integer(Value("n", 1.5), "n", 0, 31, 0); }, "fractional index");
                Reject(delegate { Protocol.Integer(Value("n", 32), "n", 0, 31, 0); }, "track limit");
                Reject(delegate { Protocol.Boolean(Value("b", 1), "b", false); }, "numeric boolean");
                Reject(delegate { Protocol.Keys(Value("unexpected", 1), "allowed"); }, "unknown field");
                Reject(delegate { Protocol.AbsolutePath("C:relative.mp4"); }, "drive-relative path");
                Reject(delegate { Protocol.AbsolutePath("\\root-relative.mp4"); }, "root-relative path");
                Reject(delegate { Protocol.AbsolutePath("relative.mp4"); }, "relative path");
                Assert(Protocol.AbsolutePath("C:\\Media\\clip.mp4") == "C:\\Media\\clip.mp4", "absolute drive path");
                // SEC-03 (simulated, string-level): network and device paths are refused before any file access.
                Reject(delegate { Protocol.AbsolutePath(@"\\server\share\clip.mp4", false, null); }, "UNC refused without an allowed host");
                Reject(delegate { Protocol.AbsolutePath(@"\\server\share\clip.mp4", false, "other,nas"); }, "UNC host not in the list");
                Reject(delegate { Protocol.AbsolutePath("//server/share/clip.mp4", false, null); }, "forward-slash UNC refused");
                Assert(Protocol.AbsolutePath(@"\\server\share\clip.mp4", false, "nas, SERVER") == @"\\server\share\clip.mp4", "UNC accepted for an allowed host (case-insensitive)");
                Assert(Protocol.AbsolutePath("//server/share/clip.mp4", false, "server") == @"\\server\share\clip.mp4", "forward-slash UNC accepted for an allowed host");
                foreach (string device in new string[] { @"\\?\C:\x.mp4", @"\\?\UNC\server\share\x.mp4", @"\\.\pipe\x", "//?/C:/x.mp4", "//./pipe/x" })
                {
                    string shape = device;
                    Reject(delegate { Protocol.AbsolutePath(shape, false, "server,?,.,UNC"); }, "device path never allowed: " + shape);
                }
                foreach (string odd in new string[] { @"\\server@8080\share\x.mp4", @"\\server@SSL\share\x.mp4", @"\\server\DavWWWRoot\x.mp4", @"\\server\share", @"\\server", @"\\\share\x.mp4" })
                {
                    string shape = odd;
                    Reject(delegate { Protocol.AbsolutePath(shape, false, "server,server@8080,server@SSL"); }, "WebDAV/port/incomplete UNC refused even if listed: " + shape);
                }
                Assert(Protocol.AbsolutePath("C:/Media/clip.mp4", false, null) == @"C:\Media\clip.mp4", "drive path with forward slashes accepted");
                string priorUnc = Environment.GetEnvironmentVariable("CUTBRIDGE_UNC_HOSTS");
                try
                {
                    Environment.SetEnvironmentVariable("CUTBRIDGE_UNC_HOSTS", null);
                    Reject(delegate { Protocol.AbsolutePath(@"\\server\share\clip.mp4"); }, "environment unset: UNC refused");
                    Environment.SetEnvironmentVariable("CUTBRIDGE_UNC_HOSTS", "server");
                    Assert(Protocol.AbsolutePath(@"\\server\share\clip.mp4") == @"\\server\share\clip.mp4", "environment variable allows its host");
                    Reject(delegate { Protocol.AbsolutePath(@"\\other\share\clip.mp4"); }, "environment variable allows only its hosts");
                }
                finally { Environment.SetEnvironmentVariable("CUTBRIDGE_UNC_HOSTS", priorUnc); }
                // REL-05 (simulated): a value that does not fit 1 MiB raises the dedicated exception, in characters or in UTF-8 bytes.
                bool oversize = false;
                try { Protocol.Encode(Value("big", new string('x', 2 * Protocol.MaxJsonBytes))); } catch (Protocol.OversizeException) { oversize = true; }
                Assert(oversize, "2 MiB result raises OversizeException");
                oversize = false;
                try { Protocol.Encode(Value("big", new string('\u00e9', 600000))); } catch (Protocol.OversizeException) { oversize = true; }
                Assert(oversize, "result within the character limit but over 1 MiB of UTF-8 raises OversizeException");
                Assert(Protocol.Encode(Value("ok", "x")).Length < 20, "small value encodes");
                // PROTO-12: the execution budget starts at the claim and is never shorter than expires_utc.
                DateTime claim = DateTime.UtcNow;
                Assert(Protocol.ExecutionDeadline(claim, claim.AddSeconds(120)) >= claim.AddSeconds(Protocol.ExecutionBudgetSeconds), "execution budget outlasts the 120 s queue expiry");
                Assert(Protocol.ExecutionDeadline(claim, claim.AddHours(2)) == claim.AddHours(2), "a longer requested expiry is kept");
                Assert(Protocol.IsRequestFile("0123456789abcdef0123456789abcdef.json"), "valid request filename");
                Assert(Protocol.IsRequestFile("0123456789abcdef0123456789abcdef.JSON"), "case-insensitive JSON extension");
                Assert(!Protocol.IsRequestFile("0123456789abcdef0123456789abcdef.json.tmp"), "temporary sibling excluded");
                Assert(!Protocol.IsRequestFile("cutbridge-probe.txt"), "diagnostic marker excluded");
                Assert(!Protocol.IsRequestFile("invalid.json"), "invalid request id excluded");
                Reject(delegate { Protocol.Fades(0, 0, 0); }, "zero duration");
                Reject(delegate { Protocol.Fades(1, 1.1, 0); }, "excess fade");
                Reject(delegate { Protocol.Fades(1, 0, -1); }, "negative fade");
                Protocol.Fades(2, 1, 1); checks++;
                string print = Protocol.Fingerprint("1920x1080@30|T0v1|7,0,10;");
                Assert(print.Length == 16 && print == Protocol.Fingerprint("1920x1080@30|T0v1|7,0,10;"), "fingerprint is stable and compact");
                Assert(print != Protocol.Fingerprint("1920x1080@30|T0v1|7,0,11;"), "fingerprint changes with event timing");
                Assert(Protocol.Overlaps(5, 2, 6, 10) && Protocol.Overlaps(5, 2, 0, 5.5), "partial overlaps included");
                Assert(!Protocol.Overlaps(5, 2, 7, 10) && !Protocol.Overlaps(5, 2, 0, 5), "touching edges excluded");
                Assert(Protocol.Overlaps(0, 100, 10, 20), "window inside a long event included");
                Assert(Protocol.EventId(Value("event_id", "9007199254740993"), "event_id") == 9007199254740993L, "event ID beyond 2^53 kept exact");
                Reject(delegate { Protocol.EventId(Value("event_id", 12), "event_id"); }, "numeric event ID");
                Reject(delegate { Protocol.EventId(Value("event_id", "-1"), "event_id"); }, "negative event ID");
                Reject(delegate { Protocol.EventId(Value("event_id", "99999999999999999999"), "event_id"); }, "event ID overflow");
                Dictionary<string, object> optional = new Dictionary<string, object> { { "project_token", "abc" }, { "keep", 1 } };
                Assert(Protocol.TakeOptional(optional, "project_token") == "abc" && !optional.ContainsKey("project_token") && optional.ContainsKey("keep"), "optional guard field removed");
                Assert(Protocol.TakeOptional(optional, "expected_revision") == null, "absent guard field ignored");
                Assert(Protocol.Indices(Value("t", new object[] { 3, 1, 3 }), "t", 256).Count == 2, "track filter deduplicated");
                Reject(delegate { Protocol.Indices(Value("t", new object[] { -1 }), "t", 256); }, "negative track filter");
                Reject(delegate { Protocol.UtcTime("2026-10-03T10:00:00"); }, "missing UTC suffix");
                Reject(delegate { Protocol.EnsureFresh(DateTime.UtcNow.AddSeconds(-1)); }, "expired request");
                string id = "0123456789abcdef0123456789abcdef";
                Dictionary<string, object> request = new Dictionary<string, object>
                {
                    { "id", id }, { "created_utc", DateTime.UtcNow.ToString("o") },
                    { "expires_utc", DateTime.UtcNow.AddMinutes(1).ToString("o") }, { "action", "get_project" }, { "params", new Dictionary<string, object>() }
                };
                Assert(Protocol.Expiry(request, id) > DateTime.UtcNow, "fresh request");
                Reject(delegate { Protocol.Expiry(request, "1123456789abcdef0123456789abcdef"); }, "mismatched id");
                request["expires_utc"] = DateTime.UtcNow.AddMinutes(-1).ToString("o");
                Reject(delegate { Protocol.Expiry(request, id); }, "invalid timestamp order");
                string directory = Path.Combine(Path.GetTempPath(), "CutBridge-tests-" + Guid.NewGuid().ToString("N"));
                Directory.CreateDirectory(directory);
                try
                {
                    string clip = Path.Combine(directory, "guard.mp4");
                    File.WriteAllBytes(clip, new byte[] { 1 });
                    var stamp = new FileInfo(clip);
                    var guard = Value("path", clip);
                    guard["bytes"] = "1";
                    guard["modified_ns"] = ((stamp.LastWriteTimeUtc.Ticks - 621355968000000000L) * 100L).ToString();
                    var guarded = Value("file_guards", new object[] { guard });
                    Protocol.CheckPreviewFiles(guarded);
                    File.SetLastWriteTimeUtc(clip, stamp.LastWriteTimeUtc.AddSeconds(-5));
                    Reject(delegate { Protocol.CheckPreviewFiles(guarded); }, "preview file changed while queued");
                    File.WriteAllBytes(clip, new byte[] { 1, 2 });
                    File.SetLastWriteTimeUtc(clip, stamp.LastWriteTimeUtc);
                    Reject(delegate { Protocol.CheckPreviewFiles(guarded); }, "preview file grew while queued");
                    File.Delete(clip);
                    Reject(delegate { Protocol.CheckPreviewFiles(guarded); }, "preview file vanished while queued");
                    Assert(Protocol.ResolveHome("C:\\Bridge\\Explicit", directory) == "C:\\Bridge\\Explicit", "explicit override bypasses missing sidecar");
                    Reject(delegate { Protocol.ResolveHome("relative", directory); }, "relative override rejected without fallback");
                    bool missingHome = false;
                    try { Protocol.ResolveHome(null, directory); }
                    catch (FileNotFoundException error) { missingHome = error.Message.Contains("Install-Vegas.ps1"); }
                    Assert(missingHome, "missing sidecar gives installation instruction");
                    string extensions = Path.Combine(directory, "Vegas Application Extensions");
                    Directory.CreateDirectory(extensions);
                    string sidecar = Path.Combine(extensions, "CutBridge.home");
                    File.WriteAllText(sidecar, "C:\\Bridge\\Shared\r\n", new UTF8Encoding(false));
                    Assert(Protocol.ResolveHome(null, directory) == "C:\\Bridge\\Shared", "UTF8 sidecar sets shared home");
                    Assert(Protocol.ResolveHome("  ", directory) == "C:\\Bridge\\Shared", "blank override uses sidecar");
                    Assert(Protocol.ResolveHome("D:\\Override", directory) == "D:\\Override", "explicit override wins over sidecar");
                    File.WriteAllText(sidecar, "relative", new UTF8Encoding(false));
                    Reject(delegate { Protocol.ResolveHome(null, directory); }, "relative sidecar rejected");
                    File.WriteAllText(sidecar, "", new UTF8Encoding(false));
                    Reject(delegate { Protocol.ResolveHome(null, directory); }, "empty sidecar rejected");
                    Assert(Protocol.ResolveHome(@"\\nas\share\bridge", directory) == @"\\nas\share\bridge", "operator home may be a network share (trusted setting)");
                    Assert(Protocol.SidecarHome(directory) == "", "sidecar text readable (empty here)");
                    Assert(Protocol.SidecarHome(Path.Combine(directory, "nowhere")) == null, "missing sidecar reads as null");
                    // C7: a sidecar naming ...\work\bridge without a sibling cutbridge folder is flagged.
                    string fakeRepo = Path.Combine(directory, "repo"), fakeBridge = Path.Combine(fakeRepo, "work", "bridge");
                    Directory.CreateDirectory(fakeBridge);
                    Assert(Protocol.SidecarHomeProblem(fakeBridge, Directory.Exists) != null && Protocol.SidecarHomeProblem(fakeBridge, Directory.Exists).Contains("Install-Vegas.ps1"),
                        "work\\bridge sidecar without sibling cutbridge folder is refused");
                    Directory.CreateDirectory(Path.Combine(fakeRepo, "cutbridge"));
                    Assert(Protocol.SidecarHomeProblem(fakeBridge, Directory.Exists) == null, "work\\bridge sidecar with sibling cutbridge folder passes");
                    Assert(Protocol.SidecarHomeProblem(directory, Directory.Exists) == null, "custom non-work\\bridge folder passes");
                    Assert(Protocol.SidecarHomeProblem(Path.Combine(directory, "missing-dir"), Directory.Exists).Contains("not found"), "missing sidecar folder refused");
                    string path = Path.Combine(directory, id + ".json");
                    Protocol.WriteAtomic(path, Protocol.Reply(id, "running", null, null));
                    Assert(Protocol.ResponseState(path) == "running", "state read from the file prefix");
                    File.WriteAllText(path, "{\"state\":\"failed\",\"id\":\"" + id + "\"}", new UTF8Encoding(false));
                    Assert(Protocol.ResponseState(path) == "failed", "unexpected key order falls back to a full parse");
                    bool broken = false;
                    File.WriteAllText(path, "{broken", new UTF8Encoding(false));
                    try { Protocol.ResponseState(path); } catch (ArgumentException) { broken = true; } catch (InvalidOperationException) { broken = true; }
                    Assert(broken, "unreadable reply raises, so callers treat it as not terminal");
                    Protocol.WriteAdvisory(path, Protocol.Reply(id, "running", null, null));
                    Assert(Protocol.String(Protocol.ReadObject(path), "state") == "running" && Directory.GetFiles(directory, "*.tmp").Length == 0, "advisory write replaces the file and leaves no temporary");
                    Protocol.WriteAtomic(path, Protocol.Reply(id, "running", null, null));
                    Assert(Protocol.String(Protocol.ReadObject(path), "state") == "running", "running write");
                    Protocol.WriteAtomic(path, Protocol.Reply(id, "completed", Value("ok", true), null));
                    Assert(Protocol.String(Protocol.ReadObject(path), "state") == "completed", "atomic replacement");
                    byte[] bytes = File.ReadAllBytes(path);
                    Assert(bytes[0] == (byte)'{', "UTF-8 has no BOM");
                    Assert(Directory.GetFiles(directory).Length == 1, "temporary files cleaned");
                    // A reader without delete sharing (Python open on Windows) must delay, not fail, a replacement.
                    FileStream reader = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read | FileShare.Write);
                    System.Threading.Thread release = new System.Threading.Thread(delegate () { System.Threading.Thread.Sleep(150); reader.Dispose(); });
                    release.Start();
                    Protocol.WriteAtomic(path, Protocol.Reply(id, "failed", null, "after contention"));
                    release.Join();
                    Assert(Protocol.String(Protocol.ReadObject(path), "error") == "after contention", "replacement retried past a transient reader");
                    // A delete that collides with a reader is retried, and a lasting hold never throws.
                    string doomed = Path.Combine(directory, "doomed.json");
                    File.WriteAllText(doomed, "x");
                    FileStream holder = new FileStream(doomed, FileMode.Open, FileAccess.Read, FileShare.Read | FileShare.Write);
                    System.Threading.Thread freeing = new System.Threading.Thread(delegate () { System.Threading.Thread.Sleep(150); holder.Dispose(); });
                    freeing.Start();
                    Assert(Protocol.DeleteQuietly(doomed) && !File.Exists(doomed), "delete retried past a transient reader");
                    freeing.Join();
                    File.WriteAllText(doomed, "x");
                    using (new FileStream(doomed, FileMode.Open, FileAccess.Read, FileShare.Read | FileShare.Write))
                        Assert(!Protocol.DeleteQuietly(doomed) && File.Exists(doomed), "lasting hold reported, not thrown");
                    File.Delete(doomed);
                    File.WriteAllText(path, new string('x', Protocol.MaxJsonBytes + 1), new UTF8Encoding(false));
                    Reject(delegate { Protocol.ReadObject(path); }, "oversized request");
                }
                finally { Directory.Delete(directory, true); }
                // REL-15/REL-16: only the VEGAS main window with a "<N>%" title counts as render progress.
                string[][] windows = new string[][]
                {
                    new string[] { "Vegas.Class1", "39% - lot3-test.veg - VEGAS Pro 23.0", "39", "render" },
                    new string[] { "Vegas.Class.Main", "100% - x - VEGAS Pro 23.0", "100", "render" },
                    new string[] { "Vegas.Class1", "5 % - projet été.veg - VEGAS Pro 23.0", "5", "render" },
                    new string[] { "Vegas.Class1", "12% - プロジェクト.veg - VEGAS Pro 23.0", "12", "render" },
                    new string[] { "Vegas.Class1", "0% (2 of 108) - Opening project", "0", "loading" },
                    new string[] { "Vegas.Class1", "42% - Building peaks - VEGAS Pro 23.0", "42", "loading" },
                    new string[] { "Vegas.Class1", "15% - Building peak files", "15", "loading" },
                    new string[] { "Vegas.Class1", "0% - Opening project - VEGAS Pro 23.0", "0", "loading" },
                    new string[] { "Vegas.Class1", "37% - opening-scene.veg - VEGAS Pro 23.0", "37", "render" },
                    new string[] { "Vegas.Class1", "37% - building-montage.veg - VEGAS Pro 23.0", "37", "render" },
                    new string[] { "Vegas.Class1", "lot3-test.veg - VEGAS Pro 23.0", null, null },
                    new string[] { "Vegas.Class1", "Preferences", null, null },
                    new string[] { "#32770", "Preferences", null, null },
                    new string[] { "#32770", "39% - lot3-test.veg - VEGAS Pro 23.0", null, null },
                    new string[] { "#32770", "Render As", null, null },
                    new string[] { "WindowsForms10.Window", "CutBridge", null, null },
                    new string[] { "Vegas.Class1", "CutBridge 39% - x", null, null },
                    new string[] { "Vegas.Class1", "", null, null },
                    new string[] { null, "39% - x - VEGAS", null, null }
                };
                foreach (string[] row in windows)
                {
                    double percent; bool loading;
                    bool accepted = Protocol.IsMainWindowProgress(row[0], row[1], out percent, out loading);
                    Assert(accepted == (row[2] != null), "main-window rule: " + row[0] + " / " + row[1]);
                    if (accepted) Assert(percent == Double.Parse(row[2], System.Globalization.CultureInfo.InvariantCulture) && loading == (row[3] == "loading"), "main-window percent/kind: " + row[1]);
                }
                // Check 8 (2026-12-06): which windows count as a dialog blocking VEGAS. Columns: class, title, enabled, main enabled, expected.
                string wpf = "HwndWrapper[VEGAS Domain;;e777fd68-b682-48c0-acdf-85356ca19e4f]";
                object[][] dialogs = new object[][]
                {
                    new object[] { "#32770", "Open", true, false, true },
                    new object[] { "#32770", "Preferences", true, true, true },
                    new object[] { "#32770", "", true, true, true },
                    new object[] { wpf, "Missing Media", true, false, true },
                    new object[] { wpf, "Missing Media", true, true, false },          // main window not blocked: a plain WPF window
                    new object[] { wpf, "Missing Media", false, false, false },        // itself blocked by another dialog
                    new object[] { wpf, "Writing MP4 File: 36%", true, false, false }, // render progress
                    new object[] { wpf, "Writing MP4 File: 100 %", true, false, false },
                    new object[] { wpf, "", true, false, false },                      // WPF popup
                    new object[] { "WindowsForms10.Window.8.app.0.c940ee_r173_ad2", "CutBridge", true, false, false },
                    new object[] { "Vegas.Class.Frame", "Untitled - VEGAS Pro 23.0", true, false, false },
                    new object[] { null, "Missing Media", true, false, false }
                };
                foreach (object[] row in dialogs)
                    Assert(Protocol.IsModalDialogWindow((string)row[0], (string)row[1], (bool)row[2], (bool)row[3]) == (bool)row[4], "dialog rule: " + row[0] + " / " + row[1] + " / " + row[2] + " / " + row[3]);
                // The one-use file Start-Vegas.ps1 leaves: honoured once, only while recent, and always removed.
                string openHome = Path.Combine(Path.GetTempPath(), "cutbridge-open-" + Guid.NewGuid().ToString("N"));
                Directory.CreateDirectory(openHome);
                try
                {
                    string openAsk = Path.Combine(openHome, Protocol.OpenRequest); DateTime openNow = DateTime.UtcNow;
                    Assert(!Protocol.TakeOpenRequest(openHome, openNow), "no request: the panel does not open by itself");
                    File.WriteAllText(openAsk, "");
                    Assert(Protocol.TakeOpenRequest(openHome, openNow) && !File.Exists(openAsk), "a recent request opens the panel and is consumed");
                    Assert(!Protocol.TakeOpenRequest(openHome, openNow), "a request opens the panel once");
                    File.WriteAllText(openAsk, ""); File.SetLastWriteTimeUtc(openAsk, openNow.AddMinutes(-6));
                    Assert(!Protocol.TakeOpenRequest(openHome, openNow) && !File.Exists(openAsk), "an old request is removed without opening the panel");
                }
                finally { Directory.Delete(openHome, true); }
                Console.WriteLine("PASS: " + checks + " protocol checks."); return 0;
            }
            catch (Exception error) { Console.Error.WriteLine(error); return 1; }
        }
    }
}
