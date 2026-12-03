using Microsoft.AspNetCore.Http;
using System.Security.Cryptography;
using System.Security.Cryptography.X509Certificates;
using System.Net;
using System.Net.Sockets;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using SafeCode.Core;
using Microsoft.AspNetCore.Builder;
using Microsoft.AspNetCore.Hosting;
using Microsoft.Extensions.Logging;
namespace SafeCode.Desktop;
internal static class MacSelfTest
{
    private static void CheckSavedLoginProfiles()
    {
        string directory = Directory.CreateTempSubdirectory().FullName;
        try
        {
            string path = Path.Combine(directory, "profiles.aes");
            var store = new SavedLoginStore(path, LocalSecrets.Protect, LocalSecrets.Unprotect);
            var first = new ConnectionSettings("first.example", "dev", "fixture-one", 22);
            var second = new ConnectionSettings("second.example", "dev", "fixture-two", 2222);
            var altUser = first with { Username = "Dev", Password = "fixture-three" };
            var altPort = first with { Port = 2222 };
            File.WriteAllBytes(path, LocalSecrets.Protect(JsonSerializer.SerializeToUtf8Bytes(first, JsonDefaults.Options)));
            if (store.Load() != first || store.List().Length != 1) throw new Exception("旧登录记录未迁入。");
            foreach (var settings in new[] { second, altUser, altPort, first }) store.Save(settings);
            if (store.List().Length != 4 || store.Load() != first || store.Find("SECOND.EXAMPLE", "dev", 2222) != second ||
                store.Find(first.Host, "Dev", 22) != altUser || store.Find(first.Host, "dev", 2222) != altPort)
                throw new Exception("服务器切换或去重错误。");
            var replaced = first with { Host = "new.example", Password = "fixture-new" };
            store.Save(replaced, first);
            string metadata = JsonSerializer.Serialize(store.List(), JsonDefaults.Options);
            if (metadata.Contains("password", StringComparison.OrdinalIgnoreCase) || metadata.Contains("fixture") ||
                store.List().Length != 4 || store.Load() != replaced)
                throw new Exception("服务器列表或入口迁移错误。");
            var legacy = JsonSerializer.Deserialize<ConnectionSettings>(LocalSecrets.Unprotect(File.ReadAllBytes(path)), JsonDefaults.Options);
            if (legacy != replaced) throw new Exception("旧客户端无法读取当前登录记录。");
            File.WriteAllBytes(path, [1, 2, 3]);
            if (store.Load() != first || store.List().Length != 4) throw new Exception("多服务器登录备份恢复失败。");
        }
        finally { Directory.Delete(directory, true); }
    }

