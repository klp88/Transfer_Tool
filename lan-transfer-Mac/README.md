# 局域网数据互传工具

一个 Python 写的桌面客户端，让同一局域网内的多台电脑互传文件与文本，并自动发现、显示在线设备列表。

## 功能

- **多设备发现 / 在线列表**：优先用 **mDNS(Bonjour)** 自动发现局域网内的其他设备，并定期检查对方的 HTTP 接收服务。短暂连接失败时保留设备，连续三次检查失败后移出列表，连通后自动恢复。未安装 `zeroconf` 时自动回退到 UDP 广播，超过 16 秒收不到心跳时移出列表。
- **手动添加设备**：无法自动发现时，可手动输入 IP 与端口，把对方加进列表直接互传。
- **文件互传**：选中设备即可发送一个或多个文件，收到的文件保存到 `received/` 目录（重名自动追加序号，不覆盖）。
- **文件夹互传**：点“发送文件夹”后，对方的 `received/` 里会出现同名文件夹，子目录和文件位置与原来一致。空文件夹不会单独传送。中断后再次发送同一文件夹，已完成的文件会跳过。
- **断点续传**：文件按 4MB 分块传输，每块落盘后才算完成。传输中断后，再次发送同一个文件（文件名、大小、修改时间都没变）会从断点继续，已完成的部分不会重传。
- **并行加速**：同一批数据用 4 条连接同时发送，并加大 TCP 缓冲、直连对端（不走系统 HTTP 代理），用来吃满局域网带宽。
- **实时传输进度**：界面显示当前文件名、已传大小、百分比、实时速度；从断点继续时会标明“续传”。收发均不阻塞界面。
- **文本互传**：发送一段文本给对方，对方弹窗提示并自动复制到剪贴板。

## 技术栈

- GUI：tkinter（Python 标准库）
- 设备发现：mDNS / Bonjour（`zeroconf`），回退 UDP 广播（`socket`）
- 数据接收：FastAPI + uvicorn（每台设备内嵌一个 HTTP 服务，分块落盘，支持断点续传）
- 数据发送：requests（多连接并行分块上传，带进度和速度）
- 网卡枚举：psutil

## 环境要求

- Python 3.9+
- Windows / macOS / Linux（本项目在 Windows 上验证）

## 安装

```bash
cd lan-transfer
python -m pip install -r requirements.txt
```

## 运行

每台电脑先装好 **Python 3.9+**，然后双击启动，不用再开终端敲命令。第一次会自动安装依赖（需要联网），之后再双击就直接打开窗口。

- **Windows**：双击 `启动.bat`。程序窗口出来后，黑色命令行会自己关掉。
- **Mac**：
  - 本机一键启动：直接双击 `局域网互传.app`，也可把它拖到 **程序坞（Dock）** 一键打开（无多余终端窗口）。首次在 `下载` 目录运行如提示访问文件夹或本地网络权限，点击「允许」即可。
  - 换机或首次部署：把整个文件夹拷过去，双击 `启动.py`。不要双击 `启动.command`，那个会被系统当成未签名程序拦下来。双击 `启动.py` 会由已安装的 Python 打开，并自动去掉整个文件夹的隔离拦截。第一次会安装依赖，需要联网。若双击后打开的是文本编辑器，把 `启动.py` 拖进「终端」后回车。

也可以在项目目录里执行 `python app.py`。在同一局域网的每台电脑上都运行本程序，几秒内即可互相出现在“在线设备”列表中。

## 使用

1. 启动后，窗口顶部显示本机名称与 `IP:端口`。
2. “在线设备”列表里双击设备，或选中后点“发送文件”，选择文件即可发送；发送时下方会显示进度、已传大小和速度。若上次没传完，再次发送同一文件会自动续传。
3. 点“发送文件夹”选择一个文件夹。对方会在 `received/` 下得到同名文件夹，里面的子目录保持原样。传了一半再发一次，会从断点继续。
4. 点“发送文本”向选中设备发送文字。
5. 点“手动添加”输入对方的 IP 与端口（对方端口见其窗口顶部），即可添加列表并互传；点“删除选中”可移除手动添加的设备。
6. 收到的文件位于程序目录下的 `received/` 文件夹；点“打开接收目录”可直接打开。
7. 点“重命名本机”可自定义本机在他人列表中显示的名称。

## 常见问题

- **Mac 提示未打开“启动.command”、可能含恶意软件**：改双击 `启动.py`。`.command` 是未签名脚本，系统会在它运行前就拦截；`.py` 由已经安装的 Python 打开，程序启动时会自己去掉这个拦截。
- **互相看不到设备**：通常是防火墙拦截了 mDNS/HTTP 端口。请允许 Python 通过防火墙（专用网络）。mDNS 使用 `UDP 5353`，HTTP 使用窗口顶部显示的 TCP 端口。
- **设备休眠后离线**：接收端需要保持程序运行且网络可达。需要长时间接收时，请让电脑保持唤醒。
- **开了代理/VPN（如 Clash、Surge）后 IP 显示成 198.18.x.x 或连接超时**：这些工具会创建 198.18.0.0/15 的假 IP 网卡。本程序已自动过滤假 IP 段，正常无需处理；若仍异常，可暂时关闭代理的 TUN/增强模式后重试。
- **mDNS 不通（某些企业网禁用组播）**：程序会自动回退到 UDP 广播；若还不行，直接用“手动添加”输入对方 IP 与端口即可互传。
- **跨网段/VLAN**：mDNS 组播与 UDP 广播通常不跨网段，跨网段请用“手动添加”指定 IP。
- **手机能连吗**：本程序是桌面客户端；同一局域网内运行本程序的其他电脑之间可互传。
- **断点存在哪**：未传完的文件记在程序目录的 `.transfer-partials/`，传完后自动挪进 `received/`。超过 7 天的断点会被清掉。文件一旦被修改（大小或修改时间变了），会作为新文件重新传输。
- **文件夹传到对方变成了散文件**：对方也要运行这个版本。旧版本只会按文件名保存，目录结构会丢掉。

