"""UDP 广播连通性诊断脚本：用于排查设备发现失败。

在两台电脑上分别运行不同模式，即可判断问题出在哪一端。

用法（在 lan-transfer 目录下）：
  python diag.py info           # 显示本机识别到的 IP（排查 198.18.x.x 假 IP）
  python diag.py listen         # 监听 UDP 45678，打印收到的所有广播包
  python diag.py send [消息]    # 向局域网广播 5 次测试包

典型排查顺序：
  1) Mac 上运行 `python diag.py listen`
  2) Windows 上运行 `python diag.py send`
  3) 看 Mac 是否打印出“收到来自 <Windows IP> 的数据”。
     - 能收到  -> 发现模块/程序另有问题
     - 收不到  -> 是网络/防火墙层面拦截了 UDP 广播（见 README 常见问题）
"""
import socket
import sys
import time

from config import DISCOVERY_PORT
from discovery import _interface_broadcasts, local_ip


def _p(*args):
    print(*args, flush=True)


def info():
    _p(f"local_ip() 识别到：{local_ip()}")
    try:
        _p("主机名解析出的所有 IPv4：")
        for res in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            _p("  -", res[4][0])
    except OSError as e:
        _p("  解析失败：", e)


def _make_socket():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
    except (AttributeError, OSError):
        pass
    return sock


def listen():
    sock = _make_socket()
    sock.bind(("", DISCOVERY_PORT))
    _p(f"本机 {local_ip()} 正在监听 UDP :{DISCOVERY_PORT}，等待广播包……（Ctrl+C 退出）")
    while True:
        try:
            data, addr = sock.recvfrom(65535)
        except KeyboardInterrupt:
            _p("\n已退出。")
            break
        _p(f"收到来自 {addr[0]}:{addr[1]} 的数据：{data.decode('utf-8', 'replace')[:200]}")


def send(msg):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    targets = sorted(_interface_broadcasts())
    _p("将向以下广播地址发送：", ", ".join(targets))
    for i in range(5):
        for target in targets:
            sock.sendto(msg.encode("utf-8"), (target, DISCOVERY_PORT))
        _p(f"已广播第 {i + 1} 次")
        time.sleep(1)


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "info"
    if mode == "info":
        info()
    elif mode == "send":
        send(sys.argv[2] if len(sys.argv) > 2 else "diag-hello")
    else:
        listen()
