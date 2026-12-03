using System.Windows;
namespace SafeCode.Desktop;
public partial class App : Application
{
    // All UI modes and Windows sessions share one machine-wide instance.
    private const string SingleInstanceMutexName = @"Global\SafeCode.Desktop.SingleInstance";
    private System.Threading.Mutex? singleInstance;
    private bool ownsSingleInstance;
    private readonly CancellationTokenSource trialStop = new();
    protected override async void OnStartup(StartupEventArgs e)
    {
        if(e.Args.Length==2&&e.Args[0]=="--host-bridge-install"){ShutdownMode=ShutdownMode.OnExplicitShutdown;int code=await HostBridgeInstaller.RunAsync(e.Args[1]);Shutdown(code);return;}
        DispatcherUnhandledException += (_, exception) => {
            string dir=System.IO.Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"SafeCode");System.IO.Directory.CreateDirectory(dir);
            System.IO.File.WriteAllText(System.IO.Path.Combine(dir,"last-error.txt"),exception.Exception.ToString());
        };
        string? trialCode = null;
        if (e.Args.FirstOrDefault() == "--website-trial")
        {
            const string prefix = "safecode://trial/open/";
            string url = e.Args.Length == 2 ? e.Args[1] : "";
            trialCode = url.StartsWith(prefix, StringComparison.Ordinal) ? url[prefix.Length..] : null;
            if (!WebsiteTrialPipe.Valid(trialCode)) { Shutdown(); return; }
        }
        if (!TryAcquireSingleInstance())
        {
            try
            {
                var deadline = Environment.TickCount64 + 8000;
                do
                {
                    if (await WebsiteTrialPipe.TryDeliverAsync(trialCode)) { Shutdown(); return; }
                    // The previous window may have completed its normal shutdown meanwhile.
                    if (TryAcquireSingleInstance()) break;
                } while (Environment.TickCount64 < deadline);
            }
            catch (Exception error) when (error is System.IO.IOException or UnauthorizedAccessException or OperationCanceledException) { }
            if (!ownsSingleInstance)
            {
                MessageBox.Show("已有 SafeCode 未能响应。请从右下角托盘显示主窗口。若刚升级或曾右键以管理员身份启动，请从原托盘安全退出，再双击桌面图标或重新点击官网试用。", "Safe Code");
                Shutdown();
                return;
            }
        }
        base.OnStartup(e);
        if(e.Args.Length>=3&&e.Args[0]=="--acceptance")System.IO.File.WriteAllText(e.Args[2]+".stage.log","启动\n");
        var window = new MainWindow(e.Args); MainWindow = window; window.Show();
        if (trialCode != null) window.ReceiveWebsiteTrial(trialCode);
        try { await WebsiteTrialPipe.ListenAsync(code => Dispatcher.InvokeAsync(() => window.ActivateFromLaunch(code)).Task, trialStop.Token); }
        catch (OperationCanceledException) when (trialStop.IsCancellationRequested) { }
    }
    protected override void OnExit(ExitEventArgs e)
    {
        trialStop.Cancel();
        try
        {
            if (ownsSingleInstance) singleInstance?.ReleaseMutex();
        }
        finally
        {
            ownsSingleInstance = false;
            singleInstance?.Dispose();
            singleInstance = null;
            base.OnExit(e);
        }
    }

    private bool TryAcquireSingleInstance()
    {
        try
        {
            singleInstance = new System.Threading.Mutex(false, SingleInstanceMutexName);
            try
            {
                ownsSingleInstance = singleInstance.WaitOne(0);
            }
            catch (System.Threading.AbandonedMutexException)
            {
                // Windows grants ownership when the previous owner exited unexpectedly.
                ownsSingleInstance = true;
            }
        }
        catch (UnauthorizedAccessException)
        {
            // Another Windows account or elevated instance owns the global mutex.
            // Do not bypass it by creating a different lock.
            ownsSingleInstance = false;
        }

        if (!ownsSingleInstance)
        {
            singleInstance?.Dispose();
            singleInstance = null;
        }
        return ownsSingleInstance;
    }
}
