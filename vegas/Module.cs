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
                try { Exception cause = error.InnerException ?? error; window = null; MessageBox.Show(vegas.MainWindow, "CutBridge could not open: " + cause.Message, "CutBridge", MessageBoxButtons.OK, MessageBoxIcon.Warning); }
                catch (Exception) { }
            }
        }

        public static void Start(Vegas vegas)
        {
            if (window == null || window.IsDisposed)
            {
                window = new BridgeWindow(vegas);
                window.Show(vegas.MainWindow);
                window.StartBridge();
            }
            else { window.Show(); window.Activate(); }
        }
    }

}
