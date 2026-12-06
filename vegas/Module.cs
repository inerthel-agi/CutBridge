using System;
using System.Collections;
using System.Drawing;
using System.Windows.Forms;
using ScriptPortal.Vegas;

namespace CutBridge.VegasConnector
{
    public sealed class Module : ICustomCommandModule
    {
        private Vegas vegas;
        private static BridgeWindow window;
        private readonly CustomCommand command = new CustomCommand(CommandCategory.Tools, "CutBridge");

        public void InitializeModule(Vegas host)
        {
            vegas = host;
            command.DisplayName = "CutBridge";
            command.Invoked += Open;
        }

        public ICollection GetCustomCommands() { return new CustomCommand[] { command }; }

        private void Open(object sender, EventArgs args)
        {
            // Exception boundary for the VEGAS command handler: report instead of letting it reach VEGAS.
            try { Start(vegas); }
            catch (Exception error)
            {
                try { Exception cause = error.InnerException ?? error; MessageBox.Show(vegas.MainWindow, "CutBridge could not open: " + cause.Message, "CutBridge", MessageBoxButtons.OK, MessageBoxIcon.Warning); }
                catch (Exception) { }
            }
        }

        public static void Start(Vegas vegas)
        {
            OutputRules.OpenPanel(
                ref window,
                delegate(BridgeWindow w) { return w.IsDisposed; },
                delegate { return new BridgeWindow(vegas); },
                delegate(BridgeWindow w) { w.Show(vegas.MainWindow); w.StartBridge(); },
                delegate(BridgeWindow w) { w.Show(); w.Activate(); },
                delegate(BridgeWindow w) { w.Dispose(); });
        }
    }

}
