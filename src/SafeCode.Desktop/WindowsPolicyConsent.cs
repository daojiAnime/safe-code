using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Text;
using System.Text.Json;

namespace SafeCode.Desktop;

internal static class WindowsPolicyConsent
{
    internal static void Apply(IReadOnlyDictionary<string, DesktopKeyAccess.PolicyChange> changes, bool undo)
    {
        using var identity = WindowsIdentity.GetCurrent();
        if (new WindowsPrincipal(identity).IsInRole(WindowsBuiltInRole.Administrator))
            throw new InvalidOperationException("管理员权限仍无法写入 Claude Desktop 策略，请检查本机管理策略。");

        // Only the short-lived system registry writer receives elevation. Keep the UI,
        // browser, relay, and Claude Desktop at the interactive user's normal privilege.
        string id = Guid.NewGuid().ToString("N");
        string path = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "SafeCode-policy-" + id + ".bin");
        byte[] plain = JsonSerializer.SerializeToUtf8Bytes(new { Changes = changes, Undo = undo });
        byte[] data;
        try { data = LocalSecrets.Protect(plain); }
        finally { CryptographicOperations.ZeroMemory(plain); }

        using var file = new FileStream(path, FileMode.CreateNew, FileAccess.ReadWrite,
            FileShare.Read | FileShare.Delete, 4096, FileOptions.DeleteOnClose);
        file.Write(data);
        file.Flush();
        using var resource = Assembly.GetExecutingAssembly().GetManifestResourceStream(
            "SafeCode.Desktop.PowerShell.ApplyClaudePolicy.ps1") ?? throw new IOException("缺少 Windows 策略组件。");
        using var reader = new StreamReader(resource);
        string script = reader.ReadToEnd().Replace("__SID__", identity.User!.Value)
            .Replace("__ID__", id).Replace("__DIGEST__", Convert.ToHexString(SHA256.HashData(data)));
        string executable = Path.Combine(Environment.SystemDirectory, "WindowsPowerShell", "v1.0", "powershell.exe");
        var start = new ProcessStartInfo(executable) {
            UseShellExecute = true, Verb = "runas", WorkingDirectory = Environment.SystemDirectory,
            WindowStyle = ProcessWindowStyle.Hidden,
            Arguments = "-NoLogo -NoProfile -NonInteractive -EncodedCommand " +
                Convert.ToBase64String(Encoding.Unicode.GetBytes(script))
        };
        try
        {
            using var writer = Process.Start(start) ?? throw new IOException("无法启动 Windows 策略授权。");
            writer.WaitForExit();
            if (writer.ExitCode != 0)
                throw new InvalidOperationException(writer.ExitCode switch {
                    2 => "请使用当前 Windows 账户确认授权。其他账户无法配置本次接入。",
                    3 => "Claude Desktop 的策略已发生变化，请重新尝试接入。",
                    _ => "Windows 未能写入 Claude Desktop 策略，请检查当前账户的策略权限后重试。"
                });
        }
        catch (Win32Exception e) when (e.NativeErrorCode == 1223)
        {
            throw new InvalidOperationException("已取消 Windows 授权。要继续接入，请再次开始部署并确认系统提示。", e);
        }
    }
}