    public static async Task RunAsync()
    {
        LocalSecrets.Initialize(RandomNumberGenerator.GetBytes(32));byte[] plain=Encoding.UTF8.GetBytes("fixture-password-not-a-real-secret");byte[] cipher=LocalSecrets.Protect(plain);
        if(!LocalSecrets.Unprotect(cipher).SequenceEqual(plain))throw new Exception("加密保存往返失败。");
        cipher[^1]^=1;try{LocalSecrets.Unprotect(cipher);throw new Exception("接受了被改写的密文。");}catch(CryptographicException){}
        CheckSavedLoginProfiles();
        if(MacClients.Quote("a'b")!="'a'\\''b'")throw new Exception("Shell 参数转义失败。");
        string Feed(string suffix)=>JsonSerializer.Serialize(new{tag_name="Beta-0.4.4.2",draft=false,prerelease=true,assets=new[]{new{name="SafeCode-Beta-0.4.4.2-"+suffix,browser_download_url="https://github.com/Muchuaner/safe-code/releases/download/Beta-0.4.4.2/SafeCode-Beta-0.4.4.2-"+suffix,digest="sha256:"+new string('a',64),size=123}}});
        using(var win=JsonDocument.Parse(Feed("Setup-x64.exe")))if(ClientServices.ParseRelease(win.RootElement,"Beta-0.4.4.1","macOS-arm64.dmg").CanInstall)throw new Exception("Mac 更新误选 Windows 安装包。");
        using(var mac=JsonDocument.Parse(Feed("macOS-arm64.dmg")))if(!ClientServices.ParseRelease(mac.RootElement,"Beta-0.4.4.1","macOS-arm64.dmg").CanInstall||ClientServices.ParseRelease(mac.RootElement,"Beta-0.4.4.1","macOS-x64.dmg").CanInstall)throw new Exception("架构筛选失败。");
        var catalog=JsonNode.Parse("""
            [
                {"id":"default","display_name":"Default (recommended)","desktop_model_id":"safecode-cloudcli-default"},
                {"id":"opus","display_name":"Opus","anthropic_family_tier":"opus","behaves_as":"claude-fixture-opus",
                 "supported_effort_levels":["max","low","ultracode"],"supports_1m":true,
                 "desktop_model_id":"safecode-cloudcli-opus","desktop_ultracode_model_id":"safecode-ultracode/opus","ultracode_supports_1m":true},
                {"id":"vendor/custom-model","supported_effort_levels":["high","low"]},
                {"id":"opusplan","desktop_model_id":"safecode-cloudcli-opusplan"},
                {"id":"claude-fixture-classifier","auto_mode_classifier":true}
            ]
            """)!.AsArray();
        var (models,classifier)=DesktopKeyAccess.ReadModelCatalog(catalog);
        string[] names=["safecode-cloudcli-default","safecode-cloudcli-opus","safecode-ultracode/opus",
            "vendor/custom-model","safecode-cloudcli-opusplan"];
        if(!models.Select(model=>(string?)model?["name"]).SequenceEqual(names)||
           (string?)models[1]!["maxEffort"]!="max"||(bool?)models[1]!["supports1m"]!=true||
           (string?)models[2]!["maxEffort"]!="xhigh"||(bool?)models[2]!["supports1m"]!=true||
           (string?)models[1]!["behavesAs"]!="claude-fixture-opus"||models[2]!["behavesAs"] is not null||
           (string?)models[3]!["maxEffort"]!="high"||classifier!="claude-fixture-classifier")
            throw new Exception("Claude Desktop API Key 模型、思考强度或分类器配置错误。");
        using(var transport=DesktopKeyAccess.RemoteHandler(new("https://gateway.example",new string('0',64),new string('a',43))))
            if(transport.UseProxy)throw new Exception("固定证书网关不应经过系统代理的 CONNECT 隧道。");
        foreach(var (status,body,expected) in new (HttpStatusCode,string,string)[]
        {
            (HttpStatusCode.NotFound,"<html>route not found</html>","找不到 CloudCLI 模型目录"),
            (HttpStatusCode.ServiceUnavailable,"<html>upstream busy</html>","网关或其上游暂不可用"),
            (HttpStatusCode.ServiceUnavailable,"""{"error":{"code":"cloudcli_model_catalog_unavailable"}}""","暂时无法读取 CloudCLI 模型目录"),
            (HttpStatusCode.ServiceUnavailable,"""{"error":{"code":"cloudcli_not_configured"}}""","尚未配置 CloudCLI 后端"),
            (HttpStatusCode.ServiceUnavailable,"""{"error":{"code":"cloudcli_backend_key_rejected"}}""","后端 API Key"),
            (HttpStatusCode.ServiceUnavailable,"""{"error":{"code":"cloudcli_web_auth_unavailable"}}""","网页授权不可用"),
            (HttpStatusCode.ServiceUnavailable,"""{"error":{"message":"请先在当前 VPS 配置 CloudCLI 后端。Safe Code 的 Claude Desktop 接入需要 CloudCLI。"}}""","尚未配置 CloudCLI 后端"),
            (HttpStatusCode.Forbidden,"""{"error":{"code":"public_gateway_disabled"}}""","公网网关未启用"),
            (HttpStatusCode.Unauthorized,"{}","已过期或已撤销"),
        })
        {
            using var rejected=new HttpResponseMessage(status){Content=new StringContent(body)};
            var error=await DesktopKeyAccess.ModelCatalogErrorAsync(rejected,CancellationToken.None);
            if(error.StatusCode!=status||!error.Message.Contains(expected,StringComparison.Ordinal))
                throw new Exception("模型目录验证未保留错误类型。");
        }
        Console.WriteLine("MAC_GATEWAY_MODEL_CATALOG_ERRORS_DISTINCT_OK");
        Console.WriteLine("MAC_PINNED_GATEWAY_DIRECT_TRANSPORT_OK");
        var setupFailure=new SshSetupConnectionException("上传部署模块",new SocketException((int)SocketError.ConnectionReset));
        if(!ConnectionErrors.CanRetry(setupFailure)||!ConnectionErrors.Describe(setupFailure).Contains("SSH 已通过认证",StringComparison.Ordinal)
            || DiagnosticTrace.ErrorKind(setupFailure)!="network_error")
            throw new Exception("SSH 认证后断开仍被显示为登录前连接失败。");
        Console.WriteLine("MAC_SSH_AUTHENTICATED_FAILURE_DISTINCT_OK");
        Console.WriteLine("MAC_CLAUDE_PROFILE_CHAT_AND_CLASSIFIER_CONFIGURATION_OK");
        var stopScope = Guid.NewGuid();
        var stopStart = DateTimeOffset.UtcNow;
        var stopTranscript = Path.GetTempFileName();
        try
        {
            string StopRecord(Guid session, DateTimeOffset timestamp, string role, string text) =>
                JsonSerializer.Serialize(new
                {
                    type = role, sessionId = session, timestamp,
                    message = new { role, content = new[] { new { type = "text", text } } }
                });
            const string marker = "[Request interrupted by user]";
            File.WriteAllLines(stopTranscript,
            [
                StopRecord(stopScope, stopStart.AddSeconds(-1), "user", marker),
                StopRecord(Guid.NewGuid(), stopStart, "user", marker),
                StopRecord(stopScope, stopStart, "assistant", marker)
            ]);
            if (DesktopKeyAccess.TranscriptHasInterrupt(stopTranscript, stopScope, stopStart))
                throw new Exception("无匹配的用户中断记录时不应停止云端任务。");
            File.AppendAllLines(stopTranscript, [StopRecord(stopScope, stopStart, "user", marker)]);
            if (!DesktopKeyAccess.TranscriptHasInterrupt(stopTranscript, stopScope, stopStart))
                throw new Exception("未识别当前会话的用户中断记录。");
            Console.WriteLine("MAC_CLAUDE_EXPLICIT_STOP_MARKER_OK");
        }
        finally
        {
            File.Delete(stopTranscript);
        }
        string profileTest = Directory.CreateTempSubdirectory("safecode-mac-profile-").FullName;
        try
        {
            string library = Path.Combine(profileTest, "configLibrary");
            string sealedId = Guid.NewGuid().ToString("D");
            string tokenId = Guid.NewGuid().ToString("D");
            string otherId = Guid.NewGuid().ToString("D");
            var meta = new JsonObject
            {
                ["appliedId"] = sealedId,
                ["entries"] = new JsonArray(
                    new JsonObject { ["id"] = sealedId, ["name"] = "SafeCode SSH" },
                    new JsonObject { ["id"] = tokenId, ["name"] = "SafeCode SSH" },
                    new JsonObject { ["id"] = otherId, ["name"] = "SafeCode SSH" })
            };
            var profile = new JsonObject
            {
                ["inferenceGatewayBaseUrl"] = "http://127.0.0.1:18899",
                ["inferenceGatewayApiKey"] = "__sealed__:v1:fixture-only",
                ["inferenceProvider"] = "gateway",
                ["inferenceGatewayAuthScheme"] = "bearer",
                ["inferenceCredentialKind"] = "static",
                ["deploymentDisplayName"] = "SafeCode"
            };
            void WriteProfile(string id) => DesktopKeyAccess.WriteProfileFile(
                Path.Combine(library,id+".json"), JsonSerializer.SerializeToUtf8Bytes(profile));
            WriteProfile(sealedId);
            profile["inferenceGatewayApiKey"] = "fixture-local-token";
            WriteProfile(tokenId);
            profile["inferenceGatewayBaseUrl"] = "https://other.example";
            WriteProfile(otherId);
            using var access = new DesktopKeyAccess(profileTest,LocalSecrets.Protect,LocalSecrets.Unprotect,library);
            string originalMeta = meta.ToJsonString();
            void SaveBetaState(string id, int port)
            {
                var state = new { Server = new { Host = "gateway.example" }, Id = id, Token = "fixture-local-token", Port = port };
                DesktopKeyAccess.WriteProfileFile(Path.Combine(profileTest,"desktop-ssh.aes"),
                    LocalSecrets.Protect(JsonSerializer.SerializeToUtf8Bytes(state)));
            }
            access.RemoveLegacyMacProfiles(meta,library);
            SaveBetaState(sealedId, 18900);
            access.RemoveLegacyMacProfiles(meta,library);
            if(meta.ToJsonString()!=originalMeta)throw new Exception("缺少匹配的本机状态时改动了旧配置。");
            SaveBetaState(tokenId, 18899);
            access.RemoveLegacyMacProfiles(meta,library);
            if((string?)meta["appliedId"]!=sealedId || meta["entries"]!.AsArray().Count!=2 ||
                meta["entries"]!.AsArray().Any(entry=>(string?)entry?["id"]==tokenId))
                throw new Exception("迁移明文配置时误动了同名加密配置。");
            SaveBetaState(sealedId, 18899);
            access.RemoveLegacyMacProfiles(meta,library);
            if ((string?)meta["appliedId"]!="" || (string?)meta["entries"]!.AsArray().Single()!["id"]!=otherId)
                throw new Exception("未迁移有匹配本机记录的加密 SSH 配置。");
            Console.WriteLine("MAC_LEGACY_SSH_PROFILE_MIGRATION_OK");

            var savedKey = new
            {
                Remote = new PublicGatewayTicket("https://gateway.example", new string('0',64), new string('a',43)),
                Local = "fixture-local-token", Port = 18899, Profile = tokenId, Previous = otherId
            };
            DesktopKeyAccess.WriteProfileFile(Path.Combine(profileTest,"desktop-key.state"),
                LocalSecrets.Protect(JsonSerializer.SerializeToUtf8Bytes(savedKey,new JsonSerializerOptions(JsonSerializerDefaults.Web))));
            string metaPath = Path.Combine(library,"_meta.json");
            string activePath = Path.Combine(library,tokenId+".json");
            string otherPath = Path.Combine(library,otherId+".json");
            string otherContents = File.ReadAllText(otherPath);
            meta["appliedId"] = otherId;
            DesktopKeyAccess.WriteProfileFile(metaPath,JsonSerializer.SerializeToUtf8Bytes(meta));
            try
            {
                DesktopKeyAccess.PrepareProfile(library,tokenId,18899,"fixture-local-token");
                throw new Exception("启动时接受了非当前 SafeCode 配置。");
            }
            catch(InvalidOperationException){}
            if (File.ReadAllText(otherPath)!=otherContents || JsonNode.Parse(File.ReadAllText(activePath))?["codeDefaultPermissionMode"]!=null)
                throw new Exception("打开 Claude Desktop 时改写了非当前 Safe Code 配置。");
            meta["appliedId"] = tokenId;
            meta["entries"]!.AsArray().Add(new JsonObject { ["id"] = tokenId, ["name"] = "SafeCode" });
            DesktopKeyAccess.WriteProfileFile(metaPath,JsonSerializer.SerializeToUtf8Bytes(meta));
            DesktopKeyAccess.PrepareProfile(library,tokenId,18899,"fixture-local-token");
            string prepared = File.ReadAllText(activePath);
            var preparedProfile = JsonNode.Parse(prepared);
            if ((string?)preparedProfile?["codeDefaultPermissionMode"]!="auto" ||
                (bool?)preparedProfile?["inferenceGatewayAutoModeServerChecks"] != false ||
                (bool?)preparedProfile?["autoModeEnabled"] != true ||
                (string?)preparedProfile?["inferenceGatewayApiKey"]!="fixture-local-token")
                throw new Exception("打开 Claude Desktop 前未保留原接入并设为 Auto。");
            DesktopKeyAccess.PrepareProfile(library,tokenId,18899,"fixture-local-token");
            if (File.ReadAllText(activePath)!=prepared)
                throw new Exception("重复打开 Claude Desktop 改写了相同配置。");
            Console.WriteLine("MAC_CLAUDE_LAUNCH_AUTO_DEFAULT_OK");
        }
        finally { Directory.Delete(profileTest, true); }
        using (var client = new HttpClient(new HistoryRetryFixture()) { BaseAddress = new Uri("https://history.invalid") })
        using (var history = await DesktopWebHistory.GetAsync(client,"/v1/desktop-history",false,CancellationToken.None))
        {
            if (history?.RootElement.GetProperty("developer").GetBoolean() != true)
                throw new Exception("历史同步重试后没有读到原响应。");
        }
        Console.WriteLine("MAC_HISTORY_RETRIES_TRANSIENT_READS_OK");
        CheckMirroredHistoryMigration();
        await CheckSelectedLegacyHistory();
        CheckColdLaunchRecoveredTurn();
        await CheckDeviceRecoveryAsync();
        await CheckHistoryPrefetchAsync();
        await CheckPartialHistoryAsync();
        await CheckKeyHistoryAsync();
        string fingerprint=new('A',64);
        var rdp=MacClients.FreeRdpArguments(new(22119,"fixture",fingerprint),new("workspace","fixture password"),
            new(2560,1600),RdpResizeMode.Dynamic,true);
        if(!rdp.Contains("/cert:deny,fingerprint:sha256:"+fingerprint)||!rdp.Contains("/p:fixture password")||
           !rdp.Contains("/f")||!rdp.Contains("+dynamic-resolution")||rdp.Any(a=>a.StartsWith("/smart-sizing")))
            throw new Exception("Mac RDP 指纹和动态分辨率参数错误。");
        try{MacClients.FreeRdpArguments(new(22119,"fixture",null),new("workspace","fixture password"),new(1920,1080),RdpResizeMode.Scale,false);throw new Exception("Mac RDP 未拦截缺失证书指纹。");}catch(InvalidOperationException){}
        var scaledFreeRdp=MacClients.FreeRdpArguments(new(22119,"fixture",fingerprint),new("workspace","fixture password"),
            new(1920,1080),RdpResizeMode.Scale,false);
        if(!scaledFreeRdp.Contains("/smart-sizing")||scaledFreeRdp.Contains("+dynamic-resolution")||scaledFreeRdp.Contains("/f"))
            throw new Exception("Mac RDP 固定分辨率缩放参数错误。");
        Console.WriteLine("MAC_RDP_PINNED_CERTIFICATE_AND_DISPLAY_MODES_OK");

        var desktop = new MacClients.DesktopEndpoint("203.0.113.24", 3389, "workspace", fingerprint);
        var dynamicPublic = MacClients.DesktopSettings(desktop, new(2560,1600), RdpResizeMode.Dynamic, true);
        if (!dynamicPublic.Contains("full address:s:203.0.113.24:3389") || !dynamicPublic.Contains("username:s:workspace") ||
            !dynamicPublic.Contains("screen mode id:i:2") || !dynamicPublic.Contains("dynamic resolution:i:1") ||
            dynamicPublic.Any(line => line.Contains("fixture password", StringComparison.Ordinal)))
            throw new Exception("Mac 公网 RDP 地址、凭据或动态分辨率参数错误。");
        var scaledPublic = MacClients.DesktopSettings(desktop, new(1920,1080), RdpResizeMode.Scale, false);
        if (!scaledPublic.Contains("smart sizing:i:1") || !scaledPublic.Contains("dynamic resolution:i:0") || !scaledPublic.Contains("screen mode id:i:1"))
            throw new Exception("Mac RDP 固定分辨率缩放参数错误。");
        Console.WriteLine("MAC_PUBLIC_RDP_SETTINGS_OK");

        // Verify RDP HiDPI display preferences, Retina 5K/14" scaling, SDL3 hints, keyboard modes, and .rdp generation.
        if(!RdpDisplayConstants.IsSupportedResolution(1440,900)||!RdpDisplayConstants.IsSupportedResolution(1512,982))throw new Exception("高分屏分辨率列表缺失。");
        if(!ClientPreferences.Resolutions.Contains(new(1440,900))||!ClientPreferences.Resolutions.Contains(new(1512,982))||!ClientPreferences.Resolutions.Contains(new(2560,1440))||!ClientPreferences.Resolutions.Contains(new(2560,1600)))throw new Exception("客户端分辨率列表不完整。");
        if(!RdpDisplayConstants.IsSupportedScale(100)||!RdpDisplayConstants.IsSupportedScale(150)||!RdpDisplayConstants.IsSupportedScale(200)||RdpDisplayConstants.IsSupportedScale(125))throw new Exception("远端缩放校验异常。");
        string tempDir=Path.Combine(Path.GetTempPath(),"safecode-rdp-selftest-"+Guid.NewGuid().ToString("N"));
        try
        {
            var prefs=new RdpDisplayPreferences(tempDir);
            if(prefs.HasSavedPreferences||prefs.ReadMode()!=RdpDisplayConstants.DefaultMode||prefs.ReadFullscreen()||prefs.ReadRemoteScale()!=RdpDisplayConstants.DefaultRemoteScale||prefs.ReadKeyboardMode()!=RdpDisplayConstants.DefaultKeyboardMode||prefs.ReadClientPreference()!=RdpClientPreference.Auto)throw new Exception("默认 RDP 显示配置异常。");
            prefs.Save(RdpResizeMode.Dynamic,true,200,RdpKeyboardMode.SwapCmdCtrl,RdpClientPreference.WindowsApp);
            if(!prefs.HasSavedPreferences||prefs.ReadMode()!=RdpResizeMode.Dynamic||!prefs.ReadFullscreen()||prefs.ReadRemoteScale()!=200||prefs.ReadKeyboardMode()!=RdpKeyboardMode.SwapCmdCtrl||prefs.ReadClientPreference()!=RdpClientPreference.WindowsApp)throw new Exception("RDP 显示配置持久化往返失败。");
            try{prefs.Save(RdpResizeMode.Scale,false,175);throw new Exception("接受了非法远端缩放值。");}catch(ArgumentException){}
            var env=new Dictionary<string,string?>();
            RdpLaunchBuilder.ApplyFreeRdpEnvironment(env,tempDir,macOsOverride:true);
            string sdlConfigPath=Path.Combine(env["XDG_CONFIG_HOME"]!,"freerdp","sdl-freerdp.json");
            if(!File.Exists(sdlConfigPath))throw new Exception("未生成 sdl-freerdp.json 配置。");
            using var sdlCfg=JsonDocument.Parse(File.ReadAllText(sdlConfigPath));
            var mask=sdlCfg.RootElement.GetProperty("SDL_KeyModMask");
            if(mask.GetArrayLength()!=1||mask[0].GetString()!="SDL_KMOD_NONE")throw new Exception("sdl-freerdp 热键屏蔽配置异常。");
            if(!sdlCfg.RootElement.GetProperty("UseLocalMouseScrollDirection").GetBoolean())throw new Exception("sdl-freerdp 未启用本机滚轮方向配置。");
            if(env.ContainsKey("SDL_TRACKPAD_IS_TOUCH_ONLY")||env.ContainsKey("SDL_TOUCH_MOUSE_EVENTS"))throw new Exception("不得覆盖 FreeRDP 3.33 强校验的 SDL_SetHint 环境变量。");
            if(env["SDL_RENDER_VSYNC"]!="0"||env["SDL_MAC_PRESS_AND_HOLD"]!="0"||env["SDL_MAC_OPTION_AS_ALT"]!="both"||env["SDL_MAC_CTRL_CLICK_EMULATE_RIGHT_CLICK"]!="0"||env["SDL_MAC_SCROLL_MOMENTUM"]!="0"||env["SDL_MOUSE_FOCUS_CLICKTHROUGH"]!="1"||env["SDL_VIDEO_MAC_FULLSCREEN_SPACES"]!="1"||env["SDL_VIDEO_MAC_FULLSCREEN_MENU_VISIBILITY"]!="1"||env["SDL_VIDEO_MINIMIZE_ON_FOCUS_LOSS"]!="0")throw new Exception("macOS SDL3 输入优化环境变量缺失。");
        }
        finally{if(Directory.Exists(tempDir))Directory.Delete(tempDir,true);}

        var account=new AccountInfo("workspace","secret-pass-1234");
        var tlsEndpoint=new RemoteDesktopConnection(45123,"0123456789abcdef0123",fingerprint);
        var scaleArgs1x=RdpLaunchBuilder.BuildFreeRdpArguments(tlsEndpoint,account,1440,900,RdpResizeMode.Scale,false,"Safe Code · 远程桌面",100,null,RdpKeyboardMode.CmdToCtrl,macOsOverride:true);
        if(!scaleArgs1x.Contains("/size:1440x900")||!scaleArgs1x.Contains("/bpp:32")||!scaleArgs1x.Contains("/gfx")||!scaleArgs1x.Contains("+rfx")||!scaleArgs1x.Contains("/smart-sizing")||scaleArgs1x.Contains("+dynamic-resolution")||!scaleArgs1x.Contains("/clipboard:direction-to:all")||!scaleArgs1x.Contains("+fonts")||!scaleArgs1x.Contains("-grab-keyboard")||!scaleArgs1x.Contains("/kbd:layout:0x00000409,remap:0x15b=0x1d,remap:0x15c=0x1d")||!scaleArgs1x.Contains("/sec:tls")||!scaleArgs1x.Contains("/cert:deny,fingerprint:sha256:"+fingerprint)||scaleArgs1x.Contains("/f"))throw new Exception("macOS CmdToCtrl Scale 模式 FreeRDP 参数错误。");
        var swapArgs=RdpLaunchBuilder.BuildFreeRdpArguments(tlsEndpoint,account,1440,900,RdpResizeMode.Scale,false,"Safe Code · 远程桌面",100,null,RdpKeyboardMode.SwapCmdCtrl,macOsOverride:true);
        if(!swapArgs.Contains("/kbd:layout:0x00000409,remap:0x15b=0x1d,remap:0x15c=0x1d,remap:0x1d=0x15b"))throw new Exception("SwapCmdCtrl 键盘映射参数错误。");
        var stdArgs=RdpLaunchBuilder.BuildFreeRdpArguments(tlsEndpoint,account,1440,900,RdpResizeMode.Scale,false,"Safe Code · 远程桌面",100,null,RdpKeyboardMode.Standard,macOsOverride:true);
        if(!stdArgs.Contains("/kbd:layout:0x00000409")||stdArgs.Any(a=>a.Contains("remap:")))throw new Exception("Standard 键盘模式不应含 remap。");
        var display5k=new HostDisplayMetrics(2560,1440,5120,2880,2.0);
        var scaleArgs5k=RdpLaunchBuilder.BuildFreeRdpArguments(tlsEndpoint,account,1440,900,RdpResizeMode.Scale,false,"Safe Code · 远程桌面",100,display5k,RdpKeyboardMode.CmdToCtrl,macOsOverride:true);
        if(!scaleArgs5k.Contains("/size:2880x1800")||!scaleArgs5k.Contains("/smart-sizing:1440x900")||scaleArgs5k.Contains("+dynamic-resolution"))throw new Exception("5K Retina Scale 模式 FreeRDP 参数未按 2x 放大窗口。");
        var display14=new HostDisplayMetrics(1512,982,3024,1964,2.0);
        var scaleArgs14=RdpLaunchBuilder.BuildFreeRdpArguments(tlsEndpoint,account,1440,900,RdpResizeMode.Scale,false,"Safe Code · 远程桌面",100,display14);
        if(!scaleArgs14.Contains("/smart-sizing:1440x900")||scaleArgs14.Contains("/size:2880x1800"))throw new Exception("14 寸 Retina 屏幕未按可用边界安全限幅。");
        var dynArgs200=RdpLaunchBuilder.BuildFreeRdpArguments(tlsEndpoint,account,1440,900,RdpResizeMode.Dynamic,false,"Safe Code · 远程桌面",200,display5k);
        if(!dynArgs200.Contains("/size:2880x1800")||!dynArgs200.Contains("+dynamic-resolution")||dynArgs200.Any(a=>a.StartsWith("/smart-sizing")))throw new Exception("Retina Dynamic 200% 模式 FreeRDP 物理尺寸错误。");
        var dynArgs=RdpLaunchBuilder.BuildFreeRdpArguments(new RemoteDesktopConnection(45123,"0123456789abcdef0123",null),account,1512,982,RdpResizeMode.Dynamic,true);
        if(!dynArgs.Contains("+dynamic-resolution")||dynArgs.Contains("/smart-sizing")||!dynArgs.Contains("/f")||!dynArgs.Contains("/cert:ignore"))throw new Exception("Dynamic 模式 FreeRDP 参数错误。");
        if(OperatingSystem.IsMacOS()&&HostDisplayMetrics.DetectPrimary() is not { LogicalWidth: > 0, PhysicalWidth: > 0, ScaleFactor: >= 1.0 })throw new Exception("macOS 主显示器缩放探测失败。");
        try{RdpLaunchBuilder.BuildFreeRdpArguments(tlsEndpoint,new AccountInfo("bad\nuser","p"),1440,900,RdpResizeMode.Scale,false);throw new Exception("未拦截含换行符凭据。");}catch(InvalidOperationException){}
        string rdpText=RdpLaunchBuilder.BuildRdpFileContent(tlsEndpoint,account,1440,900,RdpResizeMode.Scale,true);
        if(!rdpText.Contains("smart sizing:i:1")||!rdpText.Contains("dynamic resolution:i:0")||!rdpText.Contains("screen mode id:i:2")||!rdpText.Contains("desktopwidth:i:1440"))throw new Exception(".rdp 文件生成内容错误。");
        Console.WriteLine("MAC_AES_GCM_TAMPER_SHELL_QUOTING_AND_PLATFORM_UPDATE_SELECTION_OK");
        string folder=Directory.CreateTempSubdirectory("safecode-host-resume-").FullName;
        try
        {
            var saved=new GatewayPreference(true,"vps.example",2222,"operator","SHA256:fixture");
            var settings=new ConnectionSettings("vps.example","operator","fixture",2222);
            string preference=Path.Combine(folder,"host-control-resume.aes");
            var bytes=JsonSerializer.SerializeToUtf8Bytes(new{Server=saved,WorkspaceUser="work",Alias="fixture",Client=new string('a',20)});
            DesktopKeyAccess.WriteProfileFile(preference,LocalSecrets.Protect(bytes));
            using var host=new MacHostControl(folder);
            if(!host.CanResume(settings)||host.CanResume(settings with{Port=22})||
                host.CanResume(settings with{Username="another"})||host.CanResume(settings with{Host="different.example"})||
                saved.Matches(settings,"SHA256:different"))
                throw new Exception("本机控制的恢复范围有误。");
            await host.SuspendAsync(CancellationToken.None);
            if(!host.CanResume(settings))throw new Exception("安全退出丢失本机控制恢复设置。");
            await host.DisableAsync(CancellationToken.None);
            if(host.CanResume(settings)||File.Exists(preference))throw new Exception("停用后保留了本机控制授权。");
            Console.WriteLine("MAC_HOST_CONTROL_RESUME_SCOPE_AND_OPT_OUT_OK");
        }
        finally{Directory.Delete(folder,true);}
    }

