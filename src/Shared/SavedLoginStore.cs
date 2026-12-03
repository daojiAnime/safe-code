using System.IO;
using System.Security.Cryptography;
using System.Text.Json;
using SafeCode.Core;

namespace SafeCode.Desktop;

internal sealed class SavedLoginStore(string path, Func<byte[], byte[]> protect, Func<byte[], byte[]> unprotect)
{
    private readonly string backup = path + ".previous";
    internal bool Exists => File.Exists(path) || File.Exists(backup);

    // The top-level fields retain the single-login format for older clients.
    private sealed record Document(string Host, string Username, string Password, int Port = 22,
                                   ConnectionSettings[]? Profiles = null);
    private static readonly object Sync = new();

    internal ConnectionSettings? Load() => ReadProfiles().FirstOrDefault();

    internal sealed record ServerProfile(string Host, string Username, int Port);
    internal ServerProfile[] List() => ReadProfiles().Select(s => new ServerProfile(s.Host, s.Username, s.Port)).ToArray();

    internal ConnectionSettings Find(string host, string username, int port) =>
        ReadProfiles().FirstOrDefault(s => Matches(s, host, username, port))
        ?? throw new InvalidOperationException("这条服务器记录已不可用，请重新填写登录信息。");

    private static bool Matches(ConnectionSettings item, string host, string username, int port) =>
        string.Equals(item.Host, host, StringComparison.OrdinalIgnoreCase) &&
        item.Username == username && item.Port == port;

    private ConnectionSettings[] ReadProfiles()
    {
        Exception? fault = null;
        foreach (string candidate in new[] { path, backup })
        {
            try { return Decode(File.ReadAllBytes(candidate)); }
            catch (FileNotFoundException) { }
            catch (DirectoryNotFoundException) { }
            catch (Exception error) when (error is CryptographicException or JsonException or IOException or UnauthorizedAccessException)
            {
                fault ??= error;
            }
        }
        if (fault != null)
            throw new IOException("无法解锁已保存的登录信息。请确认当前系统账户与保存时一致，或登录后重新保存。", fault);
        return [];
    }

    internal void Save(ConnectionSettings settings, ConnectionSettings? previousAddress = null)
    {
        lock (Sync)
        {
            ConnectionSettings[] old;
            try { old = ReadProfiles(); }
            catch (IOException error) when (error.InnerException is CryptographicException or JsonException)
            {
                // A successful manual login can replace an unreadable legacy file.
                old = [];
            }
            var others = old.Where(s => !Matches(s, settings.Host, settings.Username, settings.Port) &&
                (previousAddress == null || !Matches(s, previousAddress.Host, previousAddress.Username, previousAddress.Port))).ToArray();
            var document = new Document(settings.Host, settings.Username, settings.Password, settings.Port, others);
            byte[] plain = JsonSerializer.SerializeToUtf8Bytes(document, JsonDefaults.Options);
            try
            {
                byte[] encrypted = protect(plain);
                Checkpoint();
                Write(path, encrypted);
            }
            finally { CryptographicOperations.ZeroMemory(plain); }
        }
    }

    internal void Checkpoint()
    {
        lock (Sync)
        {
            if (!File.Exists(path)) return;
            byte[] previous;
            try
            {
                previous = File.ReadAllBytes(path);
                Decode(previous);
            }
            catch (Exception error) when (error is CryptographicException or JsonException or IOException or UnauthorizedAccessException)
            {
                return;
            }
            Write(backup, previous);
        }
    }

    private ConnectionSettings[] Decode(byte[] encrypted)
    {
        byte[] plain = unprotect(encrypted);
        try
        {
            var document = JsonSerializer.Deserialize<Document>(plain, JsonDefaults.Options)
                ?? throw new JsonException("Saved login is incomplete.");
            ConnectionSettings[] profiles = [new(document.Host, document.Username, document.Password, document.Port),
                                              .. document.Profiles ?? []];
            if (profiles.Any(s => s == null || string.IsNullOrWhiteSpace(s.Host) ||
                string.IsNullOrWhiteSpace(s.Username) || s.Password == null || s.Port is < 1 or > 65535))
                throw new JsonException("Saved login is incomplete.");
            return profiles;
        }
        finally { CryptographicOperations.ZeroMemory(plain); }
    }

    private static void Write(string target, byte[] encrypted)
    {
        Directory.CreateDirectory(Path.GetDirectoryName(target)!);
        string temporary = target + "." + Guid.NewGuid().ToString("N") + ".tmp";
        try
        {
            var options = new FileStreamOptions { Mode = FileMode.CreateNew, Access = FileAccess.Write, Share = FileShare.None };
            if (!OperatingSystem.IsWindows()) options.UnixCreateMode = UnixFileMode.UserRead | UnixFileMode.UserWrite;
            using (var stream = new FileStream(temporary, options))
            {
                stream.Write(encrypted);
                stream.Flush(true);
            }
            File.Move(temporary, target, true);
        }
        finally { File.Delete(temporary); }
    }
}
