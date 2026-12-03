using System.IO;
using System.Security.Cryptography;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace SafeCode.Desktop;

internal static class DesktopLegacyHistory
{
    private const string LegacyOrganization = "00000000-0000-0000-0000-000000000001";

    internal sealed record Session(string Id, string Title, long Modified);
    internal sealed record Listing(string? Context, List<Session> Sessions);
    internal sealed record Result(int Restored, int Skipped);

    private static bool IsLink(string path)
    {
        var file = new FileInfo(path);
        return file.LinkTarget != null || (file.Attributes != (FileAttributes)(-1) &&
            file.Attributes.HasFlag(FileAttributes.ReparsePoint));
    }

    private static (string Source, string Target, string Context)? Locations(string userData, string organization)
    {
        string? target = DesktopWebHistory.SessionRoot(userData, organization);
        if (target == null || organization == LegacyOrganization) return null;
        var account = Directory.GetParent(target)!;
        string source = Path.Combine(account.FullName, LegacyOrganization);
        if (!Directory.Exists(source) || IsLink(account.Parent!.FullName) || IsLink(account.FullName) ||
            IsLink(source) || IsLink(target)) return null;
        return (source, target, account.Name + "/" + organization);
    }

    private static bool HasDestination(string path) =>
        File.Exists(path) || Directory.Exists(path) || IsLink(path);

    private static string? StagedFile(JsonObject metadata, string source)
    {
        string? path = (string?)metadata["stagedTranscriptPath"];
        if (string.IsNullOrEmpty(path)) return null;
        string staging = Path.Combine(source, "imported-staging");
        if (Path.GetDirectoryName(path) != staging || Path.GetFullPath(path) != path ||
            !File.Exists(path) || IsLink(staging) || IsLink(path))
            throw new InvalidDataException("旧会话的暂存记录不可读取。");
        return path;
    }

    private static JsonObject Metadata(string path) =>
        JsonNode.Parse(File.ReadAllBytes(path)) as JsonObject ?? throw new InvalidDataException("旧会话格式无效。");

    internal static Listing List(string userData, string organization, CancellationToken ct)
    {
        var locations = Locations(userData, organization);
        if (locations is not { } paths) return new(null, []);
        var sessions = new List<Session>();
        foreach (string file in Directory.EnumerateFiles(paths.Source, "local_*.json"))
        {
            ct.ThrowIfCancellationRequested();
            string name = Path.GetFileName(file);
            string id = Path.GetFileNameWithoutExtension(name)[6..];
            if (!Guid.TryParseExact(id, "D", out _) || IsLink(file) || HasDestination(Path.Combine(paths.Target, name))) continue;
            try
            {
                var metadata = Metadata(file);
                StagedFile(metadata, paths.Source);
                string? title = metadata["title"] is JsonValue value && value.TryGetValue<string>(out var text) ? text : null;
                sessions.Add(new(id, string.IsNullOrWhiteSpace(title) ? "未命名会话" : title,
                    new DateTimeOffset(File.GetLastWriteTimeUtc(file)).ToUnixTimeMilliseconds()));
            }
            catch (Exception e) when (e is JsonException or IOException or UnauthorizedAccessException or InvalidOperationException or ArgumentException) { }
        }
        return new(paths.Context, sessions.OrderByDescending(row => row.Modified).ThenBy(row => row.Id).ToList());
    }

    private static string CopyTranscript(string source, string target, string id, CancellationToken ct)
    {
        string staging = Path.Combine(target, "imported-staging");
        if (IsLink(staging)) throw new IOException("目标暂存目录不可用。");
        Directory.CreateDirectory(staging);
        string temp = Path.Combine(staging, Guid.NewGuid().ToString("N") + ".tmp");
        try
        {
            var options = new FileStreamOptions { Mode = FileMode.CreateNew, Access = FileAccess.Write };
            if (!OperatingSystem.IsWindows()) options.UnixCreateMode = UnixFileMode.UserRead | UnixFileMode.UserWrite;
            using var hash = IncrementalHash.CreateHash(HashAlgorithmName.SHA256);
            using (var input = File.OpenRead(source))
            using (var output = new FileStream(temp, options))
            {
                byte[] buffer = new byte[81920];
                int count;
                while ((count = input.Read(buffer)) > 0)
                {
                    ct.ThrowIfCancellationRequested();
                    output.Write(buffer, 0, count);
                    hash.AppendData(buffer, 0, count);
                }
            }
            ct.ThrowIfCancellationRequested();
            string digest = Convert.ToHexStringLower(hash.GetHashAndReset());
            string path = Path.Combine(staging, $"legacy-{id}-{digest}.jsonl");
            try { File.Move(temp, path); }
            catch (IOException) when (File.Exists(path) && !IsLink(path))
            {
                using var existing = File.OpenRead(path);
                if (Convert.ToHexStringLower(SHA256.HashData(existing)) != digest) throw;
            }
            return path;
        }
        finally { File.Delete(temp); }
    }

    internal static Result Restore(string userData, string organization, string context, string[] ids, CancellationToken ct)
    {
        var locations = Locations(userData, organization);
        if (locations is not { } paths || paths.Context != context)
            throw new InvalidOperationException("当前 Desktop 账户或接入已更改，请重新选择旧会话。");
        var selected = ids.Distinct(StringComparer.OrdinalIgnoreCase).ToArray();
        if (selected.Length == 0 || selected.Any(id => !Guid.TryParseExact(id, "D", out _)))
            throw new ArgumentException("请选择有效的旧会话。");

        int restored = 0;
        foreach (string id in selected)
        {
            ct.ThrowIfCancellationRequested();
            string name = "local_" + id + ".json";
            string file = Path.Combine(paths.Source, name), target = Path.Combine(paths.Target, name);
            if (!File.Exists(file) || IsLink(file) || HasDestination(target)) continue;
            try
            {
                var metadata = Metadata(file);
                metadata["permissionMode"] = "auto";
                if (StagedFile(metadata, paths.Source) is string transcript)
                    metadata["stagedTranscriptPath"] = CopyTranscript(transcript, paths.Target, id, ct);
                DesktopKeyAccess.WriteProfileFile(target, JsonSerializer.SerializeToUtf8Bytes(metadata), overwrite:false);
                restored++;
            }
            catch (Exception e) when (e is JsonException or IOException or UnauthorizedAccessException or InvalidOperationException or ArgumentException) { }
        }
        return new(restored, selected.Length - restored);
    }
}