    private static async Task CheckSelectedLegacyHistory()
    {
        string directory = Directory.CreateTempSubdirectory("safecode-legacy-history-").FullName;
        try
        {
            string account = Guid.NewGuid().ToString(), organization = Guid.NewGuid().ToString();
            string root = Path.Combine(directory, "claude-code-sessions", account);
            string legacy = Path.Combine(root, "00000000-0000-0000-0000-000000000001");
            string current = Path.Combine(root, organization);
            Directory.CreateDirectory(Path.Combine(legacy, "imported-staging"));
            File.WriteAllText(Path.Combine(directory, "config.json"), JsonSerializer.Serialize(new { lastKnownAccountUuid = account }));
            var ids = Enumerable.Range(0, 7).Select(_ => Guid.NewGuid().ToString()).ToArray();
            string FileFor(string dir, string id) => Path.Combine(dir, $"local_{id}.json");
            string transcript = Path.Combine(legacy, "imported-staging", "old.jsonl");
            File.WriteAllText(transcript, "fixture transcript");
            foreach (string id in ids)
                File.WriteAllText(FileFor(legacy,id), JsonSerializer.Serialize(new {
                    title = id, cliSessionId = id, stagedTranscriptPath = id == ids[0] ? transcript : null }));
            var original = File.ReadAllBytes(FileFor(legacy,ids[0]));
            File.WriteAllText(Path.Combine(directory, "desktop-history-organization"), organization);
            using var access = new DesktopKeyAccess(directory, LocalSecrets.Protect, LocalSecrets.Unprotect, Path.Combine(directory, "configLibrary"));
            async Task<DesktopLegacyHistory.Listing> List() => (DesktopLegacyHistory.Listing)await access.LegacyHistoryAsync(null, [], CancellationToken.None);
            async Task<DesktopLegacyHistory.Result> Restore(string context, string[] selection) =>
                (DesktopLegacyHistory.Result)await access.LegacyHistoryAsync(context, selection, CancellationToken.None);
            var list = await List();
            if (list.Context == null || list.Sessions.Count != 7) throw new Exception("旧会话列表与原目录不一致。");
            var restored = await Restore(list.Context, ids[..2]);
            var recovered = JsonNode.Parse(File.ReadAllText(FileFor(current,ids[0])))!;
            var staged = recovered["stagedTranscriptPath"]!.GetValue<string>();
            if (restored.Restored != 2 || restored.Skipped != 0 || (string?)recovered["permissionMode"] != "auto" || Path.GetDirectoryName(staged) != Path.Combine(current,"imported-staging") ||
                File.ReadAllText(staged) != File.ReadAllText(transcript) || !original.SequenceEqual(File.ReadAllBytes(FileFor(legacy,ids[0]))) ||
                File.Exists(FileFor(current,ids[2])) || (await List()).Sessions.Count != 5)
                throw new Exception("选定会话、暂存记录或原文件恢复结果错误。");
            File.WriteAllText(FileFor(current,ids[1]), "existing");
            if ((await Restore(list.Context, ids[..2])).Skipped != 2 ||
                File.ReadAllText(FileFor(current,ids[1])) != "existing") throw new Exception("重复恢复覆盖已有会话。");
            File.WriteAllText(Path.Combine(directory, "config.json"), JsonSerializer.Serialize(new { lastKnownAccountUuid = Guid.NewGuid() }));
            try { await Restore(list.Context, [ids[2]]); }
            catch (InvalidOperationException)
            {
                Console.WriteLine("LEGACY_HISTORY_SEVEN_LISTED_TWO_RESTORED_ACCOUNT_CHANGE_REJECTED");
                return;
            }
            throw new Exception("账户切换后仍恢复了旧选择。");
        }
        finally { Directory.Delete(directory, true); }
    }