## Mac `.app` 启动器生成与本地签名

项目根目录已生成并完成本地签名的 macOS 启动器 `局域网互传.app`，可直接双击或拖入程序坞（Dock）一键运行，避免 Automator 导出应用时的签名异常。

### 1. Bundle 结构与生成方式

```text
局域网互传.app/
└── Contents/
    ├── Info.plist           # 应用元信息（含 Bundle ID、图标、局域网权限声明）
    ├── MacOS/
    │   └── launcher         # clang 编译的原生 arm64 可执行入口
    └── Resources/
        └── AppIcon.icns     # 应用图标（由 iconutil 从 .iconset 生成）
```

- **原生启动器（`Contents/MacOS/launcher`）**：使用系统 `/usr/bin/clang -O2` 编译生成的 Mach-O 可执行文件（当前为 Apple Silicon `arm64` 架构）。运行时自动按以下顺序执行：
  1. 根据自身路径向上定位同目录下的 `启动.py`（若 `.app` 被单独拷贝到其他位置，回退到原始项目目录）；
  2. 优先查找并使用项目内的 `.venv/bin/python`，不存在时依次回退系统已安装的 `python3`；
  3. 将标准输入重定向至 `/dev/null`，输出日志写入 `/tmp/lan-transfer-launcher.log`，再通过 `execv` 直接拉起 `启动.py`（不会弹出多余终端窗口）。
- **应用配置（`Contents/Info.plist`）**：配置了 `CFBundleIdentifier`（`local.lan-transfer.launcher`）、高分屏支持 `NSHighResolutionCapable` 以及局域网发现所需的 `NSLocalNetworkUsageDescription`。
- **应用图标（`Contents/Resources/AppIcon.icns`）**：将多尺寸 PNG 放入 `AppIcon.iconset`，通过 `sips` 缩放后用 `iconutil -c icns` 打包生成。

### 2. 本地签名与校验操作

生成或修改 `局域网互传.app` 内容后，在项目目录执行以下命令清除扩展属性、完成本机临时签名（ad-hoc signature）并校验签名有效性：

```bash
# 1. 清除扩展属性与隔离标记
xattr -cr "局域网互传.app"

# 2. 使用 macOS 自带 codesign 进行本机临时签名（ad-hoc）
codesign --force --deep --sign - "局域网互传.app"

# 3. 校验签名完整性
codesign --verify --deep --strict --verbose=2 "局域网互传.app"
```

校验通过后会输出 `valid on disk` 与 `satisfies its Designated Requirement`。

### 3. 跨 Mac 使用注意事项

- **跨机 Gatekeeper 拦截**：本地临时签名未经付费 Apple Developer ID 证书签名与公证（Notarization）。通过微信、网盘、浏览器或 AirDrop 发到另一台 Mac 时，系统会附加 `com.apple.quarantine` 隔离标记并拦截首次打开（U 盘拷贝或使用本工具直传通常不会附加）。另一台 Mac 可任选以下方式放行一次：
  - 先运行一次 `启动.py`（会自动清除整个文件夹的隔离标记并重建适配本机的 `.venv`）；
  - 或在「系统设置 → 隐私与安全性」底部点击 **「仍要打开」**；
  - 或在终端执行：`xattr -dr com.apple.quarantine "局域网互传.app"`。
- **芯片架构说明**：当前生成的 `Contents/MacOS/launcher` 为 Apple Silicon（`arm64`）单架构。如需在旧款 Intel Mac 上使用，可在目标机器重新编译并执行上述 `codesign` 命令，或使用 `clang -arch arm64 -arch x86_64` 编译为通用二进制（Universal Binary）。

## 诊断

排查发现问题时，可用 `diag.py` 测试 UDP 广播连通性：

```bash
python diag.py info      # 查看本机识别到的 IP
python diag.py listen    # 监听 UDP 45678，打印收到的广播
python diag.py send      # 向局域网广播测试包
```

## 项目结构

```
lan-transfer/
├── app.py            # tkinter 桌面 GUI 与编排逻辑
├── mdns.py           # mDNS(Bonjour) 设备发现（zeroconf）
├── discovery.py      # UDP 广播发现 + IP 判定工具（回退方案）
├── server.py         # FastAPI 接收服务（文件 / 文本，分块落盘与断点）
├── transfer.py       # 发送逻辑（并行分块、断点续传、进度与速度）
├── config.py         # 共享配置常量
├── diag.py           # 广播连通性诊断脚本
├── requirements.txt
├── 启动.bat          # Windows 双击启动
├── run.bat           # Windows 启动脚本（由 启动.bat 调用）
├── 启动.py           # Mac 双击启动（并解除系统拦截）
├── 启动.command      # Mac 终端备用入口
├── 局域网互传.app/   # Mac 原生一键启动器（已本地签名，可拖至程序坞）
├── launch_setup.py   # 准备运行环境、解除 Mac 隔离标记
└── README.md
```
# Transfer_Tool
# Transfer_Tool
# Transfer_Tool
