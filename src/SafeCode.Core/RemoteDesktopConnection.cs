using System.Buffers.Binary;
using System.Net;
using System.Net.Security;
using System.Net.Sockets;
using System.Security.Authentication;
using System.Security.Cryptography;
using System.Text;
using Renci.SshNet;

namespace SafeCode.Core;

public sealed record RemoteDesktopConnection(uint Port, string ProfileId, string? CertificateFingerprint);

public sealed partial class SshSession
{
    public async Task<RemoteDesktopConnection> PrepareRemoteDesktopAsync(
        string username, bool acquireCertificate, CancellationToken ct)
    {
        byte[] identity = SHA256.HashData(Encoding.UTF8.GetBytes(
            $"{Host.ToLowerInvariant()}:{Port}|{Fingerprint}|{username}"));
        uint preferredPort = 20000u + BinaryPrimitives.ReadUInt32BigEndian(identity) % 20000u;
        uint port = ForwardRemoteDesktop(preferredPort, ct);
        try
        {
            string? fingerprint = await ProbeDesktopAsync(IPAddress.Loopback, (int)port, acquireCertificate, ct);
            return new(port, Convert.ToHexString(identity.AsSpan(0, 10)).ToLowerInvariant(), fingerprint);
        }
        catch (Exception error) when (IsDesktopProbeFailure(error, ct))
        {
            throw new IOException("SSH 隧道已建立，但远程桌面握手失败。请检查服务器上的 xrdp 和 TLS 设置。", error);
        }
    }

    public static async Task VerifyPublicRemoteDesktopAsync(string ip, int port, string expectedFingerprint, CancellationToken ct)
    {
        if (!IPAddress.TryParse(ip, out var address) || address.AddressFamily != AddressFamily.InterNetwork ||
            IPAddress.IsLoopback(address) || port is < 1 or > 65535)
            throw new IOException("服务器未返回有效的公网远程桌面地址。");
        string? fingerprint;
        try { fingerprint = await ProbeDesktopAsync(address, port, true, ct); }
        catch (Exception error) when (IsDesktopProbeFailure(error, ct))
        {
            throw new IOException($"无法从本机连接 {address}:{port} 的远程桌面，请检查云防火墙、端口映射或当前网络。", error);
        }
        if (!string.Equals(expectedFingerprint, fingerprint, StringComparison.OrdinalIgnoreCase))
            throw new IOException("公网远程桌面的 TLS 证书与服务器返回的指纹不一致，已停止连接。");
    }

    private static bool IsDesktopProbeFailure(Exception error, CancellationToken ct) =>
        error is SocketException or IOException or AuthenticationException ||
        error is OperationCanceledException && !ct.IsCancellationRequested;

    private static async Task<string?> ProbeDesktopAsync(IPAddress address, int port, bool acquireCertificate, CancellationToken ct)
    {
        using var deadline = CancellationTokenSource.CreateLinkedTokenSource(ct);
        deadline.CancelAfter(TimeSpan.FromSeconds(5));
        using var tcp = new TcpClient();
        await tcp.ConnectAsync(address, port, deadline.Token);
        using var stream = tcp.GetStream();
        byte[] request = [3, 0, 0, 19, 14, 0xe0, 0, 0, 0, 0, 0, 1, 0, 8, 0, 1, 0, 0, 0];
        await stream.WriteAsync(request, deadline.Token);
        byte[] header = new byte[11];
        await stream.ReadExactlyAsync(header, deadline.Token);
        int size = BinaryPrimitives.ReadUInt16BigEndian(header.AsSpan(2));
        if (header[0] != 3 || header[1] != 0 || size is < 11 or > 256 || header[4] < 6 || header[5] != 0xd0)
            throw new IOException("服务器没有返回有效的 RDP 握手。");

        byte[] negotiation = new byte[size - 11];
        if (negotiation.Length != 0)
        {
            await stream.ReadExactlyAsync(negotiation, deadline.Token);
            if (negotiation[0] == 3) throw new IOException("服务器拒绝 RDP 安全协议协商。");
        }
        if (!acquireCertificate) return null;
        if (negotiation.Length != 8 || negotiation[0] != 2 ||
            BinaryPrimitives.ReadUInt32LittleEndian(negotiation.AsSpan(4)) != 1)
            throw new IOException("服务器未协商 RDP TLS。");

        // The caller verifies the fingerprint obtained separately over authenticated SSH.
        using var tls = new SslStream(stream, true, (_, cert, _, _) => cert != null);
        await tls.AuthenticateAsClientAsync(new SslClientAuthenticationOptions { TargetHost = address.ToString() }, deadline.Token);
        return Convert.ToHexString(tls.RemoteCertificate!.GetCertHash(HashAlgorithmName.SHA256));
    }

    private readonly object desktopForwardGate = new();
    private ForwardedPortLocal? desktopForward;
    private SshClient? desktopForwardOwner;
    private bool desktopForwardClosed;

    // Reuse only the desktop forward owned by this authenticated SSH transport.
    private uint ForwardRemoteDesktop(uint preferredPort, CancellationToken ct)
    {
        if (preferredPort is < 1024 or > 65535) throw new ArgumentOutOfRangeException(nameof(preferredPort));
        lock (desktopForwardGate)
        {
            ct.ThrowIfCancellationRequested();
            ObjectDisposedException.ThrowIf(desktopForwardClosed, this);
            var current = client;
            if (current?.IsConnected != true || trustedKey == null) throw new InvalidOperationException("SSH 已断开。");
            if (ReferenceEquals(current, desktopForwardOwner) && desktopForward?.IsStarted == true)
                return desktopForward.BoundPort;

            CloseDesktopForward();
            try { desktopForward = StartForward(current, preferredPort); }
            catch (SocketException error) when (error.SocketErrorCode == SocketError.AddressAlreadyInUse)
            {
                ct.ThrowIfCancellationRequested();
                desktopForward = StartForward(current, 0);
            }
            desktopForwardOwner = current;
            return desktopForward.BoundPort;
        }
    }

    private static ForwardedPortLocal StartForward(SshClient owner, uint port)
    {
        var forward = new ForwardedPortLocal("127.0.0.1", port, "127.0.0.1", 3389);
        try
        {
            owner.AddForwardedPort(forward);
            forward.Start();
            return forward;
        }
        catch
        {
            try { owner.RemoveForwardedPort(forward); } catch { }
            DisposeMountResource(forward);
            throw;
        }
    }

    private void CloseDesktopForward()
    {
        lock (desktopForwardGate)
        {
            if (desktopForward == null) return;
            try { desktopForwardOwner?.RemoveForwardedPort(desktopForward); } catch { }
            DisposeMountResource(desktopForward);
            desktopForward = null;
            desktopForwardOwner = null;
        }
    }

}