    private static void CheckMirroredHistoryMigration()
    {
        using var directory = new TempMirrorDirectory();
        var scope = Guid.NewGuid().ToString("D");
        var staged = Path.Combine(directory.Path,scope+".jsonl");
        var meta = Path.Combine(directory.Path,"local_"+scope+".json");
        string user = Guid.NewGuid().ToString("D"), tool = Guid.NewGuid().ToString("D"), assistant = Guid.NewGuid().ToString("D");
        string Line(string id, string? parent, string role, object content) => JsonSerializer.Serialize(new {
            uuid=id,parentUuid=parent,sessionId=scope,type=role,userType="external",
            message=new {id="msg_"+id.Replace("-",""),role,content,stop_reason="end_turn",usage=new {input_tokens=0,output_tokens=0}}
        });
        File.WriteAllLines(staged,new[] {
            Line(user,null,"user","Keep this user message."),
            Line(tool,user,"assistant",new[] {new {type="text",text="**TaskStop**\n{\"isError\":false,\"toolUseResult\":{}}"}}),
            Line(assistant,tool,"assistant",new[] {new {type="text",text="Keep this answer."}})
        });
        File.WriteAllText(meta,JsonSerializer.Serialize(new {permissionMode="default",completedTurns=3,lastAssistantUuid=assistant}));
        DesktopWebHistory.MigrateMirror(meta,directory.Path,scope,directory.Path);
        var frames = File.ReadLines(staged).Select(row=>JsonNode.Parse(row)!).ToArray();
        var updated = JsonNode.Parse(File.ReadAllText(meta))!;
        if (frames.Length != 2 || (string?)frames[1]["uuid"] != assistant ||
            (string?)frames[1]["parentUuid"] != user || (string?)updated["permissionMode"] != "auto" ||
            (int?)updated["completedTurns"] != 3)
            throw new Exception("历史更新未保留原消息、会话信息及 Auto 权限模式。");
        Console.WriteLine("MAC_MIRRORED_HISTORY_HIDES_TOOLS_AND_PRESERVES_TURNS_OK");
    }

