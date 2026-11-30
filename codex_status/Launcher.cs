using System;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.IO.Pipes;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.Principal;
using System.Threading;
using System.Windows.Forms;

[assembly: AssemblyVersion("2.4.8.0")]

internal static class Launcher
{
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)]
    static extern bool WaitNamedPipe(string name, uint timeout);

    [DllImport("kernel32.dll")]
    static extern bool GetNamedPipeServerProcessId(Microsoft.Win32.SafeHandles.SafePipeHandle pipe, out uint pid);

    [DllImport("user32.dll")]
    static extern bool AllowSetForegroundWindow(uint pid);

    static bool ActivateExisting(string name, bool background)
    {
        using (var pipe = new NamedPipeClientStream(".", name, PipeDirection.InOut))
        {
            try { pipe.Connect(100); }
            catch (TimeoutException) { return false; }
            uint pid;
            if (!background && GetNamedPipeServerProcessId(pipe.SafePipeHandle, out pid))
                AllowSetForegroundWindow(pid);
            byte[] request = System.Text.Encoding.ASCII.GetBytes(background ? "background" : "show");
            // Older hosts activate on connection and can close before reading the request.
            try { pipe.Write(request, 0, request.Length); }
            catch (IOException) { }
            return true;
        }
    }

    [STAThread]
    static void Main(string[] args)
    {
        bool background = Array.IndexOf(args, "--background") >= 0;
        try
        {
            string name = "CodexDesk-2-" + Environment.UserName;
            var binary = Assembly.GetExecutingAssembly();
            string root = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "CodexDesk", "runtime");
            string folder = Path.Combine(root, binary.ManifestModule.ModuleVersionId.ToString("N"));
            string app = Path.Combine(folder, "DeskHost.exe");
            using (var mutex = new Mutex(false, @"Local\CodexDesk.Start." + WindowsIdentity.GetCurrent().User.Value))
            {
                try { mutex.WaitOne(); } catch (AbandonedMutexException) { }
                try
                {
                    if (ActivateExisting(name, background)) return;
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
                    var launch = new ProcessStartInfo(app, background ? "--background" : "");
                    launch.UseShellExecute = false;
                    launch.EnvironmentVariables["CODEXDESK_LAUNCHER"] = binary.Location;
                    using (var child = Process.Start(launch))
                    {
                        while (!child.WaitForExit(50) && !WaitNamedPipe(@"\\.\pipe\" + name, 1)) { }
                    }
                }
                finally { mutex.ReleaseMutex(); }
            }
        }
        catch (Exception e) { MessageBox.Show(e.Message, "Codex Desk"); }
    }
}

