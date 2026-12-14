"""mDNS(Bonjour) 设备发现：用 zeroconf 注册本机服务并实时发现其他设备。

需要第三方库 zeroconf（已加入 requirements.txt）。若未安装，
app.py 会自动回退到 discovery.py 的 UDP 广播发现。
"""
from __future__ import annotations

import socket
import threading
import time

from zeroconf import ServiceBrowser, ServiceInfo, Zeroconf

from discovery import _ip_score, local_ip

# mDNS 服务类型（约定：下划线开头，_tcp 表示基于 TCP 的 HTTP 服务）
SERVICE_TYPE = "_lanshare._tcp.local."

# 记录存活时间（秒）：设短一点，设备离线后能较快被移除
_TTL = 30

# 安全兜底：超过该时间无更新也主动移除（mDNS 正常会通过 remove_service 通知）
_PRUNE_SECONDS = 300


def _info_ips(info) -> list[str]:
    """取出 ServiceInfo 里的所有 IP 字符串（兼容不同 zeroconf 版本）。"""
    ips: list[str] = []
    try:
        ips.extend(info.parsed_addresses())
    except Exception:
        pass
    for raw in getattr(info, "addresses", None) or []:
        try:
            ips.append(socket.inet_ntoa(raw))
        except OSError:
            pass
    return ips


def _prop(info, key: bytes) -> str:
    v = (info.properties or {}).get(key)
    if isinstance(v, bytes):
        return v.decode("utf-8", "replace")
    return v or ""


class MdnsDiscovery:
    """与 UDP 版 Discovery 保持相同接口（start/stop/online_peers/name/ip）。"""

    def __init__(self, node_id: str, name: str, http_port: int):
        self.node_id = node_id
        self._name = name
        self.http_port = http_port
        self.ip = local_ip()
        self.peers: dict[str, dict] = {}
        self._lock = threading.Lock()
        self._zc: Zeroconf | None = None
        self._info: ServiceInfo | None = None
        self._browser: ServiceBrowser | None = None
        self._instance_name = f"{node_id}.{SERVICE_TYPE}"

    # ---- 生命周期 ---------------------------------------------------------
    @property
    def name(self) -> str:
        return self._name

    def rename(self, new_name: str) -> None:
        self._name = new_name
        self._reregister()

    def start(self) -> None:
        self._zc = Zeroconf()
        try:
            self._info = self._make_info()
            self._zc.register_service(self._info)
            self._browser = ServiceBrowser(self._zc, SERVICE_TYPE, self)
        except Exception:
            self.stop()
            raise

    def stop(self) -> None:
        try:
            if self._zc is not None:
                self._zc.close()
        except Exception:
            pass
        finally:
            self._zc = None

    # ---- 服务注册 ---------------------------------------------------------
    def _make_info(self) -> ServiceInfo:
        return ServiceInfo(
            SERVICE_TYPE,
            self._instance_name,
            addresses=[socket.inet_aton(self.ip)],
            port=self.http_port,
            properties={
                b"id": self.node_id.encode(),
                b"name": self._name.encode("utf-8"),
                b"host": self.ip.encode(),
            },
            host_ttl=_TTL,
            other_ttl=_TTL,
        )

    def _reregister(self) -> None:
        if self._zc is None or self._info is None:
            return
        try:
            self._info = self._make_info()
            self._zc.update_service(self._info)
        except Exception:
            pass

    # ---- ServiceBrowser 回调（zeroconf 后台线程中执行）--------------------
    def add_service(self, zc, type_, name) -> None:
        self._refresh(zc, name)

    def update_service(self, zc, type_, name) -> None:
        self._refresh(zc, name)

    def remove_service(self, zc, type_, name) -> None:
        peer_id = name[: -len(SERVICE_TYPE) - 1]
        if peer_id == self.node_id:
            return
        with self._lock:
            self.peers.pop(peer_id, None)

    def _refresh(self, zc, name) -> None:
        if self._zc is None:
            return
        info = zc.get_service_info(SERVICE_TYPE, name)
        if info is None:
            return
        peer_id = _prop(info, b"id") or name[: -len(SERVICE_TYPE) - 1]
        if peer_id == self.node_id:
            return
        ip = self._pick_ip(info)
        port = int(info.port or 0)
        if not ip or port <= 0:
            return
        with self._lock:
            self.peers[peer_id] = {
                "id": peer_id,
                "name": _prop(info, b"name") or peer_id[:8],
                "ip": ip,
                "port": port,
                "last_seen": time.time(),
            }

    @staticmethod
    def _pick_ip(info) -> str | None:
        candidates = list(dict.fromkeys(_info_ips(info)))
        host = _prop(info, b"host")
        if host:
            candidates.append(host)
        best, best_score = None, -1
        for ip in candidates:
            sc = _ip_score(ip)
            if sc > best_score:
                best, best_score = ip, sc
        return best

    # ---- 查询 -------------------------------------------------------------
    def online_peers(self) -> list[dict]:
        now = time.time()
        with self._lock:
            stale = [pid for pid, p in self.peers.items() if now - p["last_seen"] > _PRUNE_SECONDS]
            for pid in stale:
                self.peers.pop(pid, None)
            return sorted(self.peers.values(), key=lambda p: p["name"].lower())