    private static void CheckColdLaunchRecoveredTurn()
    {
        using var directory = new TempMirrorDirectory();
        string cwd = Path.Combine(directory.Path,"Workspace"), scope = Guid.NewGuid().ToString("D");
        string project = Path.Combine(directory.Path,System.Text.RegularExpressions.Regex.Replace(cwd,@"[^A-Za-z0-9]","-"));
        Directory.CreateDirectory(project);
        string transcript = Path.Combine(project,scope+".jsonl"), metadata = Path.Combine(directory.Path,"local_"+scope+".json");
        string user = Guid.NewGuid().ToString("D"), assistant = Guid.NewGuid().ToString("D");
        const string text = "Fixture question with no reply";
        long started = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
        string prompt = Convert.ToHexStringLower(SHA256.HashData(Encoding.UTF8.GetBytes(text)));
        File.WriteAllText(metadata,JsonSerializer.Serialize(new { cliSessionId=scope,cwd }));
        string userFrame = JsonSerializer.Serialize(new {
            type="user",uuid=user,sessionId=scope,timestamp=DateTimeOffset.FromUnixTimeMilliseconds(started-100),
            message=new { role="user",content=text }
        })+"\n";
        File.WriteAllText(transcript,userFrame);
        using var mismatch = JsonDocument.Parse(JsonSerializer.Serialize(new {
            messages=Array.Empty<object>(),resume=new { id=assistant,prompt=new string('0',64),started,
                timestamp=started+3000,text="Recovered reply." }
        }));
        if (DesktopWebHistory.ApplyFollowups(mismatch.RootElement,metadata,directory.Path) != 0)
            throw new Exception("恢复错误提示词的任务。");
        using var receipt = JsonDocument.Parse(JsonSerializer.Serialize(new {
            messages=Array.Empty<object>(),resume=new { id=assistant,prompt,started,timestamp=started+3000,text="Recovered reply." }
        }));
        if (DesktopWebHistory.ApplyFollowups(receipt.RootElement,metadata,directory.Path) != 1 ||
            DesktopWebHistory.ApplyFollowups(receipt.RootElement,metadata,directory.Path) != 0)
            throw new Exception("重开回填失败或重复写入。");
        using var reply = JsonDocument.Parse(File.ReadLines(transcript).Last());
        var frame = reply.RootElement;
        if (frame.GetProperty("parentUuid").GetString() != user ||
            frame.GetProperty("message").GetProperty("content")[0].GetProperty("text").GetString() != "Recovered reply.")
            throw new Exception("恢复结果未进入原对话。");
        string partial = Guid.NewGuid().ToString("D");
        File.WriteAllText(transcript,userFrame+JsonSerializer.Serialize(new {
            type="assistant",uuid=partial,parentUuid=user,sessionId=scope,
            message=new { role="assistant",content=new[]{new {type="text",text="Recovered "}} }
        })+"\n");
        if (DesktopWebHistory.ApplyFollowups(receipt.RootElement,metadata,directory.Path) != 1)
            throw new Exception("重开后未接上已保存的部分回复。");
        using var finished = JsonDocument.Parse(File.ReadLines(transcript).Last());
        if (File.ReadLines(transcript).Count() != 2 ||
            finished.RootElement.GetProperty("uuid").GetString() != partial ||
            finished.RootElement.GetProperty("message").GetProperty("content")[0].GetProperty("text").GetString() != "Recovered reply.")
            throw new Exception("接续部分回复时生成了重复消息。");
        Console.WriteLine("MAC_COLD_LAUNCH_RECOVERED_TURN_OK");
    }

    private sealed class TempMirrorDirectory : IDisposable
    {
        internal string Path { get; } = Directory.CreateTempSubdirectory("safecode-mirror-format-").FullName;
        public void Dispose() => Directory.Delete(Path,true);
    }

