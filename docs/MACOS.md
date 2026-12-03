# Safe Code for macOS

## 安装

支持 Apple 芯片（arm64）和 macOS 15 或更新版本。下载 `SafeCode-版本-macOS-arm64.dmg`，打开镜像后将 Safe Code 拖入「应用程序」。安装包自带 .NET，界面由系统的 WKWebView 和 AppKit 提供。[下载 macOS 安装包](https://github.com/Muchuaner/safe-code/releases)

如果发布说明标明该版本尚未通过 Apple 公证，macOS 可能会拦截首次启动。核对来源和安装包 SHA-256 后，可在系统设置的「隐私与安全性」中按提示允许打开。

## 连接和部署

打开 Safe Code 并填写 Ubuntu VPS 的 SSH 地址、端口和管理员登录信息。首次连接时核对主机指纹。部署要求 Ubuntu 22.04 或 24.04 x86_64、可用的 systemd，以及 root 或具备免密 sudo 的登录账户。

在部署页分别保存工作账户和本地化设置，再选择要安装的组件。重新连接同一台服务器后可以继续查看部署进度。维护模式提供 SSH 终端、远程桌面、目录挂载和 CloudCLI。

SSH 终端调用 macOS 的 Terminal 和 SSH 客户端。登录信息与工作账户草稿在本机加密保存，密钥保存在登录钥匙串。更新 App 会保留本机加密登录记录。若 macOS 要求重新核验钥匙串权限，登录页会显示「解锁已保存的登录信息」，点击后按系统提示授权即可恢复。

## 远程桌面和目录挂载

请先在 Mac 上安装 Microsoft Windows App。在维护模式点击「打开桌面」，Safe Code 会唤起 Windows App，通过 TLS 直连公网 IPv4 的 TCP 3389 端口。服务器已经有公网 xrdp 监听时，会沿用现有配置。由 Safe Code 部署并仅监听回环的 xrdp，可在首次使用时自动配置公网监听。若服务商使用安全组或端口映射，也需在服务商侧允许该端口。 缺少 Windows App 时，客户端会提供安装链接。[在 Mac App Store 安装 Windows App](https://apps.apple.com/cn/app/windows-app/id1295203466?mt=12)

点击「查看链接凭据」可在独立窗口查看公网 IP、端口和工作用户的用户名、密码。可在「分辨率设置」中选择原始大小、等比缩放、动态分辨率及启动时全屏。

目录挂载支持多组本机目录与服务器目录。关闭主窗口后，Safe Code 继续在后台运行。点击屏幕右上方的终端形菜单栏图标，可以查看状态、打开主界面、重连或安全退出。首次关闭主窗口时，macOS 会询问是否允许通知。允许后，点击后台运行通知也能回到主界面。安全退出会等待目录同步和卸载完成。

## Claude Desktop 接入


通过 SSH 登录 VPS 后，在维护模式打开 Claude Desktop 的「网关设置」，点击「启用」，再进入「管理网关」创建 API Key。

回到 Safe Code 主界面或登录页，在「API Key 接入」粘贴完整密钥，点击「验证并启用」。已保存的 Key 可以更换、重新启用或停用。首次接入或修改配置后，请完全退出并重新打开 Claude Desktop。聊天期间请保持 Safe Code 运行。[网关与 Key 使用说明](https://github.com/Muchuaner/safe-code/blob/main/tools/desktop-api/README.md)

停用旧 Key 时若提示证书或连接错误，请核对原签发网关，恢复连接后重试，直至收到解绑确认。

如果升级 Claude Desktop 后旧会话从列表消失，可在「API Key 接入」窗口查看「恢复旧会话」。当前账户的旧默认组织目录中有可恢复记录时才会显示这个按钮。勾选需要的会话并恢复，再重新打开 Claude Desktop。操作保留旧目录中的原文件，也会跳过当前列表中已存在的记录。

## 更新和反馈

可在应用菜单打开「更新与反馈」，手动检查版本、提交反馈，或选择是否开启使用统计和匿名功能诊断。更新仅匹配 Apple 芯片安装包。下载并校验后退出旧版，再打开镜像替换应用。[在线更新](https://github.com/Muchuaner/safe-code/blob/main/docs/UPDATES.md) · [匿名功能诊断](https://github.com/Muchuaner/safe-code/blob/main/docs/DIAGNOSTICS.md)

## 本地构建

在装有 Apple Command Line Tools、.NET 10 SDK 和 Python 3.11 或更高版本的 Apple Silicon Mac 上，从仓库根目录运行以下命令，生成带拖拽安装引导的 DMG。

```sh
python3 -m venv .local/dmg-venv
.local/dmg-venv/bin/python -m pip install -r tools/requirements-macos-dmg.txt
.local/dmg-venv/bin/python tools/build_macos.py
```
