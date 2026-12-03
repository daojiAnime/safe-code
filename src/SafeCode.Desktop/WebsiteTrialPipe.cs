using System.Diagnostics;
using System.IO;
using System.IO.Pipes;
using System.Runtime.InteropServices;
using System.Security.Principal;
using System.Text;
using System.Text.RegularExpressions;
using Microsoft.Win32.SafeHandles;

namespace SafeCode.Desktop;

internal static class WebsiteTrialPipe
{
    private const byte Show = 1, Trial = 2, Accepted = 3;
    private static readonly string Name = BuildName();
    private static string BuildName()
    {
        using var identity = WindowsIdentity.GetCurrent();
        using var process = Process.GetCurrentProcess();
        return $"SafeCode.Activate.{identity.User!.Value}.{process.SessionId}";
    }

    internal static bool Valid(string? value) =>
        value is { Length: 43 } && Regex.IsMatch(value, @"\A[A-Za-z0-9_-]{43}\z");

    [DllImport("kernel32.dll")]
    private static extern bool GetNamedPipeServerProcessId(SafePipeHandle pipe, out uint pid);
    [DllImport("user32.dll")]
    private static extern bool AllowSetForegroundWindow(uint pid);

    // A timeout before connecting can mean the first process is still starting or exiting.
    internal static async Task<bool> TryDeliverAsync(string? code)
    {
        using var pipe = new NamedPipeClientStream(".", Name, PipeDirection.InOut,
            PipeOptions.Asynchronous | PipeOptions.CurrentUserOnly, TokenImpersonationLevel.Identification);
        try { await pipe.ConnectAsync(500); }
        catch (TimeoutException) { return false; }

        if (GetNamedPipeServerProcessId(pipe.SafePipeHandle, out uint pid)) AllowSetForegroundWindow(pid);
        using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(10));
        byte[] message = code == null ? [Show] : [Trial, .. Encoding.ASCII.GetBytes(code)];
        await pipe.WriteAsync(message, timeout.Token);
        var reply = new byte[1];
        await pipe.ReadExactlyAsync(reply, timeout.Token);
        if (reply[0] != Accepted) throw new IOException("SafeCode 正在退出，请稍后重试。");
        return true;
    }

    internal static async Task ListenAsync(Func<string?, Task<bool>> receive, CancellationToken stop)
    {
        while (!stop.IsCancellationRequested)
        {
            try
            {
                using var pipe = new NamedPipeServerStream(Name, PipeDirection.InOut, 1,
                    PipeTransmissionMode.Byte, PipeOptions.Asynchronous | PipeOptions.CurrentUserOnly);
                await pipe.WaitForConnectionAsync(stop).ConfigureAwait(false);
                using var timeout = CancellationTokenSource.CreateLinkedTokenSource(stop);
                timeout.CancelAfter(TimeSpan.FromSeconds(5));
                var operation = new byte[1];
                await pipe.ReadExactlyAsync(operation, timeout.Token).ConfigureAwait(false);
                string? code = null;
                if (operation[0] == Trial)
                {
                    var bytes = new byte[43];
                    await pipe.ReadExactlyAsync(bytes, timeout.Token).ConfigureAwait(false);
                    code = Encoding.ASCII.GetString(bytes);
                    if (!Valid(code)) continue;
                }
                else if (operation[0] != Show) continue;
                bool accepted = await receive(code).ConfigureAwait(false);
                await pipe.WriteAsync(new byte[] { accepted ? Accepted : (byte)0 }, timeout.Token).ConfigureAwait(false);
            }
            catch (IOException) { await Task.Delay(100, stop).ConfigureAwait(false); }
            catch (OperationCanceledException) when (!stop.IsCancellationRequested) { }
        }
    }
}