    private sealed class DeviceRecoveryFixture(string code, bool stillOffline) : HttpMessageHandler
    {
        internal int Calls { get; private set; }
        protected override async Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken ct)
        {
            Calls++;
            if (request.Headers.GetValues("X-SafeCode-Desktop-Turn").Single() != "fixture-turn" ||
                await request.Content!.ReadAsStringAsync(ct) != "same request bytes")
                throw new Exception("重连后的请求内容或回合标识有变化。");
            if (Calls == 2 && !stillOffline) return new HttpResponseMessage(HttpStatusCode.OK);
            return new HttpResponseMessage(HttpStatusCode.ServiceUnavailable)
            {
                Content = new ByteArrayContent(JsonSerializer.SerializeToUtf8Bytes(new { error = new { code } }))
            };
        }
    }

    private static async Task CheckDeviceRecoveryAsync()
    {
        foreach (var (code,renewFails,stillOffline,expectedRequests) in new[]
        {
            ("device_offline",false,false,2), ("device_offline",true,false,1),
            ("device_offline",false,true,2), ("device_state_unavailable",false,false,1)
        })
        {
            using var handler = new DeviceRecoveryFixture(code,stillOffline);
            using var client = new HttpClient(handler);
            int checks = 0;
            var device = new DesktopKeyAccess.DevicePath(() => null,(force,ct) =>
            {
                if (!force) throw new Exception("设备离线后的重连未强制验证。");
                checks++;
                return renewFails ? Task.FromException(new IOException("fixture offline")) : Task.CompletedTask;
            });
            using var body = new MemoryStream("same request bytes"u8.ToArray());
            using var request = new HttpRequestMessage(HttpMethod.Post,"https://fixture.invalid/v1/messages");
            request.Content = new StreamContent(body);
            request.Headers.Add("X-SafeCode-Desktop-Turn","fixture-turn");
            using var response = await DesktopKeyAccess.SendWithDeviceRecoveryAsync(client,request,
                new DesktopKeyAccess.RelayConnection(device,null),body,CancellationToken.None);
            bool success = expectedRequests == 2 && !stillOffline;
            if (handler.Calls != expectedRequests || checks != (code=="device_offline"?1:0) ||
                response.IsSuccessStatusCode != success)
                throw new Exception("设备回连后错误地重发了请求或丢失了网关结果。");
        }
        Console.WriteLine("DEVICE_OFFLINE_EXACT_RETRY_OK");
    }

    private sealed class HistoryRetryFixture : HttpMessageHandler
    {
        private int attempts;

        protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken ct) =>
            ++attempts switch
            {
                1 => throw new HttpRequestException(HttpRequestError.ConnectionError,"Fixture connection reset"),
                2 => Task.FromResult(new HttpResponseMessage(HttpStatusCode.BadGateway)),
                3 => Task.FromResult(new HttpResponseMessage(HttpStatusCode.OK)
                    { Content=new StringContent("{\"developer\":true}") }),
                _ => throw new InvalidOperationException("Too many history requests")
            };
    }

    private static async Task CheckHistoryPrefetchAsync()
    {
        using var directory = new TempMirrorDirectory();
        string userData=Path.Combine(directory.Path,"Claude"), data=Path.Combine(directory.Path,"SafeCode");
        string account=Guid.NewGuid().ToString("D"), organization=Guid.NewGuid().ToString("D");
        Directory.CreateDirectory(userData);
        File.WriteAllText(Path.Combine(userData,"config.json"),JsonSerializer.Serialize(new {lastKnownAccountUuid=account}));
        var fixture=new HistoryPrefetchFixture();
        using var client=new HttpClient(fixture){BaseAddress=new Uri("http://fixture.test")};
        async Task Fetch() => await DesktopWebHistory.PrefetchAsync(client,userData,data,organization,LocalSecrets.Protect,CancellationToken.None);
        await Fetch();
        await Fetch();
        if(fixture.Downloads!=1 || Directory.Exists(Path.Combine(userData,"claude-code-sessions")))
            throw new Exception("后台缓存重复下载或提前写入了 Claude 会话。");
        var cache=Directory.GetFiles(data,"*.aes",SearchOption.AllDirectories).Single();
        if(Encoding.UTF8.GetString(File.ReadAllBytes(cache)).Contains("Stored fixture",StringComparison.Ordinal))
            throw new Exception("后台会话缓存未加密。");
        await DesktopWebHistory.SyncAsync(client,userData,data,organization,"claude-fixture",CancellationToken.None,LocalSecrets.Unprotect);
        if(fixture.Downloads!=1 || Directory.GetFiles(userData,"*.jsonl",SearchOption.AllDirectories).Length!=1)
            throw new Exception("冷启动未复用缓存或错误导入了会话。");
        var sessionRoot=Path.Combine(userData,"claude-code-sessions",account,organization);
        // A cold launch with no pending replies must ignore unrelated metadata still being written.
        File.WriteAllText(Path.Combine(sessionRoot,"local_incomplete.json"),"{");
        await DesktopWebHistory.SyncFollowupsAsync(client,userData,organization,CancellationToken.None);
        fixture.Developer=false;
        await Fetch();
        if(Directory.GetFiles(data,"*.aes",SearchOption.AllDirectories).Length!=0)
            throw new Exception("关闭开发者模式后未清理缓存。");
        Console.WriteLine("MAC_HISTORY_BACKGROUND_PREFETCH_AND_COLD_REUSE_OK");
    }

    private sealed class HistoryPrefetchFixture : HttpMessageHandler
    {
        private readonly string project=Guid.NewGuid().ToString("D"), scope=Guid.NewGuid().ToString("D"),
            session=Guid.NewGuid().ToString("D"), busy=Guid.NewGuid().ToString("D"), busyScope=Guid.NewGuid().ToString("D");
        internal bool Developer = true;
        internal int Downloads;

        protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage request,CancellationToken ct)
        {
            var prefetch=request.Headers.Contains("X-SafeCode-History-Prefetch");
            var path=request.RequestUri!.AbsolutePath;
            object result;
            if(path=="/v1/desktop-followups") result=new {scopes=Array.Empty<string>()};
            else if(path=="/v1/desktop-history")
            {
                var sessions=new[]{new {id=session,scope,title="Fixture",updated=1700000000000,count=1},
                    new {id=busy,scope=busyScope,title="Busy",updated=1700000000001,count=1}};
                result=new {developer=Developer,deferredSessions=new[]{busy},
                    projects=new[]{new {id=project,name="Fixture",sessions=prefetch?sessions:sessions[..1]}}};
            }
            else
            {
                if(!prefetch || !path.EndsWith("/"+session,StringComparison.Ordinal))
                    throw new Exception("未使用后台缓存，或试图读取运行中的会话。");
                Downloads++;
                result=new {scope,messages=new[]{new {role="assistant",kind="text",content="Stored fixture"}}};
            }
            return Task.FromResult(new HttpResponseMessage(HttpStatusCode.OK)
                {Content=new StringContent(JsonSerializer.Serialize(result))});
        }
    }

    private static async Task CheckPartialHistoryAsync()
    {
        using var directory=new TempMirrorDirectory();
        string userData=Path.Combine(directory.Path,"Claude"), data=Path.Combine(directory.Path,"SafeCode");
        string account=Guid.NewGuid().ToString("D"), organization=Guid.NewGuid().ToString("D");
        Directory.CreateDirectory(userData);
        File.WriteAllText(Path.Combine(userData,"config.json"),JsonSerializer.Serialize(new {lastKnownAccountUuid=account}));
        var fixture=new PartialHistoryFixture();
        using var client=new HttpClient(fixture){BaseAddress=new Uri("https://history.invalid")};
        Task Sync() => DesktopWebHistory.SyncAsync(client,userData,data,organization,"claude-fixture",CancellationToken.None);
        string sessionRoot=Path.Combine(userData,"claude-code-sessions",account,organization);
        string previousProject=Path.Combine(data,"CloudCLI Projects",organization,fixture.PreviousProject,"Fixture");
        string Record(string scope) => Path.Combine(sessionRoot,"local_"+scope+".json");

        await Sync();
        var prior=await File.ReadAllBytesAsync(Record(fixture.Scopes[0]));
        File.Delete(Path.Combine(sessionRoot,"safecode-web-projects.json"));
        fixture.Phase=4;
        try
        {
            await Sync();
            throw new Exception("所有会话读取失败时仍报告同步成功。");
        }
        catch(HttpRequestException error) when(error.StatusCode==HttpStatusCode.ServiceUnavailable &&
            error.Message.Contains("历史索引",StringComparison.Ordinal)) { }
        if(!File.ReadAllBytes(Record(fixture.Scopes[0])).SequenceEqual(prior))
            throw new Exception("所有会话暂不可读时清除了原有历史。");
        fixture.Phase=1;
        await Sync();
        if(!Directory.Exists(previousProject) || !File.ReadAllBytes(Record(fixture.Scopes[0])).SequenceEqual(prior)
            || !File.Exists(Record(fixture.Scopes[1])) || File.Exists(Record(fixture.Scopes[2])))
            throw new Exception("部分历史失败时未保留旧项目与会话或未同步可用会话。");
        fixture.Phase=2;
        await Sync();
        if(!File.Exists(Record(fixture.Scopes[2])) || File.Exists(Record(fixture.Scopes[0])) || Directory.Exists(previousProject))
            throw new Exception("历史恢复后未重试失败会话或未应用完整列表。");
        fixture.Phase=3;
        try
        {
            await Sync();
            throw new Exception("网页授权失效时仍通过同步。");
        }
        catch(HttpRequestException error) when(error.Message.Contains("网页授权不可用",StringComparison.Ordinal))
        {
            if(fixture.AuthorizationFailures!=1)throw new Exception("已确认的网页授权失败不应反复请求。");
        }
        Console.WriteLine("MAC_PARTIAL_HISTORY_PRESERVES_PRIOR_RECORDS_AND_RETRIES_OK");
    }

    private sealed class PartialHistoryFixture : HttpMessageHandler
    {
        private readonly string project=Guid.NewGuid().ToString("D");
        private readonly string[] sessions=Enumerable.Range(0,3).Select(_=>Guid.NewGuid().ToString("D")).ToArray();
        internal string PreviousProject { get; }=Guid.NewGuid().ToString("D");
        internal string[] Scopes { get; }=Enumerable.Range(0,3).Select(_=>Guid.NewGuid().ToString("D")).ToArray();
        internal int Phase, AuthorizationFailures;

        protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage request,CancellationToken ct)
        {
            var path=request.RequestUri!.AbsolutePath;
            object body;
            if(path=="/v1/desktop-history")
            {
                if(!request.Headers.Contains("X-SafeCode-History-Partial"))throw new Exception("缺少部分同步协议声明。");
                if(Phase==3)
                {
                    AuthorizationFailures++;
                    return Task.FromResult(new HttpResponseMessage(HttpStatusCode.ServiceUnavailable)
                        {Content=new StringContent("""{"error":{"code":"cloudcli_web_auth_unavailable"}}""")});
                }
                var included=Phase==0 ? new[]{0} : new[]{1,2};
                body=new {developer=true,partial=Phase==1,removedScopes=new[]{Scopes[0]},
                    projects=new[]{new {id=Phase==0?PreviousProject:project,name="Fixture",sessions=included.Select(i=>new
                    {id=sessions[i],scope=Scopes[i],title="Fixture",updated=1700000000000,count=1})}}};
            }
            else
            {
                int index=Array.IndexOf(sessions,path.Split('/')[^1]);
                if(Phase==4) return Task.FromResult(new HttpResponseMessage(HttpStatusCode.ServiceUnavailable)
                    {Content=new StringContent("""{"error":{"code":"cloudcli_history_read_failed"}}""")});
                if(Phase==1 && index==2) return Task.FromResult(new HttpResponseMessage(HttpStatusCode.BadGateway));
                body=new {scope=Scopes[index],messages=new[]{new {role="assistant",kind="text",content="Stored fixture"}}};
            }
            return Task.FromResult(new HttpResponseMessage(HttpStatusCode.OK)
                {Content=new StringContent(JsonSerializer.Serialize(body))});
        }
    }

    private static async Task CheckKeyHistoryAsync()
    {
        using var key=RSA.Create(2048);
        var request=new CertificateRequest("CN=localhost",key,HashAlgorithmName.SHA256,RSASignaturePadding.Pkcs1);
        using var certificate=request.CreateSelfSigned(DateTimeOffset.UtcNow.AddMinutes(-1),DateTimeOffset.UtcNow.AddMinutes(5));
        var builder=WebApplication.CreateSlimBuilder();
        builder.Logging.ClearProviders();
        builder.WebHost.ConfigureKestrel(options=>options.Listen(IPAddress.Loopback,0,listener=>listener.UseHttps(certificate)));
        await using var gateway=builder.Build();
        string model="claude-fixture";
        bool rejectCatalog=false;
        gateway.MapGet("/v1/cloudcli/models",(HttpRequest request)=>
            rejectCatalog||request.Query["catalog"]!="web"
                ? Results.StatusCode(503)
                : Results.Json(new {data=new[]{new {id=model}}}));
        gateway.MapGet("/v1/models",()=>new {data=new[]{new {id="claude-fixture"}}});
        gateway.MapPost("/v1/cloudcli/messages", () => Results.StatusCode(503));
        bool confirmRevoke=false;
        int revokeAttempts=0;
        gateway.MapPost("/v1/device-control",async (HttpRequest request) =>
        {
            using var body=await JsonDocument.ParseAsync(request.Body);
            if (body.RootElement.GetProperty("action").GetString()!="revoke") return Results.NotFound();
            if (body.RootElement.GetProperty("deviceProof").GetString()!="fixture-binding-proof") return Results.Forbid();
            revokeAttempts++;
            return Results.Json(new {revoked=confirmRevoke});
        });
        await gateway.StartAsync();
        string directory=Directory.CreateTempSubdirectory("safecode-key-history-").FullName;
        try
        {
            string library=Path.Combine(directory,"configLibrary");
            var json=new JsonSerializerOptions(JsonSerializerDefaults.Web);
            var pin=Convert.ToHexStringLower(SHA256.HashData(certificate.RawData));
            var first=new PublicGatewayTicket(gateway.Urls.Single(),pin,new string('a',43));
            var second=first with {Key=new string('b',43)};
            using(var wrongPin=new HttpClient(DesktopKeyAccess.RemoteHandler(first with {Pin=new string('0',64)}))
                {BaseAddress=new Uri(first.Url)})
            {
                try
                {
                    using var failed=await DesktopKeyAccess.VerifyRemoteAsync(wrongPin,CancellationToken.None);
                    throw new Exception("模型验证接受了错误的网关证书指纹。");
                }
                catch(HttpRequestException error) when(error.HttpRequestError==HttpRequestError.SecureConnectionError &&
                    error.Message.Contains("TLS",StringComparison.Ordinal)) { }
            }
            using(var reserved=new Socket(AddressFamily.InterNetwork,SocketType.Stream,ProtocolType.Tcp))
            {
                reserved.Bind(new IPEndPoint(IPAddress.Loopback,0));
                var refused=first with {Url=$"https://127.0.0.1:{((IPEndPoint)reserved.LocalEndPoint!).Port}"};
                using var client=new HttpClient(DesktopKeyAccess.RemoteHandler(refused)){BaseAddress=new Uri(refused.Url)};
                try
                {
                    using var failed=await DesktopKeyAccess.VerifyRemoteAsync(client,CancellationToken.None);
                    throw new Exception("模型验证接受了未监听的网关端口。");
                }
                catch(HttpRequestException error) when(error.HttpRequestError==HttpRequestError.ConnectionError &&
                    error.Message.Contains("TCP 端口",StringComparison.Ordinal) &&
                    (error.Message.Contains("拒绝连接",StringComparison.Ordinal)||error.Message.Contains("超时",StringComparison.Ordinal))) { }
            }
            Console.WriteLine("MAC_GATEWAY_TCP_AND_TLS_ERRORS_DISTINCT_OK");
            string Encode(PublicGatewayTicket ticket)=>"sc1."+Convert.ToBase64String(JsonSerializer.SerializeToUtf8Bytes(ticket,json))
                .TrimEnd('=').Replace('+','-').Replace('/','_');
            string legacyProfile=Guid.NewGuid().ToString("D");
            using var portCheck=new TcpListener(IPAddress.Loopback,0);
            portCheck.Start();
            int originalPort=((IPEndPoint)portCheck.LocalEndpoint).Port;
            portCheck.Stop();
            DesktopKeyAccess.WriteProfileFile(Path.Combine(directory,"desktop-key.state"),
                LocalSecrets.Protect(JsonSerializer.SerializeToUtf8Bytes(
                    new {Remote=first,Local="fixture-local",Port=originalPort,Profile=legacyProfile,Previous=""},json)));
            using var access=new DesktopKeyAccess(directory,LocalSecrets.Protect,LocalSecrets.Unprotect,library);
            using var deadline=new CancellationTokenSource(TimeSpan.FromSeconds(20));
            string CurrentHistory()
            {
                string id=(string)DesktopKeyAccess.ReadProfileMeta(library)["appliedId"]!;
                var profile=JsonNode.Parse(File.ReadAllText(Path.Combine(library,id+".json")))!;
                if((bool?)profile["claudeAiImport"]?["automatic3pImport"]!=false)
                    throw new Exception("切换 Key 时允许了共享历史的自动导入。");
                return (string)profile["deploymentOrganizationUuid"]!;
            }
            await access.EnableAsync("",deadline.Token,useSaved:true);
            async Task WaitForConnectivity(bool expected)
            {
                using var wait = CancellationTokenSource.CreateLinkedTokenSource(deadline.Token);
                wait.CancelAfter(TimeSpan.FromSeconds(7));
                while (access.ConnectionStatus.GatewayConnected != expected)
                    await Task.Delay(50, wait.Token);
            }

            // No call to the Desktop relay is needed for the first green state.
            await WaitForConnectivity(true);
            if (await DesktopKeyAccess.CheckGatewayHandshakeAsync(new Uri(first.Url), new byte[32], deadline.Token))
                throw new Exception("网关证书指纹不匹配时仍报告连通。");
            var firstHistory=CurrentHistory();
            if(firstHistory!=legacyProfile)throw new Exception("已接入 Key 的历史标识没有保留。");
            var savedProfile=Path.Combine(library,legacyProfile+".json");
            var originalProfile=JsonNode.Parse(File.ReadAllText(savedProfile))!;
            var endpoint=new Uri((string)originalProfile["inferenceGatewayBaseUrl"]!);
            var bearer=(string)originalProfile["inferenceGatewayApiKey"]!;
            using (var client = new HttpClient { BaseAddress = endpoint })
            {
                client.DefaultRequestHeaders.Authorization = new("Bearer", bearer);
                using var failure = await client.PostAsync("/v1/messages", new StringContent("{}"), deadline.Token);
                if ((int)failure.StatusCode != 503 || !access.ConnectionStatus.GatewayConnected)
                    throw new Exception("聊天失败影响了网关连通状态。");
            }
            Console.WriteLine("MAC_GATEWAY_PINNED_TLS_WITHOUT_CHAT_OK");
            await DesktopKeyAccess.CheckLaunchRouteAsync(endpoint.Port,bearer,deadline.Token);
            await access.StopAsync();

            // Simulate a SafeCode restart while Desktop keeps its original URL and bearer.
            using(var recovered=new DesktopKeyAccess(directory,LocalSecrets.Protect,LocalSecrets.Unprotect,library))
            {
                using(var blocker=new TcpListener(IPAddress.Loopback,endpoint.Port))
                {
                    blocker.Start();
                    try
                    {
                        await recovered.EnableAsync("",deadline.Token,useSaved:true);
                        throw new Exception("已保存的本机端口被占用时更改了接入地址。");
                    }
                    catch(InvalidOperationException error)when(error.Message.Contains("已被占用"))
                    {
                        if(!JsonNode.DeepEquals(originalProfile,JsonNode.Parse(File.ReadAllText(savedProfile))))
                            throw new Exception("接入失败时覆盖了桌面原有配置。");
                    }
                }
                await recovered.EnableAsync("",deadline.Token,useSaved:true);
                var models=await DesktopKeyAccess.CheckLaunchRouteAsync(endpoint.Port,bearer,deadline.Token);
                if(models.Count!=1||CurrentHistory()!=firstHistory)
                    throw new Exception("恢复同一把 Key 后，原桌面地址或历史失效。");

                model="claude-new-fixture";
                await recovered.PrepareLaunchAsync(deadline.Token);
                var current=JsonNode.Parse(File.ReadAllText(savedProfile))!;
                if(!current["inferenceModels"]!.AsArray().Select(row=>(string?)row?["name"]).SequenceEqual(new[]{model})||
                   (string?)current["inferenceGatewayApiKey"]!=bearer||CurrentHistory()!=firstHistory)
                    throw new Exception("启动时未替换模型列表，或覆盖了已有 Key 与历史。");

                rejectCatalog=true;
                try
                {
                    await recovered.PrepareLaunchAsync(deadline.Token);
                    throw new Exception("模型目录失败时仍通过启动检查。");
                }
                catch(InvalidOperationException error) when(error.Message.Contains("HTTP 503"))
                {
                    if(!JsonNode.DeepEquals(current,JsonNode.Parse(File.ReadAllText(savedProfile))))
                        throw new Exception("模型目录失败时覆盖了已有配置。");
                }
                rejectCatalog=false;
                model="claude-fixture";
            }
            Console.WriteLine("MAC_DESKTOP_RELAY_RESTART_PRESERVES_ENDPOINT_OK");
            var account=Guid.NewGuid().ToString("D");
            var oldOrganization=Guid.NewGuid().ToString("D");
            var sessionName=$"local_{Guid.NewGuid():D}.json";
            var history=Path.Combine(directory,"claude-code-sessions",account);
            var oldRecord=Path.Combine(history,oldOrganization,sessionName);
            var sharedRecord=Path.Combine(history,firstHistory,sessionName);
            DesktopKeyAccess.WriteProfileFile(Path.Combine(directory,"config.json"),
                JsonSerializer.SerializeToUtf8Bytes(new { lastKnownAccountUuid=account }));
            var oldTranscript=Path.Combine(history,oldOrganization,"imported-staging","fixture.jsonl");
            DesktopKeyAccess.WriteProfileFile(oldTranscript,"fixture transcript"u8.ToArray());
            var original=JsonSerializer.SerializeToUtf8Bytes(new { stagedTranscriptPath=oldTranscript });
            DesktopKeyAccess.WriteProfileFile(oldRecord,original);
            DesktopWebHistory.MergeLocalHistory(directory,firstHistory,[oldOrganization]);
            var sharedTranscript=(string?)JsonNode.Parse(File.ReadAllText(sharedRecord))?["stagedTranscriptPath"];
            if (sharedTranscript==null || sharedTranscript==oldTranscript ||
                File.ReadAllText(sharedTranscript)!="fixture transcript" || !File.ReadAllBytes(oldRecord).SequenceEqual(original))
                throw new Exception("迁移桌面历史后，原档或已暂存记录丢失。");
            string keyList = Path.Combine(directory,"desktop-key-list.state");
            var validList = File.ReadAllBytes(keyList);
            var damagedList = validList.ToArray();
            damagedList[^1] ^= 1;
            File.WriteAllBytes(keyList,damagedList);
            string statePath=Path.Combine(directory,"desktop-key.state");
            var state=JsonNode.Parse(LocalSecrets.Unprotect(File.ReadAllBytes(statePath)))!.AsObject();
            state["device"]=JsonSerializer.SerializeToNode(new DesktopKeyAccess.DeviceBinding(
                "fixture-device","fixture-binding-proof","fixture-alias",12345,"fixture-public"),json);
            File.WriteAllBytes(statePath,LocalSecrets.Protect(JsonSerializer.SerializeToUtf8Bytes(state)));
            // Older installs may not yet have the separate history namespace marker.
            File.Delete(Path.Combine(directory,"desktop-history-organization"));
            try
            {
                await access.DisableAsync(deadline.Token);
                if (!access.Configured || revokeAttempts!=1 || !File.ReadAllBytes(keyList).SequenceEqual(damagedList))
                    throw new Exception("网关没有确认解绑时丢失了本机绑定。");
                var malformedList=LocalSecrets.Protect("{"u8.ToArray());
                File.WriteAllBytes(keyList,malformedList);
                var pending=JsonNode.Parse(LocalSecrets.Unprotect(File.ReadAllBytes(statePath)))!.AsObject();
                var remote=pending["remote"]!.AsObject();
                var originalPin=remote["pin"]!.GetValue<string>();
                remote["pin"]=new string('0',64);
                File.WriteAllBytes(statePath,LocalSecrets.Protect(JsonSerializer.SerializeToUtf8Bytes(pending)));
                var failed=JsonSerializer.SerializeToElement(await access.DisableAsync(deadline.Token),json);
                if(!failed.GetProperty("unbindPending").GetBoolean() || !failed.GetProperty("error").GetString()!.Contains("TLS") ||
                   revokeAttempts!=1 || !File.ReadAllBytes(keyList).SequenceEqual(malformedList))
                    throw new Exception("证书不匹配时未准确保留并说明待解绑状态。");
                remote["pin"]=originalPin;
                File.WriteAllBytes(statePath,LocalSecrets.Protect(JsonSerializer.SerializeToUtf8Bytes(pending)));
                confirmRevoke=true;
                await access.DisableAsync(deadline.Token);
                if (revokeAttempts!=2 || access.Configured || !File.ReadAllBytes(keyList).SequenceEqual(malformedList))
                    throw new Exception("损坏的旧 Key 列表阻塞了解绑，或其密文遭到了改写。");
            }
            finally { File.WriteAllBytes(keyList,validList); }
            Console.WriteLine("DAMAGED_KEY_LIST_UNLINK_OK");
            await access.EnableAsync(Encode(second),deadline.Token);
            var secondHistory=CurrentHistory();
            if(secondHistory!=firstHistory || !File.Exists(sharedRecord))
                throw new Exception("切换 Key 后没有保留设备上的会话标识和历史。");
            await access.DisableAsync(deadline.Token);
            await access.EnableAsync(Encode(first),deadline.Token);
            if(CurrentHistory()!=firstHistory)throw new Exception("切回原 Key 没有加载原来的历史标识。");
            await WaitForConnectivity(true);
            await gateway.StopAsync();
            await WaitForConnectivity(false);
            Console.WriteLine("MAC_GATEWAY_DISCONNECT_DETECTED_OK");
            Console.WriteLine("MAC_DESKTOP_KEY_HISTORY_SHARED_AND_MIGRATED_OK");
        }
        finally { await gateway.StopAsync(); Directory.Delete(directory,true); }
    }
}
