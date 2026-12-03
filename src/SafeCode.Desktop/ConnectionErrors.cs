using System.Net.Sockets;
using Renci.SshNet.Common;
using Renci.SshNet.Messages.Transport;
using SafeCode.Core;
namespace SafeCode.Desktop;
internal static class ConnectionErrors
{
    private static bool HostKeyRejected(Exception error) =>
        error is SshConnectionException { DisconnectReason: DisconnectReason.HostKeyNotVerifiable }
        || error.Message.Contains("Host key could not be verified", StringComparison.OrdinalIgnoreCase);

    public static bool CanRetry(Exception error) =>
        error is SshSetupConnectionException {InnerException: {} cause} ? CanRetry(cause) :
            error is (SocketException or SshConnectionException or SshOperationTimeoutException or TimeoutException or OperationCanceledException or ProxyException)
            && !HostKeyRejected(error);

    public static string DescribeOperation(Exception error)=>HostKeyRejected(error)?"服务器主机密钥校验失败。请返回登录并重新连接；若提示指纹变化，请先在 VPS 控制台核对，确认后再继续。":error.Message;
    public static string Describe(Exception error)
    {
        if(HostKeyRejected(error))return DescribeOperation(error);
        if(error is UnsupportedOsException or SshSetupConnectionException)return error.Message;
        if(error is SshAuthenticationException)return "SSH 登录认证失败，请核对用户名和该账户当前的服务器密码。若刚修改过 root 密码，请使用新密码；工作用户密码与 root 密码不同。";
        if (error is ProxyException) return "SSH 代理连接失败，请检查代理地址和代理服务状态。";
        var socket = error as SocketException ?? error.InnerException as SocketException;
        if (socket != null)
        {
            switch (socket.SocketErrorCode)
            {
                case SocketError.HostNotFound or SocketError.NoData or SocketError.TryAgain:
                    return "无法解析 SSH 主机名，请检查域名拼写和 DNS。";
                case SocketError.ConnectionRefused:
                    return "SSH 端口拒绝连接，请在 VPS 控制台确认 SSH 服务正在监听所填端口。";
                case SocketError.HostUnreachable or SocketError.NetworkUnreachable:
                    return "当前网络无法到达 SSH 服务器，请检查到 VPS 的网络连接。";
                case SocketError.TimedOut:
                    return "SSH 连接超时，请检查到 VPS 的网络、SSH 端口和入站规则。";
                case SocketError.ConnectionAborted or SocketError.ConnectionReset:
                    return "SSH 连接在登录完成前中断，请重试。若反复出现，可在 VPS 控制台查看同时段的 SSH 服务日志。";
            }
        }
        if (error is SshOperationTimeoutException or TimeoutException)
            return "等待 SSH 服务响应超时，请检查网络和服务器状态后重试。";
        if (error is SshConnectionException ssh)
        {
            if (SshSession.ClosedBeforeIdentification(ssh))
                return "已连到该端口，但未收到有效的 SSH 协议标识。请核对 SSH 端口，并在 VPS 控制台查看 SSH 服务日志。";
            return ssh.DisconnectReason switch
            {
                DisconnectReason.TooManyConnections => "SSH 服务报告连接数已满，请稍后重试。",
                DisconnectReason.ProtocolVersionNotSupported or DisconnectReason.KeyExchangeFailed =>
                    "SSH 协议协商失败，请核对 SSH 服务版本和密钥交换配置。",
                DisconnectReason.ConnectionLost => "SSH 登录完成前连接已断开，请重试并核对同时段的 SSH 服务日志。",
                _ => "SSH 登录未完成。请核对 SSH 端口，并在 VPS 控制台查看同时段的 SSH 服务日志。"
            };
        }
        if (error is SocketException or OperationCanceledException) return "SSH 连接未建立，请检查网络后重试。";
        return error.Message;
    }
}
