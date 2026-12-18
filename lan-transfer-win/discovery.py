"""UDP 广播发现：向局域网宣告本机，并跟踪在线的其他设备。"""
from __future__ import annotations

import ipaddress
import json
import socket
import threading
import time
from http.client import HTTPConnection, HTTPException

from config import DISCOVERY_PORT, HEARTBEAT_INTERVAL, MAGIC, PEER_CHECK_INTERVAL, PEER_TIMEOUT


# 常见“非真实局域网地址”段：代理/VPN 的假 IP、回环、链路本地、测试网段等
_BOGUS_NETS = [
    "0.0.0.0/8",
    "127.0.0.0/8",
    "169.254.0.0/16",
    "198.18.0.0/15",   # Clash / Surge 等代理工具的 TUN 假 IP 段
    "192.0.2.0/24",    # TEST-NET
    "198.51.100.0/24",  # TEST-NET-2
    "203.0.113.0/24",  # TEST-NET-3
    "224.0.0.0/4",     # 组播
    "240.0.0.0/4",     # 保留
]


def _ip_score(ip: str) -> int:
    """给候选 IPv4 打分：越高越可能是本机真实局域网地址，无效地址返回 -1。"""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return -1
    if a.version != 4:
        return -1
    for net in _BOGUS_NETS:
        if a in ipaddress.ip_network(net):
            return -1
    if a.is_private:
        first = int(ip.split(".")[0])
        if first == 192:   # 192.168.x.x 家庭/办公局域网最常见
            return 4
        if first in (10, 172):  # 10.x.x.x / 172.16–31.x.x
            return 3
        return 2
    return 1  # 公网地址，仅作最后备选


def _pick_reachable(source_ip: str, host: str | None) -> str:
    """收到报文的源地址 source_ip 才是可回连的真实地址，优先使用；
    仅当源地址异常时才退回设备自报的 host。"""
    if _ip_score(source_ip) >= 0:
        return source_ip
    if host and _ip_score(host) >= 0:
        return host
    return source_ip


# 广播目标缓存：接口很少变化，避免每 2 秒重复枚举
_BROADCAST_CACHE: tuple[float, set[str]] = (float("-inf"), {"255.255.255.255"})
_BROADCAST_TTL = 10.0


def _interface_broadcasts() -> set[str]:
    """返回每个网卡的子网定向广播地址（另含 255.255.255.255 兜底）。

    仅靠 255.255.255.255 时，系统只从“默认路由”那张网卡发出，
    多网卡（如装了 VirtualBox / VMware / 代理 TUN）时可能发错网卡，
    导致别的设备收不到。定向到各网卡自己的子网广播，能强制走对应网卡。
    """
    global _BROADCAST_CACHE
    now = time.monotonic()
    if now - _BROADCAST_CACHE[0] < _BROADCAST_TTL:
        return _BROADCAST_CACHE[1]

    targets = {"255.255.255.255"}
    try:
        import psutil
        for _, snics in psutil.net_if_addrs().items():
            for snic in snics:
                if snic.family != socket.AF_INET:
                    continue
                ip, mask = snic.address, snic.netmask
                if not ip or not mask or _ip_score(ip) < 0:
                    continue
                try:
                    net = ipaddress.IPv4Network(f"{ip}/{mask}", strict=False)
                    targets.add(str(net.broadcast_address))
                except ValueError:
                    continue
    except ImportError:
        pass

    _BROADCAST_CACHE = (now, targets)
    return targets


def local_ip() -> str:
    """获取本机真实局域网 IP（避开代理/VPN 的假 IP 段）。"""
    candidates: list[str] = []

    # 1) 枚举主机名解析出的所有 IPv4
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            candidates.append(info[4][0])
    except OSError:
        pass

    # 2) UDP connect 技巧作为补充候选
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        candidates.append(s.getsockname()[0])
        s.close()
    except OSError:
        pass

    best, best_score = "127.0.0.1", -1
    for ip in dict.fromkeys(candidates):
        sc = _ip_score(ip)
        if sc > best_score:
            best, best_score = ip, sc
    return best


