# 局域网数据互传工具

在同一局域网内自动发现设备，互传文件、文件夹和文本。文件传输支持断点续传。

| 系统 | 启动方式 | 详细说明 |
| --- | --- | --- |
| Windows | 打开 `lan-transfer-win`，双击 `启动.bat`。 | [Windows 版说明](lan-transfer-win/README.md) |
| macOS | 打开 `lan-transfer-Mac`，安装 Python 3.9 或更高版本后，在终端运行 `python3 启动.py`。该目录也包含适用于 Apple Silicon 的 `局域网互传.app` 启动器。 | [macOS 版说明](lan-transfer-Mac/README.md) |
| iOS / iPadOS | 打开 `lan-transfer-iOS/LANTransfer.xcodeproj`，在 Mac 上用 Xcode 构建和签名。支持 iOS 和 iPadOS 17+。 | [iOS 版和 TestFlight 说明](lan-transfer-iOS/README.md) |

可通过 GitHub 的 **Code → Download ZIP** 下载源码。解压后保留所用版本的整个目录。发送端与接收端启动对应版本后，从设备列表选择接收方。iPhone 接收时需开启「允许接收」，收到的文件可在系统「文件」App 查看。
