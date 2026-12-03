using System.Buffers.Binary;
using System.Net.Sockets;
using System.Security.Cryptography;
using System.Text;
using Renci.SshNet;
using Renci.SshNet.Common;
using Renci.SshNet.Messages.Transport;

namespace SafeCode.Core;

public sealed partial class SshSession
{
    private readonly object cloudCliForwardGate = new();
    private CloudCliForward? cloudCliForward;
    private bool cloudCliForwardClosed;

    public Task<uint> ForwardCloudCliAsync(CancellationToken ct = default)
    {
        CloudCliForward tunnel;
        lock (cloudCliForwardGate)
        {
            ObjectDisposedException.ThrowIf(cloudCliForwardClosed, this);
            var pin = trustedKey;
            if (connection == null || pin == null)
                throw new InvalidOperationException("请先连接并验证服务器身份。");
            var settings = connection;
            string origin = Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(
                $"{settings.Host.ToLowerInvariant()}:{settings.Port}|{Fingerprint}|{settings.Username}")));
            tunnel = cloudCliForward ??= new CloudCliForward(Path.Combine(dataDirectory, "cloudcli-browser-ports"), origin, () =>
                NewPinnedConnection(settings, pin));
        }
        return tunnel.OpenAsync(ct);
    }

    private void CloseCloudCliForward()
    {
        CloudCliForward? tunnel;
        lock (cloudCliForwardGate)
        {
            cloudCliForwardClosed = true;
            tunnel = cloudCliForward;
            cloudCliForward = null;
        }
        tunnel?.Dispose();
    }

    private sealed class CloudCliForward(string portDirectory, string origin, Func<SshClient> newConnection) : IDisposable
    {
        private readonly object state = new();
        private readonly SemaphoreSlim changes = new(1, 1);
        private readonly CancellationTokenSource lifetime = new();
        private SshClient? transport;
        private ForwardedPortLocal? forward;
        private uint browserPort;
        private Task? recovery;

        public async Task<uint> OpenAsync(CancellationToken ct)
        {
            using var operation = CancellationTokenSource.CreateLinkedTokenSource(ct, lifetime.Token);
            await changes.WaitAsync(operation.Token).ConfigureAwait(false);
            try
            {
                uint port = await EnsureForwardAsync(operation.Token).ConfigureAwait(false);
                if (recovery is null || recovery.IsCompleted)
                    recovery = Task.Run(RecoverAsync);
                return port;
            }
            finally { changes.Release(); }
        }

        private async Task<uint> EnsureForwardAsync(CancellationToken ct)
        {
            lock (state)
            {
                ct.ThrowIfCancellationRequested();
                if (transport?.IsConnected == true && forward?.IsStarted == true)
                    return browserPort;
            }
            CloseTransport();
            using var deadline = CancellationTokenSource.CreateLinkedTokenSource(ct);
            deadline.CancelAfter(TimeSpan.FromSeconds(12));
            var next = newConnection();
            ForwardedPortLocal? listener = null;
            try
            {
                await next.ConnectAsync(deadline.Token).ConfigureAwait(false);
                // Keep the same browser origin when the dedicated connection needs recovery.
                listener = await Task.Run(() => OpenListener(next, deadline.Token), deadline.Token).ConfigureAwait(false);
                lock (state)
                {
                    deadline.Token.ThrowIfCancellationRequested();
                    transport = next;
                    forward = listener;
                    return browserPort = listener.BoundPort;
                }
            }
            catch
            {
                DisposeMountResource(listener);
                DisposeMountResource(next);
                throw;
            }
        }

        private ForwardedPortLocal OpenListener(SshClient client, CancellationToken ct)
        {
            Directory.CreateDirectory(portDirectory);
            string savedPath = Path.Combine(portDirectory, origin);
            uint savedPort = browserPort;
            if (savedPort == 0 && File.Exists(savedPath) &&
                (!uint.TryParse(File.ReadAllText(savedPath), out savedPort) || savedPort is <41000 or >=45000))
                throw new IOException("CloudCLI 网页的本地端口记录无效。");
            uint offset = BinaryPrimitives.ReadUInt32BigEndian(Convert.FromHexString(origin)) % 4000;
            for (uint i = 0; i < 4000; i++)
            {
                ct.ThrowIfCancellationRequested();
                uint port = savedPort != 0 ? savedPort : 41000 + (offset + i) % 4000;
                string number = port.ToString(System.Globalization.CultureInfo.InvariantCulture);
                if (!Claim(Path.Combine(portDirectory, number), origin))
                {
                    if (savedPort != 0) throw new IOException("CloudCLI 网页的本地端口已分配给其他服务器。");
                    continue;
                }
                var candidate = new ForwardedPortLocal("127.0.0.1", port, "127.0.0.1", 3001);
                try
                {
                    client.AddForwardedPort(candidate);
                    candidate.Start();
                    if (!Claim(savedPath, number))
                        throw new IOException("另一个 SafeCode 窗口正在打开该服务器的 CloudCLI 网页。");
                    return candidate;
                }
                catch (SocketException error) when (savedPort == 0 &&
                    error.SocketErrorCode is SocketError.AddressAlreadyInUse or SocketError.AccessDenied)
                {
                    client.RemoveForwardedPort(candidate);
                    candidate.Dispose();
                }
                catch
                {
                    candidate.Dispose();
                    throw;
                }
            }
            throw new IOException("本机没有可用于 CloudCLI 网页的空闲端口。");
        }

        // Each origin owns its browser storage even while its tunnel is closed.
        private static bool Claim(string path, string value)
        {
            if (!File.Exists(path))
            {
                string temporary = path + "." + Guid.NewGuid().ToString("N");
                try
                {
                    File.WriteAllText(temporary, value);
                    try { File.Move(temporary, path); }
                    catch (IOException) when (File.Exists(path)) { }
                }
                finally { File.Delete(temporary); }
            }
            return File.ReadAllText(path) == value;
        }

        private async Task RecoverAsync()
        {
            using var timer = new PeriodicTimer(TimeSpan.FromSeconds(3));
            try
            {
                while (await timer.WaitForNextTickAsync(lifetime.Token).ConfigureAwait(false))
                {
                    if (!await changes.WaitAsync(0, lifetime.Token).ConfigureAwait(false))
                        continue;
                    try { await EnsureForwardAsync(lifetime.Token).ConfigureAwait(false); }
                    catch (Exception error) when (error is SshAuthenticationException or
                        SshConnectionException { DisconnectReason: DisconnectReason.HostKeyNotVerifiable }) { return; }
                    catch (OperationCanceledException) when (!lifetime.IsCancellationRequested) { }
                    catch (Exception error) when (SshRoute.IsNetworkFailure(error) || error is IOException) { }
                    finally { changes.Release(); }
                }
            }
            catch (OperationCanceledException) when (lifetime.IsCancellationRequested) { }
            catch (ObjectDisposedException) when (lifetime.IsCancellationRequested) { }
        }

        private void CloseTransport()
        {
            SshClient? oldTransport;
            ForwardedPortLocal? oldForward;
            lock (state)
            {
                oldTransport = transport;
                oldForward = forward;
                transport = null;
                forward = null;
            }
            DisposeMountResource(oldForward);
            DisposeMountResource(oldTransport);
        }

        public void Dispose()
        {
            lifetime.Cancel();
            CloseTransport();
        }
    }
}