def free_port() -> int:
    """获取一个空闲的 TCP 端口号。"""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("0.0.0.0", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class Discovery:
    """广播本机信息并收集在线设备列表。"""

    def __init__(self, node_id: str, name: str, http_port: int):
        self.node_id = node_id
        self.name = name
        self.http_port = http_port
        self.ip = local_ip()
        self.peers: dict[str, dict] = {}
        self._lock = threading.Lock()
        self._stopped = threading.Event()

    # ---- 生命周期 ---------------------------------------------------------
    def start(self) -> None:
        threading.Thread(target=self._listen, daemon=True, name="discovery-listen").start()
        threading.Thread(target=self._broadcast_loop, daemon=True, name="discovery-broadcast").start()
        threading.Thread(target=self._check_loop, daemon=True, name="discovery-check").start()

    def stop(self) -> None:
        self._stopped.set()

    # ---- 广播 -------------------------------------------------------------
    def _announce(self) -> None:
        msg = json.dumps(
            {
                "type": MAGIC,
                "id": self.node_id,
                "name": self.name,
                "host": self.ip,
                "port": self.http_port,
                "ts": time.time(),
            },
            ensure_ascii=False,
        )
        data = msg.encode("utf-8")
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        try:
            for target in _interface_broadcasts():
                try:
                    sock.sendto(data, (target, DISCOVERY_PORT))
                except OSError:
                    continue
        finally:
            sock.close()

    def _broadcast_loop(self) -> None:
        while not self._stopped.is_set():
            try:
                self._announce()
            except OSError:
                pass
            self._stopped.wait(HEARTBEAT_INTERVAL)

    # ---- 监听 -------------------------------------------------------------
    def _listen(self) -> None:
        while not self._stopped.is_set():
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    try:  # 部分平台允许复用端口，便于同机多开调试
                        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
                    except (AttributeError, OSError):
                        pass
                    sock.bind(("", DISCOVERY_PORT))
                    sock.settimeout(1.0)
                    while not self._stopped.is_set():
                        try:
                            data, addr = sock.recvfrom(65535)
                        except socket.timeout:
                            continue
                        self._receive(data, addr[0])
            except OSError:
                self._stopped.wait(HEARTBEAT_INTERVAL)

    def _receive(self, data: bytes, source_ip: str) -> None:
        try:
            msg = json.loads(data.decode("utf-8"))
        except (ValueError, RecursionError):
            return
        if not isinstance(msg, dict) or msg.get("type") != MAGIC:
            return
        peer_id, port = msg.get("id"), msg.get("port")
        if not isinstance(peer_id, str) or not peer_id or peer_id == self.node_id:
            return
        if type(port) is not int or not 1 <= port <= 65535:
            return
        host, name = msg.get("host"), msg.get("name")
        ip = _pick_reachable(source_ip, host if isinstance(host, str) else None)
        self._remember(peer_id, name if isinstance(name, str) else "", ip, port)

    def _remember(self, peer_id: str, name: str, ip: str, port: int) -> None:
        with self._lock:
            self.peers[peer_id] = {
                "id": peer_id,
                "name": name or peer_id[:8],
                "ip": ip,
                "port": port,
                "last_seen": time.time(),
                "seen_clock": time.monotonic(),
            }

    # ---- 在线状态 ---------------------------------------------------------
    @staticmethod
    def _probe(peer: dict) -> bool:
        conn = HTTPConnection(peer["ip"], peer["port"], timeout=1.0)
        try:
            conn.request("GET", "/")
            with conn.getresponse() as response:
                if response.status != 200:
                    return False
                info = json.loads(response.read(16384))
            return isinstance(info, dict) and info.get("id") == peer["id"]
        except (OSError, HTTPException, ValueError, RecursionError):
            return False
        finally:
            conn.close()

    def _check_loop(self) -> None:
        while not self._stopped.wait(PEER_CHECK_INTERVAL):
            self._check_peers()

    def _check_peers(self) -> None:
        with self._lock:
            peers = list(self.peers.values())
        for peer in peers:
            if self._stopped.is_set():
                return
            if time.monotonic() - peer["seen_clock"] < PEER_CHECK_INTERVAL:
                continue
            reachable = self._probe(peer)
            with self._lock:
                # 探测期间可能收到更新的发现消息。
                if self.peers.get(peer["id"]) is not peer:
                    continue
                now = time.monotonic()
                if reachable:
                    self.peers[peer["id"]] = {**peer, "last_seen": time.time(), "seen_clock": now}
                elif now - peer["seen_clock"] >= PEER_TIMEOUT:
                    self.peers.pop(peer["id"])

    # ---- 查询 -------------------------------------------------------------
    def online_peers(self) -> list[dict]:
        """返回按名称排序的在线设备，后台线程负责更新状态。"""
        with self._lock:
            return sorted(self.peers.values(), key=lambda p: p["name"].lower())
