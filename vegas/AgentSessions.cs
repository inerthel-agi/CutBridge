using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Text;

namespace CutBridge.VegasConnector
{
    internal sealed class AgentSession
    {
        internal string Id, Client, RawClient, Version, Model, ModelSource, State, LastTool, Activity, Detail;
        internal bool Online;
        internal DateTime Updated, ActivityUtc;
        internal int Count = 1;
    }

    internal static class AgentSessions
    {
        internal static List<AgentSession> Group(List<AgentSession> sessions)
        {
            Dictionary<string, AgentSession> groups = new Dictionary<string, AgentSession>(StringComparer.Ordinal);
            foreach (AgentSession item in sessions)
            {
                string key = item.Client + "\n" + item.Model + "\n" + item.ModelSource + "\n" + item.State + "\n" + item.Version;
                AgentSession group;
                if (groups.TryGetValue(key, out group))
                {
                    group.Count++;
                    if (item.ActivityUtc > group.ActivityUtc)
                    {
                        group.ActivityUtc = item.ActivityUtc; group.Activity = item.Activity;
                        group.LastTool = item.LastTool; group.Detail = item.Detail;
                    }
                }
                else
                {
                    // Read() is newest-first. Keep that representative's activity.
                    group = new AgentSession { Id = key, Client = item.Client, RawClient = item.RawClient, Version = item.Version,
                        Model = item.Model, ModelSource = item.ModelSource, State = item.State, LastTool = item.LastTool,
                        Activity = item.Activity, ActivityUtc = item.ActivityUtc, Detail = item.Detail, Online = item.Online, Updated = item.Updated };
                    groups.Add(key, group);
                }
            }
            List<AgentSession> rows = new List<AgentSession>(groups.Values);
            rows.Sort(delegate(AgentSession a, AgentSession b) {
                int active = b.Online.CompareTo(a.Online);
                return active == 0 ? StringComparer.Ordinal.Compare(a.Id, b.Id) : active;
            });
            return rows;
        }

        internal static string ClientName(string raw, string title)
        {
            string key = raw.ToLowerInvariant().Replace("-", "").Replace("_", "").Replace(" ", "");
            if (key.Contains("claudecode")) return "Claude Code";
            if (key.Contains("claudedesktop")) return "Claude Desktop";
            if (key.Contains("claude")) return "Claude";
            if (key.Contains("antigravity")) return "Google Antigravity";
            if (key.Contains("gemini")) return key.Contains("geminicli") ? "Gemini CLI" : "Gemini";
            if (key.Contains("codex")) return key.Contains("codexcli") ? "Codex CLI" : "Codex";
            return title.Length > 0 ? title : (raw.Length > 0 ? raw : "Unknown MCP client");
        }

        // Drive the brand mark from the MCP initialize client_name only, never an agent-declared client_label.
        internal static string BrandMark(AgentSession session)
        {
            return SvgIcons.For(session == null ? null : session.RawClient);
        }

        private static string Text(Dictionary<string, object> data, string key)
        {
            object raw;
            string value = data.TryGetValue(key, out raw) ? raw as string : null;
            if (value == null) return "";
            value = value.Replace('\r', ' ').Replace('\n', ' ').Replace('\t', ' ');
            if (value.Length <= 160) return value;
            int cut = 160;
            if (Char.IsHighSurrogate(value[cut - 1]) && Char.IsLowSurrogate(value[cut])) cut--;
            return value.Substring(0, cut);
        }

        private static DateTime ParseDate(string value)
        {
            DateTime parsed;
            if (!DateTime.TryParse(value, CultureInfo.InvariantCulture, DateTimeStyles.AdjustToUniversal | DateTimeStyles.AssumeUniversal, out parsed))
                throw new ArgumentException("Invalid session timestamp.");
            return parsed;
        }

        internal static AgentSession Parse(Dictionary<string, object> data, string filename, DateTime now)
        {
            string id = Text(data, "id");
            if (!Protocol.IdPattern.IsMatch(id) || Path.GetFileNameWithoutExtension(filename) != id)
                throw new ArgumentException("Invalid session identity.");
            DateTime updated = ParseDate(Text(data, "updated_utc"));
            double age = (now - updated).TotalSeconds;
            string state = Text(data, "state");
            if (state != "connected" && state != "initializing" && state != "disconnected")
                throw new ArgumentException("Invalid session state.");
            string raw = Text(data, "client_name");
            string title = Text(data, "client_title");
            string declared = Text(data, "client_label");
            string model = Text(data, "model");
            string source = Text(data, "model_source");
            bool fresh = age >= -2 && age <= 15;
            bool online = fresh && state == "connected";
            string sourceLabel = source == "configured" ? "Configured" : (source == "agent_reported" ? "Declared by agent" : "Not reported");
            if (sourceLabel == "Not reported") model = "";
            return new AgentSession
            {
                Id = id, RawClient = raw, Client = declared.Length > 0 ? declared + " (declared)" : ClientName(raw, title),
                Version = Text(data, "client_version"), Model = model.Length > 0 ? model : "Not reported",
                ModelSource = model.Length > 0 ? sourceLabel : "Not reported", Updated = updated, Online = online,
                State = online ? "Session open" : (state == "disconnected" ? "Disconnected" : (fresh ? "Connecting" : "No heartbeat")),
                LastTool = Text(data, "last_tool"), ActivityUtc = ParseDate(Text(data, "last_activity_utc")), Activity = ParseDate(Text(data, "last_activity_utc")).ToLocalTime().ToString("HH:mm:ss"),
                Detail = "MCP client: " + raw + "\nModel: " + (model.Length > 0 ? model : "Not reported") + "\nSource: " + sourceLabel + "\nClient names, marks and model labels are self-declared, not verified identity.\nReported: " + Text(data, "model_reported_utc") + "\nSession: " + id
            };
        }

        internal static List<AgentSession> Read(string home, DateTime now)
        {
            List<AgentSession> result = new List<AgentSession>();
            string directory = Path.Combine(home, "sessions");
            if (!Directory.Exists(directory)) return result;
            try
            {
                int inspected = 0;
                // Bound memory and prefer recent connections in a long-lived mailbox.
                FileInfo[] files = new DirectoryInfo(directory).GetFiles();
                Array.Sort(files, delegate(FileInfo a, FileInfo b) { return b.LastWriteTimeUtc.CompareTo(a.LastWriteTimeUtc); });
                foreach (FileInfo file in files)
                {
                    // Newest first: once a file is older than the display window, every later one is too.
                    if ((now - file.LastWriteTimeUtc).TotalSeconds > 125) break;
                    if (!Protocol.IsRequestFile(file.FullName) || file.Length > 16384) continue;
                    if (++inspected > 256) break;
                    try
                    {
                        AgentSession session = Parse(Protocol.ReadObject(file.FullName), file.FullName, now);
                        if ((now - session.Updated).TotalSeconds <= 120 && (now - session.Updated).TotalSeconds >= -2)
                            result.Add(session);
                    }
                    catch (IOException) { }
                    catch (ArgumentException) { }
                    catch (UnauthorizedAccessException) { }
                    catch (InvalidOperationException) { }
                    if (result.Count >= 64) break;
                }
            }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
            result.Sort(delegate(AgentSession a, AgentSession b)
            {
                int active = b.Online.CompareTo(a.Online);
                return active == 0 ? b.Updated.CompareTo(a.Updated) : active;
            });
            return result;
        }
    }
}
