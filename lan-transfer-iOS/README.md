# 局域网互传 · iOS

原生 SwiftUI 工程，适用于 iOS 和 iPadOS 17 或更高版本。iPhone 和 iPad 可以与本项目的 Windows、macOS 客户端收发文本、文件和文件夹。两端使用现有的 Bonjour `_lanshare._tcp` 服务和 HTTP 分块传输接口。

## 通过 TestFlight 安装到自己的 iPhone

需要一台能运行 Xcode 26 或更高版本的 Mac，以及已加入 Apple Developer Program、可以访问 App Store Connect 的账号。工程最低运行版本仍为 iOS 17。首次在自己的手机上试用时，使用 TestFlight 内部测试。 [Apple SDK 最低上传要求](https://developer.apple.com/support/upcoming-requirements/requirement-20260428a/) · [TestFlight 概览](https://developer.apple.com/help/app-store-connect/test-a-beta-version/testflight-overview/)

1. 在 Mac 克隆本仓库或通过 GitHub 的 **Code → Download ZIP** 下载源码，然后打开 `lan-transfer-iOS/LANTransfer.xcodeproj`。如果拿到的是单独的 `LANTransfer-iOS-TestFlight.zip`，解压后也可以打开同一个工程。在 **Xcode → Settings → Accounts** 登录 Apple 账户。在 **LANTransfer → Signing & Capabilities** 打开自动签名，选择已加入 Apple Developer Program 的团队，并设置唯一的 Bundle Identifier。
2. 在 [App Store Connect](https://appstoreconnect.apple.com/) 的 **Apps → + → New App** 建立 iOS App 记录。名称可填写「局域网互传」（如已被占用，换一个名称），主要语言选简体中文，Bundle ID 与 Xcode 完全一致，SKU 可填 `lan-transfer-ios`。如果 Bundle ID 还未出现在列表中，先在开发者账户中注册该显式 App ID。 [Apple 新建 App 记录说明](https://developer.apple.com/help/app-store-connect/create-an-app-record/add-a-new-app)
3. 在 Xcode 选择 **Any iOS Device**（或其他 iOS 真机目标），执行 **Product → Archive**。在 Organizer 选中归档，点 **Distribute App → TestFlight Internal Only**。如果后面打算将这次上传的构建分享给外部测试者，请改选 **TestFlight & App Store** 或同一功能的 **App Store Connect**。 [Apple 归档及分发说明](https://developer.apple.com/documentation/xcode/distributing-your-app-for-beta-testing-and-releases/)
4. 等构建出现在 **App Store Connect → TestFlight**。若显示 **Missing Compliance**，在页面按实际实现填写出口合规问题。当前版本使用局域网 HTTP 传输，`CryptoKit.SHA256` 用于生成续传文件标识。再次上传同一版本时，递增 **Build** 编号。 [Apple 构建上传说明](https://developer.apple.com/help/app-store-connect/manage-builds/upload-builds) · [Apple Beta 出口合规说明](https://developer.apple.com/help/app-store-connect/test-a-beta-version/provide-export-compliance-information-for-beta-builds/)
5. 在 **TestFlight → Internal Testing** 创建测试组，添加该构建和自己的 App Store Connect 用户。在 iPhone 安装 TestFlight，打开测试邀请并点击安装。App 启动后允许访问本地网络。 [Apple 内部测试说明](https://developer.apple.com/help/app-store-connect/test-a-beta-version/add-internal-testers/)

可将以下内容填入构建的「测试内容」：

> 将 iPhone 与运行配套工具的 Windows 或 Mac 连接到同一 Wi-Fi。允许本地网络访问，分别测试自动发现、手动添加设备、双向发送文本以及传输大于 4 MiB 的文件。开启「允许接收」后从电脑向 iPhone 发文件，并在「文件」App 中确认收到的内容。

## 安装到 iPhone 或 iPad 真机

1. 将 `lan-transfer-iOS` 整个目录复制到 Mac。若拿到的是 `LANTransfer-iOS-Xcode.zip`，先在 Mac 上解压。用 Xcode 16 或更高版本打开 `LANTransfer.xcodeproj`。Xcode 版本还需支持手机当前安装的 iOS 版本。
2. 在 **Xcode → Settings → Accounts** 登录自己的 Apple 账户。选中项目的 **LANTransfer** target，进入 **Signing & Capabilities**，勾选 **Automatically manage signing** 并选择自己的 Team。个人账户可选择 **Personal Team**。如果默认 Bundle Identifier 无法注册，改成属于自己的唯一标识符。
3. 用数据线将手机连接到 Mac，解锁设备，并按提示信任这台 Mac。如果 Xcode 提示开启开发者模式，在手机的 **设置 → 隐私与安全性 → 开发者模式** 中开启，重启后确认。若没有看到该选项，先在 Xcode 中完成设备配对。
4. 在 Xcode 工具栏选中这台 iPhone 或 iPad，点击 **Run**（`⌘R`）。Xcode 构建、签名并安装后会启动 App。首次启动时允许访问本地网络。

Apple 提供了 [在物理设备上运行 App](https://developer.apple.com/documentation/xcode/running-your-app-on-simulated-or-physical-devices) 和 [启用开发者模式](https://developer.apple.com/documentation/xcode/enabling-developer-mode-on-a-device) 的操作说明。

## 模拟器构建

在 Mac 上也可以编译一个无需签名的模拟器版本，用于检查构建和界面。

```sh
cd lan-transfer-iOS
xcodebuild -project LANTransfer.xcodeproj -scheme LANTransfer \
  -destination 'generic/platform=iOS Simulator' CODE_SIGNING_ALLOWED=NO build
```

## 与电脑互传

1. iPhone 和电脑连接同一个局域网，启动两个客户端。
2. 手机发送时，在「局域网设备」中选中电脑，再选择文件、文件夹或文本。找不到时，点击右上角 `+`，填写电脑客户端显示的 IPv4 地址和端口。
3. 电脑发送时，在手机打开「允许接收」，然后在电脑的设备列表中选中手机。也可以把手机显示的地址和端口手动添加到电脑端。
4. 收到的文件可从 App 的「本次收到」分享，也可在系统「文件」App 的「在我的 iPhone 上」或「在我的 iPad 上」→「局域网互传」→ `received` 中找到。收到的文本需要手动复制。

## 当前范围

- 收发时保持 App 在前台。手机端的分块上传可以重新选择同一文件续传，由接收方保留已收到的分块。iPhone 作为接收方时，接收断点只保存在当次进程中。
- 自动发现使用 Bonjour。手机端接受常见私有网段及 IPv4 链路本地地址。若电脑端只有 UDP 广播发现，请通过双方显示的地址手动添加。
- iPhone 接收的单文件上限为 32 GiB。文件夹通过文件分块逐个传送，空目录和隐藏文件不会从 iPhone 发送。
- 与桌面版兼容的传输使用局域网 HTTP，未加密且没有账号认证。请在信任的网络中开启「允许接收」。

## 真机验收

- 分别从 iPhone 发文本、中文文件名的文件和多层文件夹到 Windows 与 Mac，再反向发送。
- 测试空文件、大于 4 MiB 的文件和同名文件。对比源文件和接收文件内容，并确认接收同名文件时已有文件仍在。
- 中断一次多分块传输后重新选择同一文件。检查剩余分块能继续传输。
- 关闭「允许接收」或把 iPhone 退到后台，确认电脑无法继续写入。返回 App 后检查接收服务能重新启动。

本地网络权限与 Bonjour 声明参见 [Apple 本地网络隐私文档](https://developer.apple.com/documentation/technotes/tn3179-understanding-local-network-privacy)。本地 IP 的 HTTP 例外参见 [Apple ATS 文档](https://developer.apple.com/documentation/bundleresources/information-property-list/nsapptransportsecurity/nsallowslocalnetworking)。
