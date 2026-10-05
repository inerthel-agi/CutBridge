using System;
using System.IO;
using System.Reflection;
using ScriptPortal.Vegas;

// VEGAS documents /SCRIPT at:
// https://help.magix-hub.com/video/vegas/23/en/content/topics/11-autoscript/scripting_vegas.htm
public class EntryPoint
{
    public void FromVegas(Vegas vegas)
    {
        string assemblyPath = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments),
            "Vegas Application Extensions", "CutBridge.Vegas.dll");
        if (!File.Exists(assemblyPath))
            throw new FileNotFoundException("Run scripts/Install-Vegas.ps1 first.", assemblyPath);
        Assembly connector = Assembly.LoadFrom(assemblyPath);
        Type module = connector.GetType("CutBridge.VegasConnector.Module", true);
        MethodInfo start = module.GetMethod("Start", BindingFlags.Public | BindingFlags.Static);
        if (start == null) throw new MissingMethodException("CutBridge Module.Start is missing. Rebuild and reinstall.");
        vegas.UnloadScriptDomainOnScriptExit = false;
        try { start.Invoke(null, new object[] { vegas }); }
        catch (TargetInvocationException error)
        {
            // Show the real cause, not the reflection wrapper.
            if (error.InnerException != null) throw new InvalidOperationException(error.InnerException.Message, error.InnerException);
            throw;
        }
    }
}
