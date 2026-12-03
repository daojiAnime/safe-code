using System.Text.Json;

namespace SafeCode.Core;

public sealed record ConnectionSettings(string Host, string Username, string Password, int Port = 22);
public sealed record HostKeyInfo(string Host, int Port, string Fingerprint,string? PreviousFingerprint=null);
public sealed record AccountInfo(string Username, string Password);
public sealed record LocaleSettings(string Region, string Timezone, string Locale, string Language);
public sealed record NetworkStats(double? LatencyMs, double LossPercent, int Probes);
public sealed record ServerResourceStats(double CpuPercent, long MemoryUsedBytes, long MemoryTotalBytes, long DiskUsedBytes, long DiskTotalBytes);
public sealed record IpIntelligence(string Ip, string Location, int? Score, string RegionCode, string? City, bool IsSubnetScore,string GeoSource = "简表",bool HasGeoConflict = false);
public sealed class ServerInfo
{
    public string OsId { get; set; } = "";
    public string OsName { get; set; } = "";
    public string OsVersion { get; set; } = "";
    public string Architecture { get; set; } = "";
    public long MemoryBytes { get; set; }
    public long DiskFreeBytes { get; set; }
    public int CpuCount { get; set; }
    public bool IsRoot { get; set; }
    public string Username { get; set; } = "";
    public string Hostname { get; set; } = "";
    public string HomeDirectory { get; set; } = "";
    public string ObservedEgressIp { get; set; } = "";
    public Dictionary<string, bool> Statuses { get; set; } = new();
    public List<string> AssignedIps { get; set; } = new();
    public string Timezone { get; set; } = "";
    public string SystemLocale { get; set; } = "";
    public bool IpPolicyHealthy { get; set; }
    public string ClaudeVersion { get; set; } = "";
    public string HerdrVersion { get; set; } = "";
    public bool HerdrReady { get; set; }
    public bool RebootRequired { get; set; }
    public bool InputManaged { get; set; }
    public bool InputPinyinInstalled { get; set; }
    public bool DesktopReady { get; set; }
    public int DesktopScale { get; set; } = 100;
    public bool CloudReady { get; set; }
    public bool MountReady { get; set; }
    public IpPolicySettings? IpPolicy { get; set; }
    public SocksEgressStatus? SocksEgress { get; set; }
    public List<RemoteJob> ActiveJobs { get; set; } = [];
}
public sealed record DeploymentStep(string Id, string Title, string Description);
public static class DeploymentCatalog
{
    public static readonly DeploymentStep[] Steps = [
        new("account", "更新系统并设置工作用户", "先完成系统更新，再创建开发账户和配置机器名称。"),
        new("localization", "本土化设置", "手动选择时区，默认英文系统语言并保留中日韩字体。"),
        new("desktop", "安装虚拟桌面", "安装 XFCE 与 xrdp，通过加密隧道访问。"),
        new("chrome", "安装 Chrome", "使用 Google 官方软件源安装浏览器。"),
        new("input", "安装中文输入法", "安装拼音输入法与中文字体。"),
        new("claude", "安装 Claude Code", "安装官方原生程序、Git、Herdr 和 tmux。"),
        new("ssh", "配置 SSH 安全通道", "配置工作用户密钥与 Herdr 持久终端会话。")
    ];
    public static readonly LocaleSettings[] Locales = [
        new("日本", "Asia/Tokyo", "en_US.UTF-8", "英语"),
        new("美国 · 洛杉矶", "America/Los_Angeles", "en_US.UTF-8", "英语"),
        new("美国 · 纽约", "America/New_York", "en_US.UTF-8", "英语"),
        new("新加坡", "Asia/Singapore", "en_US.UTF-8", "英语"),
        new("英国", "Europe/London", "en_US.UTF-8", "英语"),
        new("德国", "Europe/Berlin", "en_US.UTF-8", "英语"),
        new("韩国", "Asia/Seoul", "en_US.UTF-8", "英语"),
        new("德国 · 法兰克福", "Europe/Berlin", "en_US.UTF-8", "英语")
    ];
    public static LocaleSettings? FindLocale(string region) => region switch
    {
        "jp" => Locales[0], "us_la" => Locales[1], "us_ny" => Locales[2],
        "sg" => Locales[3], "gb" => Locales[4], "de" => Locales[5], "kr" => Locales[6],
        "de_fra" => Locales[7],
        _ => null
    };
}
public sealed class UnsupportedOsException(string message) : Exception(message);
public sealed class SshSetupConnectionException(string stage, Exception cause)
    : IOException($"SSH 已通过认证，随后在{stage}时中断或超时。请检查 VPS 的 SSH 会话和网络状态后重试。",cause);
public static class JsonDefaults
{
    public static readonly JsonSerializerOptions Options = new() { PropertyNameCaseInsensitive = true, PropertyNamingPolicy = JsonNamingPolicy.CamelCase, WriteIndented = true };
}

public sealed record IpPolicySettings(string IngressIp,string EgressIp,bool LockIngress,bool LockEgress,int SshPort=22);
public sealed record IpPrepareResult(string Token,IpPolicySettings Policy);
public sealed record IpCommitResult(IpPolicySettings Policy,string ObservedEgress,bool Committed);

public sealed record SocksEgressStatus(bool Enabled, bool GuardActive, bool TunnelRunning, string? Endpoint, string? ObservedIp, string? Issue);
public sealed record SocksEgressProbe(bool Tcp, bool Udp, string? ObservedIp, string? TcpMessage, string? UdpMessage);

public sealed record RemoteJob(string JobId,string Operation);
public sealed class JobPoll { public List<string> Lines{get;set;}=[]; public long NextOffset{get;set;} public bool Done{get;set;} public JsonElement? Value{get;set;} public string? Error{get;set;} public string? ErrorCode{get;set;} }

public sealed record EgressProbe(string Ip);

public sealed class RemoteOperationException(string message,string? code) : InvalidOperationException(code=="json_invalid"?"服务器配置或任务结果无法解析，请提交反馈。":message)
{
    public string Code {get;}=Allowed.Contains(code??"")?code!:"operation_failed";
    private static readonly HashSet<string> Allowed=["json_invalid","package_lock_wait","package_fetch_failed","dns_failure","disk_full","package_interrupted","mount_failed","mount_timeout","mount_target_invalid","deployment_busy","access_denied","timeout","invalid_argument","operation_failed"];
}
