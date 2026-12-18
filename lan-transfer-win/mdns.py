"""同时用 mDNS(Bonjour) 和 UDP 广播发现局域网设备。

需要第三方库 zeroconf（已加入 requirements.txt）。若未安装，
app.py 会自动回退到 discovery.py 的 UDP 广播发现。
"""
from __future__ import annotations

import socket

from zeroconf import ServiceBrowser, ServiceInfo, Zeroconf

from discovery import Discovery, _ip_score

# mDNS 服务类型（约定：下划线开头，_tcp 表示基于 TCP 的 HTTP 服务）
SERVICE_TYPE = "_lanshare._tcp.local."

# mDNS 服务记录在缓存中的有效期（秒）
_TTL = 30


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


class MdnsDiscovery(Discovery):
    """将两个来源的发现结果按设备 ID 写入同一在线列表。"""

    def __init__(self, node_id: str, name: str, http_port: int):
        super().__init__(node_id, name, http_port)
        self._zc: Zeroconf | None = None
        self._info: ServiceInfo | None = None
        self._browser: ServiceBrowser | None = None
        self._instance_name = f"{node_id}.{SERVICE_TYPE}"

    # ---- 生命周期 ---------------------------------------------------------
    def rename(self, new_name: str) -> None:
        self.name = new_name
        self._reregister()

    def start(self) -> None:
        self._zc = Zeroconf()
        try:
            self._info = self._make_info()
            self._zc.register_service(self._info)
            self._browser = ServiceBrowser(self._zc, SERVICE_TYPE, self)
            super().start()
        except Exception:
            self.stop()
            raise

    def stop(self) -> None:
        super().stop()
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
                b"name": self.name.encode("utf-8"),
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
        # mDNS 记录可能只是过期，在线状态由 UDP 心跳和 HTTP 探测共同维护。
        pass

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
        self._remember(peer_id, _prop(info, b"name"), ip, port)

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
