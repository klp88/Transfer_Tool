"""发送方：把文本或文件推送到指定设备的内嵌 HTTP 服务。

大文件按固定大小分块，多条连接并行上传。每一块在对端落盘后才算完成，
中途断开只要再次发送同一个文件，就会跳过已经完成的块。
"""
from __future__ import annotations

import hashlib
import os
import socket
import uuid
from pathlib import Path
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Callable, Optional

import requests
from requests.adapters import HTTPAdapter

from config import (
    HTTP_TIMEOUT,
    SOCKET_BUFFER,
    UPLOAD_BLOCK_RETRIES,
    UPLOAD_BLOCK_SIZE,
    UPLOAD_CONNECT_TIMEOUT,
    UPLOAD_PARALLEL,
    UPLOAD_READ_TIMEOUT,
    block_count,
    block_length,
)

# 旧协议整文件上传的读块大小
CHUNK_SIZE = UPLOAD_BLOCK_SIZE
_BLOCK_TIMEOUT = (UPLOAD_CONNECT_TIMEOUT, UPLOAD_READ_TIMEOUT)
_SAMPLE = 64 * 1024


class _LegacyPeer(Exception):
    """对端没有分块续传接口。"""


class _FastAdapter(HTTPAdapter):
    """放大 TCP 缓冲。局域网上传的瓶颈经常是默认的小窗口，而不是磁盘。"""

    def __init__(self, pool: int):
        super().__init__(pool_connections=pool, pool_maxsize=pool, max_retries=0)

    def init_poolmanager(self, connections, maxsize, block=False, **kwargs):
        kwargs["socket_options"] = [
            (socket.IPPROTO_TCP, socket.TCP_NODELAY, 1),
            (socket.SOL_SOCKET, socket.SO_SNDBUF, SOCKET_BUFFER),
            (socket.SOL_SOCKET, socket.SO_RCVBUF, SOCKET_BUFFER),
        ]
        return super().init_poolmanager(connections, maxsize, block, **kwargs)


def _sender_key() -> str:
    """同一台电脑上的续传身份。用主机名，重启程序后仍然对得上断点。"""
    return socket.gethostname() or "device"


def list_folder_files(root: str) -> tuple[list[tuple[str, str]], list[str]]:
    """列出文件夹里要发送的文件。

    返回 (绝对路径, 接收端相对路径) 和跳过的项目。相对路径带上文件夹名，
    这样对方的 received/ 里会得到同样的目录结构。不跟随符号链接。
    """
    root_path = Path(root).resolve()
    if not root_path.is_dir():
        raise NotADirectoryError(str(root_path))
    top = root_path.name or "folder"
    items: list[tuple[str, str]] = []
    skipped: list[str] = []

    def _onerror(err: OSError) -> None:
        skipped.append(str(getattr(err, "filename", None) or err))

    for dirpath, dirnames, filenames in os.walk(root_path, followlinks=False, onerror=_onerror):
        kept: list[str] = []
        for dirname in sorted(dirnames):
            child = Path(dirpath) / dirname
            if child.is_symlink():
                skipped.append(str(child))
                continue
            kept.append(dirname)
        dirnames[:] = kept
        for filename in sorted(filenames):
            full = Path(dirpath) / filename
            if full.is_symlink():
                skipped.append(str(full))
                continue
            try:
                if not full.is_file():
                    continue
            except OSError:
                skipped.append(str(full))
                continue
            rel = full.relative_to(root_path).as_posix()
            items.append((str(full), f"{top}/{rel}"))
    return items, skipped


def file_upload_id(path: str, rel_name: str | None = None, sender_key: str | None = None) -> dict:
    """生成续传身份。文件名、大小、修改时间或内容样本变了，就会另起一次传输。"""
    name = (rel_name or os.path.basename(path)).replace("\\", "/")
    st = os.stat(path)
    size = st.st_size
    mtime_ns = getattr(st, "st_mtime_ns", int(st.st_mtime * 1_000_000_000))
    digest = hashlib.sha256()
    digest.update(name.encode("utf-8", "surrogateescape"))
    digest.update(b"\0")
    digest.update(str(size).encode())
    digest.update(b"\0")
    digest.update(str(mtime_ns).encode())
    digest.update(b"\0")
    digest.update((sender_key if sender_key is not None else _sender_key()).encode("utf-8", "surrogateescape"))
    with open(path, "rb") as f:
        digest.update(f.read(_SAMPLE))
        if size > _SAMPLE:
            f.seek(size - _SAMPLE)
            digest.update(f.read(_SAMPLE))
    return {"name": name, "size": size, "mtime_ns": mtime_ns, "upload_id": digest.hexdigest()}


