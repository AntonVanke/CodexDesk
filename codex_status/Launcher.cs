using System;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.IO.Pipes;
using System.Reflection;
using System.Threading;
using System.Windows.Forms;

[assembly: AssemblyVersion("2.3.0.0")]

internal static class Launcher
{
    [STAThread]
    static void Main(string[] args)
    {
        bool background = Array.IndexOf(args, "--background") >= 0;
        try
        {
            using (var pipe = new NamedPipeClientStream(".", "CodexDesk-2-" + Environment.UserName, PipeDirection.InOut))
            {
                try
                {
                    pipe.Connect(100);
                    return;
                }
                catch (TimeoutException) { }
            }

            var binary = Assembly.GetExecutingAssembly();
            string root = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "CodexDesk", "runtime");
            string folder = Path.Combine(root, binary.ManifestModule.ModuleVersionId.ToString("N"));
            string app = Path.Combine(folder, "DeskHost.exe");
            using (var mutex = new Mutex(false, @"Local\CodexDeskRuntimeInstall"))
            {
                try { mutex.WaitOne(); } catch (AbandonedMutexException) { }
                try
                {
                    if (!File.Exists(app))
                    {
                        Directory.CreateDirectory(root);
                        string staging = Path.Combine(root, Guid.NewGuid().ToString("N"));
                        Directory.CreateDirectory(staging);
                        try
                        {
                            using (var zip = new ZipArchive(binary.GetManifestResourceStream("runtime.zip"), ZipArchiveMode.Read))
                                zip.ExtractToDirectory(staging);
                            Directory.Move(staging, folder);
                        }
                        finally { if (Directory.Exists(staging)) Directory.Delete(staging, true); }
                    }
                }
                finally { mutex.ReleaseMutex(); }
            }
            var launch = new ProcessStartInfo(app, background ? "--background" : "");
            launch.UseShellExecute = false;
            launch.EnvironmentVariables["CODEXDESK_LAUNCHER"] = binary.Location;
            Process.Start(launch);
        }
        catch (Exception e) { MessageBox.Show(e.Message, "Codex Desk"); }
    }
}

