using System;
using System.Collections.Generic;
using System.IO;

namespace CutBridge.VegasConnector
{
    internal static class AgentSessionsTests
    {
        private static int checks;
        private static void Check(bool value, string message)
        {
            checks++; if (!value) throw new Exception(message);
        }

        public static int Main()
        {
            string home = Path.Combine(Path.GetTempPath(), "cutbridge-sessions-" + Guid.NewGuid().ToString("N"));
            Directory.CreateDirectory(Path.Combine(home, "sessions"));
            try
            {
                DateTime now = DateTime.UtcNow;
                string id = Guid.NewGuid().ToString("N");
                string path = Path.Combine(home, "sessions", id + ".json");
                Dictionary<string, object> data = new Dictionary<string, object> {
                    { "id", id }, { "client_name", "claude-code" }, { "client_version", "test" },
                    { "updated_utc", now.ToString("o") }, { "last_activity_utc", now.ToString("o") },
                    { "state", "connected" }, { "model", "" }, { "model_source", "not_reported" }
                };
                Protocol.WriteAtomic(path, data);
                AgentSession item = AgentSessions.Read(home, now)[0];
                Check(item.Online && item.Client == "Claude Code", "Fresh initialized session must display its observed client");
                Check(item.Model == "Not reported", "Never infer a model from client identity");
                Check(!AgentSessions.Read(home, now.AddSeconds(16))[0].Online, "Heartbeat expiry must remove connected state");
                Check(AgentSessions.Read(home, now.AddSeconds(121)).Count == 0, "Old sessions must leave the display");
                data["model"] = "Example model"; data["model_source"] = "agent_reported";
                Protocol.WriteAtomic(path, data);
                item = AgentSessions.Read(home, now)[0];
                Check(item.Model == "Example model" && item.ModelSource == "Declared by agent", "Declaration provenance required");
                data["model_source"] = "verified"; Protocol.WriteAtomic(path, data);
                Check(AgentSessions.Read(home, now)[0].Model == "Not reported", "Unknown provenance cannot claim verified model");
                data["state"] = "disconnected"; Protocol.WriteAtomic(path, data);
                Check(!AgentSessions.Read(home, now)[0].Online, "Closed transport is not connected despite fresh timestamp");
                File.WriteAllText(Path.Combine(home, "sessions", Guid.NewGuid().ToString("N") + ".json"), "{broken");
                Check(AgentSessions.Read(home, now).Count == 1, "Malformed neighbor must not hide valid sessions");
                Check(AgentSessions.ClientName("antigravity", "") == "Google Antigravity", "Antigravity label");
                Check(AgentSessions.ClientName("gemini-cli", "") == "Gemini CLI", "Gemini label");
                Check(AgentSessions.ClientName("codex-cli", "") == "Codex CLI", "Codex label");
                Check(AgentSessions.ClientName("codex-mcp-client", "") == "Codex", "The word client does not identify a CLI");
                Check(AgentSessions.ClientName("gemini-mcp-client", "") == "Gemini", "Do not infer CLI from client");
                Check(AgentSessions.ClientName("claude-desktop", "") == "Claude Desktop", "Desktop label");
                Check(AgentSessions.ClientName("custom-client", "My Client") == "My Client", "Preserve unknown client title");
                AgentSession first = AgentSessions.Parse(data, path, now);
                AgentSession second = AgentSessions.Parse(data, path, now);
                List<AgentSession> grouped = AgentSessions.Group(new List<AgentSession> { first, second });
                Check(grouped.Count == 1 && grouped[0].Count == 2, "Group connections of one client app");
                Check(first.Count == 1, "Grouping must not mutate source sessions");
                second.ActivityUtc = first.ActivityUtc.AddSeconds(5); second.Activity = "newest";
                Check(AgentSessions.Group(new List<AgentSession> { first, second })[0].Activity == "newest", "Last call is independent of heartbeat ordering");
                second.Model = "Other model"; second.Version = "2";
                grouped = AgentSessions.Group(new List<AgentSession> { first, second });
                Check(grouped.Count == 1 && grouped[0].Model == "Other model" && grouped[0].Version == "2" && grouped[0].Count == 2,
                    "One row per app shows the session with the latest call, model included");
                Check(AgentSessions.Group(new List<AgentSession> { second, first })[0].Model == "Other model", "Representative does not depend on read order");
                first.Online = true; second.Online = false;
                Check(AgentSessions.Group(new List<AgentSession> { second, first })[0].Model == first.Model, "An open session stands before a closed one with a later call");
                AgentSession codex = AgentSessions.Parse(data, path, now); codex.App = AgentSessions.ClientName("codex-cli", "");
                Check(AgentSessions.Group(new List<AgentSession> { first, codex }).Count == 2, "Different client apps keep separate rows");
                Check(SvgIcons.For("Claude Code claude-code") == SvgIcons.Claude && SvgIcons.For("Claude Desktop") == SvgIcons.Claude, "Claude clients get the Claude mark");
                Check(SvgIcons.For("Codex CLI codex-cli") == SvgIcons.OpenAI && SvgIcons.For("chatgpt") == SvgIcons.OpenAI, "Codex clients get the OpenAI mark");
                Check(SvgIcons.For("Gemini CLI") == null && SvgIcons.For(null) == null, "Other clients keep the letter avatar");
                foreach (string mark in new string[] { SvgIcons.Claude, SvgIcons.OpenAI })
                {
                    System.Drawing.RectangleF bounds = SvgIcons.Parse(mark).GetBounds();
                    Check(bounds.Left >= -1F && bounds.Top >= -1F && bounds.Right <= 25F && bounds.Bottom <= 25F && bounds.Width > 18 && bounds.Height > 18,
                        "SVG mark parses inside its 24x24 box and fills it");
                }
                Check(SvgIcons.Parse("M0 0h10v10H0z").GetBounds().Width == 10, "Rectangle path: h and v relative moves");
                System.Drawing.RectangleF circle = SvgIcons.Parse("M12 2a10 10 0 1 0 0 20a10 10 0 1 0 0-20z").GetBounds();
                Check(Math.Abs(circle.Width - 20) < 0.2 && Math.Abs(circle.Height - 20) < 0.2, "Two arcs make a 20 unit circle");
                bool refused = false;
                try { SvgIcons.Parse("M0 0Y5"); } catch (ArgumentException) { refused = true; }
                Check(refused, "Unsupported path command is refused");
                bool zRefused = false; try { SvgIcons.Parse("M0 0h10v10H0Z 5 5"); } catch (ArgumentException) { zRefused = true; }
                Check(zRefused, "A number after Z is refused instead of looping");
                bool big = false; try { SvgIcons.Parse("M0 0L1e400 0"); } catch (ArgumentException) { big = true; }
                Check(big, "Out-of-range number is an ArgumentException");
                bool flags = false; try { SvgIcons.Parse("M0 0a10 10 0 100 20"); } catch (ArgumentException) { flags = true; }
                Check(flags, "Compact arc flags are refused");
                using (System.Drawing.Bitmap bmp = new System.Drawing.Bitmap(40, 40))
                using (System.Drawing.Graphics g = System.Drawing.Graphics.FromImage(bmp))
                {
                    Check(!SvgIcons.Fill(g, "M0 0h10v10H0Z 5 5", new System.Drawing.RectangleF(0, 0, 30, 30), System.Drawing.Color.White), "Fill reports failure for bad data");
                    Check(SvgIcons.Fill(g, SvgIcons.Claude, new System.Drawing.RectangleF(0, 0, 30, 30), System.Drawing.Color.White), "Fill draws a valid mark");
                }
                // REL-18: sessions are read newest first and reading stops at the first file older than the display window.
                string staleId = Guid.NewGuid().ToString("N"); string stalePath = Path.Combine(home, "sessions", staleId + ".json");
                Protocol.WriteAtomic(stalePath, new Dictionary<string, object> {
                    { "id", staleId }, { "client_name", "claude-code" }, { "client_version", "t" }, { "updated_utc", now.ToString("o") },
                    { "last_activity_utc", now.ToString("o") }, { "state", "connected" }, { "model", "" }, { "model_source", "not_reported" } });
                File.SetLastWriteTimeUtc(stalePath, now.AddMinutes(-10));
                Check(AgentSessions.Read(home, now).Count == 1, "A session file older than the display window is not read");

                // S9: 160-unit truncation must not split a UTF-16 surrogate pair.
                string emoji = "\uD83C\uDFAC"; // U+1F3AC CLAPPER BOARD (2 UTF-16 code units)
                string cutPairId = Guid.NewGuid().ToString("N");
                Dictionary<string, object> pairData = new Dictionary<string, object> {
                    { "id", cutPairId }, { "client_name", "custom-client" }, { "client_title", new string('a', 159) + emoji },
                    { "client_version", "t" }, { "updated_utc", now.ToString("o") }, { "last_activity_utc", now.ToString("o") },
                    { "state", "connected" }, { "model", new string('b', 158) + emoji + "z" }, { "model_source", "agent_reported" } };
                AgentSession pairParsed = AgentSessions.Parse(pairData, Path.Combine(home, "sessions", cutPairId + ".json"), now);
                Check(pairParsed.Client.Length == 159 && !Char.IsHighSurrogate(pairParsed.Client[pairParsed.Client.Length - 1]),
                    "S9: truncation at 160 backs off instead of leaving an unpaired high surrogate");
                Check(pairParsed.Model.Length == 160 && pairParsed.Model.EndsWith(emoji),
                    "S9: surrogate pair that fits within 160 code units is preserved intact");

                // S10: Detail notes that client names and marks are self-declared (not verified), and BrandMark ignores client_label.
                string spoofId = Guid.NewGuid().ToString("N");
                Dictionary<string, object> spoofData = new Dictionary<string, object> {
                    { "id", spoofId }, { "client_name", "custom-client" }, { "client_label", "Claude Code" },
                    { "client_version", "t" }, { "updated_utc", now.ToString("o") }, { "last_activity_utc", now.ToString("o") },
                    { "state", "connected" }, { "model", "" }, { "model_source", "not_reported" } };
                AgentSession spoofed = AgentSessions.Parse(spoofData, Path.Combine(home, "sessions", spoofId + ".json"), now);
                Check(spoofed.Client == "Claude Code (declared)", "S10: declared client label keeps its (declared) suffix");
                Check(AgentSessions.BrandMark(spoofed) == null, "S10: agent-declared client_label cannot claim another vendor's SVG mark");
                Check(spoofed.Detail.Contains("Client names, marks and model labels are self-declared"),
                    "S10: tooltip detail qualifies client names and marks as self-declared");
                Check(AgentSessions.BrandMark(first) == SvgIcons.Claude, "S10: MCP client_name still resolves its SVG mark");
                Check(AgentSessions.BrandMark(null) == null, "S10: null session yields no SVG mark");

                // S8: stray non-session or oversized files must not count toward the 256-session cap.
                string strayHome = Path.Combine(home, "stray-check");
                string strayDir = Path.Combine(strayHome, "sessions");
                Directory.CreateDirectory(strayDir);
                string realId = Guid.NewGuid().ToString("N");
                string realPath = Path.Combine(strayDir, realId + ".json");
                Protocol.WriteAtomic(realPath, new Dictionary<string, object> {
                    { "id", realId }, { "client_name", "claude-code" }, { "client_version", "t" }, { "updated_utc", now.ToString("o") },
                    { "last_activity_utc", now.ToString("o") }, { "state", "connected" }, { "model", "" }, { "model_source", "not_reported" } });
                File.SetLastWriteTimeUtc(realPath, now.AddSeconds(-5));
                for (int i = 0; i < 260; i++)
                {
                    string stray = Path.Combine(strayDir, "stray-" + i.ToString("D3") + ".tmp");
                    File.WriteAllText(stray, "not a session");
                    File.SetLastWriteTimeUtc(stray, now);
                }
                string hugeId = Guid.NewGuid().ToString("N");
                string hugePath = Path.Combine(strayDir, hugeId + ".json");
                File.WriteAllText(hugePath, new string('x', 20000));
                File.SetLastWriteTimeUtc(hugePath, now);
                List<AgentSession> readWithStrays = AgentSessions.Read(strayHome, now);
                Check(readWithStrays.Count == 1 && readWithStrays[0].Id == realId,
                    "S8: 260+ newer stray and oversized files do not hide a valid session");

                Console.WriteLine("PASS: " + checks + " agent session checks.");
                return 0;
            }
            finally { Directory.Delete(home, true); }
        }
    }
}