class Sender:
    """封装到对端设备的 HTTP 请求。"""

    @staticmethod
    def _base(peer: dict) -> str:
        return f"http://{peer['ip']}:{peer['port']}"

    @staticmethod
    def _session() -> requests.Session:
        session = requests.Session()
        # 直连对端。系统里的 HTTP 代理会把局域网流量拐走，又慢又容易超时。
        session.trust_env = False
        pool = UPLOAD_PARALLEL
        session.mount("http://", _FastAdapter(pool))
        return session

    @staticmethod
    def send_text(peer: dict, text: str, from_name: str) -> dict:
        url = Sender._base(peer) + "/text"
        with Sender._session() as session:
            r = session.post(
                url, json={"text": text, "from_name": from_name}, timeout=HTTP_TIMEOUT
            )
        r.raise_for_status()
        return r.json()

    @staticmethod
    def send_files(
        peer: dict,
        paths: list[str],
        from_name: str,
        progress_cb: Optional[Callable[..., None]] = None,
        log_cb: Optional[Callable[[str], None]] = None,
        rel_names: Optional[list[str]] = None,
    ) -> dict:
        """发送多个文件。支持断点续传和并行分块。

        rel_names 与 paths 一一对应，用于保留文件夹里的相对路径。
        progress_cb(done, total, current_name, fresh)：
        done 含对端已经有的字节，fresh 只计这次真正发出去的字节。
        """
        if not paths:
            return {"ok": True, "saved": [], "fresh": 0, "total": 0}
        if rel_names is None:
            rel_names = [os.path.basename(p) for p in paths]
        if len(rel_names) != len(paths):
            raise ValueError("文件路径数量不一致")
        total = sum(os.path.getsize(p) for p in paths)
        with Sender._session() as session:
            try:
                saved, fresh = Sender._send_resumable(
                    session, peer, paths, rel_names, from_name, total, progress_cb, log_cb
                )
            except _LegacyPeer:
                if log_cb and any("/" in name or "\\" in name for name in rel_names):
                    log_cb("对方还是旧版本，文件夹会拆成单个文件接收。")
                saved = Sender._send_legacy(session, peer, paths, from_name, total, progress_cb)
                fresh = total
        return {"ok": True, "saved": saved, "fresh": fresh, "total": total}

    @staticmethod
    def _send_resumable(session, peer, paths, rel_names, from_name, total, progress_cb, log_cb):
        # 多个文件算一批。对端攒到这批结束再弹一次窗，不用每个文件点一次确定。
        batch_id = uuid.uuid4().hex if len(paths) > 1 else None
        try:
            return Sender._send_resumable_once(
                session, peer, paths, rel_names, from_name, total, progress_cb, log_cb, batch_id
            )
        finally:
            if batch_id:
                Sender._finish_batch(session, peer, batch_id)

    @staticmethod
    def _send_resumable_once(
        session, peer, paths, rel_names, from_name, total, progress_cb, log_cb, batch_id
    ):
        tokens = [file_upload_id(path, rel) for path, rel in zip(paths, rel_names)]
        opened: list[dict] = []
        for path, token in zip(paths, tokens):
            info = Sender._open_upload(
                session, peer, token, from_name, batch_id, len(paths) if batch_id else 0
            )
            info["_path"] = path
            info["_name"] = token["name"]
            opened.append(info)
            resumed = Sender._covered(info["received"], info["size"], info["block"])
            if resumed > 0 and info["size"] > 0 and not info.get("complete") and log_cb:
                pct = resumed * 100 // info["size"]
                log_cb(f"断点续传：{token['name']} 从 {pct}% 继续")

        states = []
        tasks = []
        saved_ids: dict[str, dict] = {}
        for info in opened:
            received = set(int(i) for i in info.get("received", []))
            state = {
                "path": info["_path"],
                "name": info["_name"],
                "upload_id": info["upload_id"],
                "size": info["size"],
                "block": info["block"],
                "received": received,
            }
            states.append(state)
            if info.get("complete") and info.get("saved"):
                saved_ids[state["upload_id"]] = info["saved"]
                continue
            nblocks = block_count(state["size"], state["block"])
            for index in range(nblocks):
                if index not in received:
                    tasks.append((state, index))

        fresh = 0
        counted: set[tuple[str, int]] = set()
        lock = threading.Lock()
        stop = threading.Event()
        errors: list[BaseException] = []

        def report(name: str) -> None:
            if not progress_cb:
                return
            covered = sum(Sender._covered(s["received"], s["size"], s["block"]) for s in states)
            progress_cb(covered, total, name, fresh)

        if states:
            report(states[0]["name"])

        def upload_one(state: dict, index: int) -> None:
            nonlocal fresh
            if stop.is_set():
                return
            with lock:
                if state.get("sealed") or index in state["received"]:
                    return
            length = block_length(index, state["size"], state["block"])
            data = Sender._read_span(state["path"], index * state["block"], length)
            if stop.is_set():
                return
            body = Sender._put_block(session, peer, state["upload_id"], index, data)
            with lock:
                key = (state["upload_id"], index)
                if key not in counted:
                    counted.add(key)
                    fresh += length
                state["received"].add(index)
                if body.get("complete") and body.get("saved"):
                    saved_ids[state["upload_id"]] = body["saved"]
                    state["sealed"] = True
                    state["received"].update(range(block_count(state["size"], state["block"])))
                report(state["name"])

        workers = min(UPLOAD_PARALLEL, len(tasks)) or 1
        if tasks:
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="upload") as pool:
                futures = [
                    pool.submit(Sender._guard, upload_one, state, index, errors, stop)
                    for state, index in tasks
                ]
                for future in as_completed(futures):
                    future.result()

        saved = []
        for state in states:
            item = saved_ids.get(state["upload_id"])
            if item is not None:
                saved.append(item)
        if len(saved) != len(states):
            if errors:
                raise errors[0]
            raise RuntimeError("对端没有返回全部文件的保存结果")
        return saved, fresh

    @staticmethod
    def _guard(fn, state, index, errors, stop) -> None:
        try:
            fn(state, index)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
            stop.set()

    @staticmethod
    def _open_upload(
        session, peer, token: dict, from_name: str, batch_id: str | None = None, batch_total: int = 0
    ) -> dict:
        url = Sender._base(peer) + "/upload/open"
        payload = {
            "upload_id": token["upload_id"],
            "name": token["name"],
            "size": token["size"],
            "block": UPLOAD_BLOCK_SIZE,
            "from": from_name,
        }
        if batch_id and batch_total > 1:
            payload["batch"] = batch_id
            payload["batch_total"] = batch_total
        try:
            r = session.post(url, json=payload, timeout=HTTP_TIMEOUT)
        except requests.ConnectionError:
            raise
        if r.status_code == 404:
            raise _LegacyPeer()
        r.raise_for_status()
        info = r.json()
        info["upload_id"] = token["upload_id"]
        return info

    @staticmethod
    def _put_block(session, peer, upload_id: str, index: int, data: bytes) -> dict:
        url = Sender._base(peer) + "/upload/block"
        last: Exception | None = None
        attempts = UPLOAD_BLOCK_RETRIES + 1
        for attempt in range(attempts):
            try:
                r = session.put(
                    url,
                    params={"id": upload_id, "index": index},
                    data=data,
                    headers={"Content-Type": "application/octet-stream"},
                    timeout=_BLOCK_TIMEOUT,
                )
                if r.status_code == 404 and attempt + 1 < attempts:
                    # 对端可能刚重启，元数据还在磁盘上，再试一次即可载入。
                    last = requests.HTTPError(f"断点暂时不可用：{r.status_code}")
                    time.sleep(0.2 * (attempt + 1))
                    continue
                r.raise_for_status()
                return r.json()
            except (requests.ConnectionError, requests.Timeout) as exc:
                last = exc
                if attempt + 1 >= attempts:
                    break
                time.sleep(0.25 * (attempt + 1))
            except requests.HTTPError as exc:
                status = exc.response.status_code if exc.response is not None else 0
                if 500 <= status < 600 and attempt + 1 < attempts:
                    last = exc
                    time.sleep(0.25 * (attempt + 1))
                    continue
                raise
        assert last is not None
        raise last

    @staticmethod
    def _finish_batch(session, peer, batch_id: str) -> None:
        url = Sender._base(peer) + "/upload/batch/done"
        try:
            session.post(url, json={"batch": batch_id}, timeout=HTTP_TIMEOUT)
        except requests.RequestException:
            return

    @staticmethod
    def _read_span(path: str, start: int, length: int) -> bytes:
        with open(path, "rb") as f:
            f.seek(start)
            buf = bytearray()
            while len(buf) < length:
                chunk = f.read(length - len(buf))
                if not chunk:
                    break
                buf += chunk
        if len(buf) != length:
            raise OSError(f"文件在发送过程中变短了：{os.path.basename(path)}")
        return bytes(buf)

    @staticmethod
    def _covered(received, size: int, block: int) -> int:
        return sum(block_length(i, size, block) for i in received)

    @staticmethod
    def _send_legacy(session, peer, paths, from_name, total, progress_cb) -> list:
        counter = [0]
        saved = []
        for path in paths:
            res = Sender._send_one_legacy(session, peer, path, from_name, counter, total, progress_cb)
            saved.extend(res.get("saved", []))
        return saved

    @staticmethod
    def _send_one_legacy(session, peer, path, from_name, counter, total, progress_cb):
        url = Sender._base(peer) + "/file"
        name = os.path.basename(path)

        def gen():
            with open(path, "rb") as f:
                while True:
                    chunk = f.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    counter[0] += len(chunk)
                    if progress_cb:
                        progress_cb(counter[0], total, name, counter[0])
                    yield chunk

        r = session.post(
            url,
            params={"name": name, "from": from_name},
            data=gen(),
            headers={"Content-Type": "application/octet-stream"},
            timeout=3600,
        )
        r.raise_for_status()
        return r.json()
