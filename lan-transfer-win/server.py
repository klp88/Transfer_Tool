"""内嵌 FastAPI 服务器：接收来自其他设备推送的文件与文本。

文件走分块上传：每块写入预分配文件的对应位置，进度记在本地，
中断后发送方只补未完成的块。多块可以并行写入。
"""
from __future__ import annotations

import asyncio
import ctypes
import json
import os
import re
import socket
import threading
import time
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse

from config import (
    MAX_BLOCK_SIZE,
    MAX_TEXT_LEN,
    MIN_BLOCK_SIZE,
    PARTIAL_TTL,
    RECEIVED_DIR,
    SOCKET_BUFFER,
    UPLOAD_BLOCK_SIZE,
    UPLOAD_COMPLETE_GRACE,
    block_count,
    block_length,
)

_UPLOAD_ID = re.compile(r"^[0-9a-f]{64}$")
_RESERVED_NAME = {
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}


def safe_relative(name: str) -> Path:
    """把对方传来的相对路径收成接收目录内的安全路径，拒绝绝对路径和 .. 。"""
    text = str(name).replace("\\", "/").strip()
    if not text or text.startswith(("/", "~")):
        raise ValueError("无效的文件路径")
    parts = text.split("/")
    if len(parts) > 80:
        raise ValueError("目录层级过深")
    cleaned: list[str] = []
    for part in parts:
        if part in ("", ".", "..") or part.endswith((" ", ".")) or ":" in part:
            raise ValueError("无效的文件路径")
        if any(c in part for c in '<>"|?*') or any(ord(c) < 32 for c in part):
            raise ValueError("无效的文件路径")
        if len(part) > 255 or part.lower().split(".", 1)[0] in _RESERVED_NAME:
            raise ValueError("无效的文件路径")
        cleaned.append(part)
    if sum(len(part) + 1 for part in cleaned) > 1024:
        raise ValueError("路径过长")
    return Path(*cleaned)


def _mkdir(path: Path) -> None:
    """并发创建同一层目录时，后到的一方会看到目录已经存在。"""
    for _ in range(4):
        try:
            path.mkdir(parents=True, exist_ok=True)
            return
        except FileExistsError:
            if path.is_dir():
                return
    path.mkdir(parents=True, exist_ok=True)


def _tune_socket(request: Request) -> None:
    """放大已接受连接的缓冲，并关闭 Nagle，减少局域网吞吐损失。"""
    transport = request.scope.get("transport")
    if transport is None:
        return
    raw = transport.get_extra_info("socket")
    if raw is None:
        return
    try:
        raw.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        raw.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, SOCKET_BUFFER)
        raw.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, SOCKET_BUFFER)
    except OSError:
        pass


def allocate_sparse(path: Path, size: int) -> None:
    """把文件扩到 size 字节。NTFS 上标成稀疏文件，避免先写满一整片 0。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        _win_allocate(path, size)
        return
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o644)
    try:
        os.ftruncate(fd, size)
    finally:
        os.close(fd)


def _win_allocate(path: Path, size: int) -> None:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
    ]
    kernel32.CreateFileW.restype = ctypes.c_void_p
    kernel32.DeviceIoControl.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_uint32),
        ctypes.c_void_p,
    ]
    kernel32.DeviceIoControl.restype = ctypes.c_int
    kernel32.SetFilePointerEx.argtypes = [
        ctypes.c_void_p,
        ctypes.c_longlong,
        ctypes.c_void_p,
        ctypes.c_uint32,
    ]
    kernel32.SetFilePointerEx.restype = ctypes.c_int
    kernel32.SetEndOfFile.argtypes = [ctypes.c_void_p]
    kernel32.SetEndOfFile.restype = ctypes.c_int
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_int

    generic_write = 0x40000000
    share = 0x1 | 0x2 | 0x4
    open_always = 4
    normal = 0x80
    fsctl_set_sparse = 0x000900C4
    invalid = ctypes.c_void_p(-1).value

    handle = kernel32.CreateFileW(str(path), generic_write, share, None, open_always, normal, None)
    if not handle or handle == invalid:
        raise OSError(ctypes.get_last_error(), f"无法创建断点文件：{path}")
    try:
        returned = ctypes.c_uint32(0)
        kernel32.DeviceIoControl(
            handle, fsctl_set_sparse, None, 0, None, 0, ctypes.byref(returned), None
        )
        if not kernel32.SetFilePointerEx(handle, size, None, 0):
            raise OSError(ctypes.get_last_error(), "SetFilePointerEx 失败")
        if not kernel32.SetEndOfFile(handle):
            raise OSError(ctypes.get_last_error(), "SetEndOfFile 失败")
    finally:
        kernel32.CloseHandle(handle)


def write_at(path: Path, offset: int, data: bytes) -> None:
    """写入文件的指定偏移。调用方保证同一文件不会并发写。"""
    view = memoryview(data)
    with open(path, "r+b", buffering=0) as f:
        f.seek(offset)
        written = 0
        while written < len(view):
            n = f.write(view[written:])
            if n == 0:
                raise OSError(f"写入中断：{path}")
            written += n


class _UploadStore:
    """管理未完成的分块上传，进度落在磁盘上，进程重启后仍可续传。"""

    def __init__(self, received_dir: Path, push) -> None:
        self.received_dir = received_dir
        self.partial_dir = received_dir.parent / ".transfer-partials"
        self.partial_dir.mkdir(parents=True, exist_ok=True)
        self._push = push
        self._guard = threading.Lock()
        self._grace_lock = threading.Lock()
        self._states: dict[str, dict] = {}
        self._file_locks: dict[str, threading.Lock] = {}
        self._grace: dict[str, tuple[float, dict]] = {}
        self._batch_lock = threading.Lock()
        self._batches: dict[str, dict] = {}
        self._cleanup()

    def _cleanup(self) -> None:
        now = time.time()
        for meta in self.partial_dir.glob("*.json"):
            if not _UPLOAD_ID.match(meta.stem):
                continue
            created = meta.stat().st_mtime
            try:
                payload = json.loads(meta.read_text(encoding="utf-8"))
                created = float(payload.get("created", created))
            except (OSError, json.JSONDecodeError, TypeError, ValueError):
                pass
            if now - created > PARTIAL_TTL:
                meta.unlink(missing_ok=True)
                meta.with_suffix(".part").unlink(missing_ok=True)
        for tmp in self.partial_dir.glob("*.json.tmp"):
            tmp.unlink(missing_ok=True)

    def open(
        self,
        upload_id: str,
        name: str,
        size: int,
        block: int,
        from_name: str,
        batch: str | None = None,
        batch_total: int = 0,
    ) -> dict:
        with self._guard:
            self._purge_grace()
            st = self._states.get(upload_id)
            if st is not None and st["done"]:
                # 上一次已经传完。再打开就是一次新的发送，另存一份。
                self._states.pop(upload_id, None)
                st = None
            if st is None:
                st = self._load(upload_id)
            if st is not None and st["size"] != size:
                self._discard(st)
                st = None
            if st is None:
                st = self._create(upload_id, name, size, block, from_name)
            self._states[upload_id] = st
            lock = self._file_locks.setdefault(upload_id, threading.Lock())
        # 文件锁和 _guard 不能嵌套，否则和正在写入的分块互相等待。
        with lock:
            st["batch"] = batch or None
            st["batch_total"] = int(batch_total or 0)
            nblocks = block_count(st["size"], st["block"])
            saved = st.get("saved")
            if nblocks == 0 and not st["done"]:
                saved = self._finalize_empty(st)
            elif nblocks > 0 and len(st["received"]) >= nblocks and not st["done"]:
                saved = self._finalize(st)
            return self._public(st, saved)

    def write_block(self, upload_id: str, index: int, data: bytes) -> dict | None:
        with self._guard:
            self._purge_grace()
            st = self._states.get(upload_id)
            if st is None:
                st = self._load(upload_id)
                if st is not None:
                    self._states[upload_id] = st
            if st is None or st["done"]:
                saved = self._grace_saved(upload_id)
                if saved is None and st is not None and st.get("saved"):
                    saved = st["saved"]
                if saved is not None:
                    return {"ok": True, "complete": True, "saved": saved}
                return None
            nblocks = block_count(st["size"], st["block"])
            if index < 0 or index >= nblocks:
                raise ValueError("分块序号超出范围")
            length = block_length(index, st["size"], st["block"])
            if len(data) != length:
                raise ValueError("分块长度不匹配")
            lock = self._file_locks.setdefault(upload_id, threading.Lock())

        with lock:
            if st["done"]:
                return {"ok": True, "complete": True, "saved": st["saved"]}
            if index in st["received"]:
                return self._status(st, False)
            write_at(st["part"], index * st["block"], data)
            st["received"].add(index)
            self._save_meta(st)
            if len(st["received"]) >= nblocks:
                saved = self._finalize(st)
                return {
                    "ok": True,
                    "complete": True,
                    "saved": saved,
                    "received": nblocks,
                    "total": nblocks,
                }
            return self._status(st, False)

    def _status(self, st: dict, complete: bool) -> dict:
        nblocks = block_count(st["size"], st["block"])
        body = {
            "ok": True,
            "complete": complete,
            "received": len(st["received"]),
            "total": nblocks,
        }
        if st.get("saved"):
            body["saved"] = st["saved"]
            body["complete"] = True
        return body

    def _public(self, st: dict, saved: dict | None) -> dict:
        body = {
            "ok": True,
            "upload_id": st["id"],
            "block": st["block"],
            "size": st["size"],
            "received": sorted(st["received"]),
            "complete": bool(st["done"]),
        }
        if saved:
            body["saved"] = saved
        return body

    def _create(self, upload_id: str, name: str, size: int, block: int, from_name: str) -> dict:
        part = self.partial_dir / f"{upload_id}.part"
        meta = self.partial_dir / f"{upload_id}.json"
        if size > 0:
            allocate_sparse(part, size)
        st = {
            "id": upload_id,
            "name": name,
            "size": size,
            "block": block,
            "from": from_name,
            "received": set(),
            "part": part,
            "meta": meta,
            "created": time.time(),
            "done": False,
            "saved": None,
        }
        self._file_locks[upload_id] = threading.Lock()
        self._save_meta(st)
        return st

    def _load(self, upload_id: str) -> dict | None:
        meta = self.partial_dir / f"{upload_id}.json"
        part = self.partial_dir / f"{upload_id}.part"
        if not meta.is_file():
            return None
        try:
            payload = json.loads(meta.read_text(encoding="utf-8"))
            size = int(payload["size"])
            block = int(payload["block"])
            created = float(payload.get("created", meta.stat().st_mtime))
            received = {int(i) for i in payload.get("received", [])}
            name = safe_relative(str(payload.get("name") or "unnamed.bin")).as_posix()
            from_name = str(payload.get("from") or "unknown")
        except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError):
            meta.unlink(missing_ok=True)
            return None
        if time.time() - created > PARTIAL_TTL:
            self._unlink(meta, part)
            return None
        if size > 0 and (not part.is_file() or part.stat().st_size != size):
            self._unlink(meta, part)
            return None
        if not (MIN_BLOCK_SIZE <= block <= MAX_BLOCK_SIZE):
            self._unlink(meta, part)
            return None
        return {
            "id": upload_id,
            "name": name,
            "size": size,
            "block": block,
            "from": from_name,
            "received": received,
            "part": part,
            "meta": meta,
            "created": created,
            "done": False,
            "saved": None,
        }

    def _save_meta(self, st: dict) -> None:
        payload = {
            "name": st["name"],
            "size": st["size"],
            "block": st["block"],
            "from": st["from"],
            "received": sorted(st["received"]),
            "created": st["created"],
        }
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        tmp = st["meta"].with_suffix(".json.tmp")
        tmp.write_bytes(raw)
        os.replace(tmp, st["meta"])

    def _destination(self, name: str) -> Path:
        rel = safe_relative(name)
        root = self.received_dir.resolve()
        parent = (self.received_dir / rel.parent).resolve()
        if parent != root and root not in parent.parents:
            raise ValueError("路径超出接收目录")
        _mkdir(self.received_dir / rel.parent)
        return Receiver._unique(self.received_dir / rel)

    def _finalize_empty(self, st: dict) -> dict:
        dest = self._destination(st["name"])
        dest.write_bytes(b"")
        return self._commit(st, dest)

    def _finalize(self, st: dict) -> dict:
        dest = self._destination(st["name"])
        part = st["part"]
        last_error: Exception | None = None
        for attempt in range(6):
            try:
                os.replace(part, dest)
                last_error = None
                break
            except PermissionError as exc:
                last_error = exc
                time.sleep(0.05 * (attempt + 1))
        if last_error is not None:
            raise last_error
        return self._commit(st, dest)

    def _commit(self, st: dict, dest: Path) -> dict:
        st["meta"].unlink(missing_ok=True)
        saved = {"name": st["name"], "path": str(dest), "size": dest.stat().st_size}
        st["done"] = True
        st["saved"] = saved
        with self._grace_lock:
            self._grace[st["id"]] = (time.time(), saved)
        self._remember(st, saved)
        return saved

    def _remember(self, st: dict, saved: dict) -> None:
        """单个文件立刻提示。同一批里的文件先攒着，齐了再提示一次。"""
        batch = st.get("batch") or ""
        total = int(st.get("batch_total") or 0)
        if not batch or total < 2:
            self._emit_files(st["from"], [saved])
            return
        emit: tuple[str, list[dict]] | None = None
        with self._batch_lock:
            entry = self._batches.get(batch)
            if entry is None:
                entry = {
                    "from": st["from"],
                    "total": total,
                    "files": [],
                    "ids": set(),
                    "sent": False,
                }
                self._batches[batch] = entry
            if entry["sent"] or st["id"] in entry["ids"]:
                return
            entry["ids"].add(st["id"])
            entry["files"].append(saved)
            if len(entry["ids"]) >= entry["total"]:
                entry["sent"] = True
                emit = (entry["from"], list(entry["files"]))
        if emit:
            self._emit_files(emit[0], emit[1])

    def finish_batch(self, batch: str) -> int:
        """发送方宣告这批结束。还没提示过的话，把已经收到的文件合成一次提示。"""
        emit: tuple[str, list[dict]] | None = None
        with self._batch_lock:
            entry = self._batches.get(batch)
            if entry is None or entry["sent"]:
                return 0
            entry["sent"] = True
            if not entry["files"]:
                return 0
            emit = (entry["from"], list(entry["files"]))
        self._emit_files(emit[0], emit[1])
        return len(emit[1])

    def _emit_files(self, frm: str, files: list[dict]) -> None:
        self._push({"type": "files", "from": frm, "files": files, "ts": time.time()})

    def _discard(self, st: dict) -> None:
        self._states.pop(st["id"], None)
        self._unlink(st["meta"], st["part"])

    @staticmethod
    def _unlink(meta: Path, part: Path) -> None:
        meta.unlink(missing_ok=True)
        part.unlink(missing_ok=True)

    def _grace_saved(self, upload_id: str) -> dict | None:
        with self._grace_lock:
            item = self._grace.get(upload_id)
            if item is None:
                return None
            ts, saved = item
            if time.time() - ts > UPLOAD_COMPLETE_GRACE or not Path(saved["path"]).is_file():
                self._grace.pop(upload_id, None)
                return None
            return saved

    def _purge_grace(self) -> None:
        now = time.time()
        with self._grace_lock:
            expired = [key for key, (ts, _) in self._grace.items() if now - ts > UPLOAD_COMPLETE_GRACE]
            for key in expired:
                self._grace.pop(key, None)


class Receiver:
    """接收方：跑一个 FastAPI 服务，把收到的内容转成事件交给 GUI。"""

    def __init__(self, node_id: str, name: str, received_dir: str | Path | None = None):
        self.node_id = node_id
        self.name = name
        self.received_dir = Path(received_dir or RECEIVED_DIR)
        self.received_dir.mkdir(parents=True, exist_ok=True)
        self._events: list[dict] = []
        self._lock = threading.Lock()
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None
        self.uploads = _UploadStore(self.received_dir, self._push)
        self.app = self._build_app()

    # ---- 事件队列（供 GUI 轮询） ------------------------------------------
    def _push(self, event: dict) -> None:
        with self._lock:
            self._events.append(event)

    def pop_events(self) -> list[dict]:
        with self._lock:
            ev = self._events[:]
            self._events.clear()
        return ev

    # ---- 路由 -------------------------------------------------------------
    def _build_app(self):
        app = FastAPI(title="LAN Share", docs_url=None, redoc_url=None, openapi_url=None)

        @app.get("/")
        async def info():
            return {"id": self.node_id, "name": self.name}

        @app.post("/text")
        async def recv_text(payload: dict):
            text = payload.get("text")
            if not isinstance(text, str):
                return JSONResponse({"ok": False, "error": "bad payload"}, status_code=400)
            text = text[:MAX_TEXT_LEN]
            from_name = payload.get("from_name", "unknown")
            self._push({"type": "text", "from": from_name, "text": text, "ts": time.time()})
            return {"ok": True}

        @app.post("/upload/open")
        async def upload_open(request: Request, payload: dict):
            _tune_socket(request)
            upload_id = str(payload.get("upload_id") or "")
            if not _UPLOAD_ID.match(upload_id):
                return JSONResponse({"ok": False, "error": "无效的上传编号"}, status_code=400)
            try:
                size = int(payload["size"])
                block = int(payload.get("block") or UPLOAD_BLOCK_SIZE)
            except (KeyError, TypeError, ValueError):
                return JSONResponse({"ok": False, "error": "无效的上传参数"}, status_code=400)
            if size < 0:
                return JSONResponse({"ok": False, "error": "无效的文件大小"}, status_code=400)
            if not (MIN_BLOCK_SIZE <= block <= MAX_BLOCK_SIZE):
                return JSONResponse({"ok": False, "error": "无效的分块大小"}, status_code=400)
            try:
                name = safe_relative(str(payload.get("name") or "unnamed.bin")).as_posix()
            except ValueError as exc:
                return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
            from_name = str(payload.get("from") or "unknown")[:200]
            batch = str(payload.get("batch") or "")
            try:
                batch_total = int(payload.get("batch_total") or 0)
            except (TypeError, ValueError):
                batch_total = 0
            if not re.fullmatch(r"[0-9a-f]{32}", batch) or not (2 <= batch_total <= 100_000):
                batch = ""
                batch_total = 0
            try:
                return await asyncio.to_thread(
                    self.uploads.open,
                    upload_id,
                    name,
                    size,
                    block,
                    from_name,
                    batch,
                    batch_total,
                )
            except ValueError as exc:
                return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
            except OSError as exc:
                return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)

        @app.put("/upload/block")
        async def upload_block(
            request: Request,
            upload_id: str = Query(..., alias="id"),
            index: int = Query(...),
        ):
            _tune_socket(request)
            if not _UPLOAD_ID.match(upload_id):
                return JSONResponse({"ok": False, "error": "无效的上传编号"}, status_code=400)
            body = await request.body()
            try:
                result = await asyncio.to_thread(self.uploads.write_block, upload_id, index, body)
            except ValueError as exc:
                return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
            except OSError as exc:
                return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)
            if result is None:
                return JSONResponse({"ok": False, "error": "没有这次上传的断点"}, status_code=404)
            return result

        @app.post("/upload/batch/done")
        async def upload_batch_done(payload: dict):
            batch = str(payload.get("batch") or "")
            if not re.fullmatch(r"[0-9a-f]{32}", batch):
                return JSONResponse({"ok": False, "error": "无效的批次"}, status_code=400)
            count = await asyncio.to_thread(self.uploads.finish_batch, batch)
            return {"ok": True, "files": count}

        @app.post("/file")
        async def recv_file(
            request: Request,
            name: str = Query("unnamed.bin"),
            from_name: str = Query("unknown", alias="from"),
        ):
            """旧版整文件上传，留给还没升级的对端。"""
            _tune_socket(request)
            safe_name = Path(name).name or "unnamed.bin"
            dest = self._unique(self.received_dir / safe_name)
            with dest.open("wb") as f:
                async for chunk in request.stream():
                    f.write(chunk)
            size = dest.stat().st_size
            saved = {"name": safe_name, "path": str(dest), "size": size}
            self._push({"type": "files", "from": from_name, "files": [saved], "ts": time.time()})
            return {"ok": True, "saved": [saved]}

        return app

    @staticmethod
    def _unique(path: Path) -> Path:
        """文件名冲突时追加序号，避免覆盖已有文件。"""
        if not path.exists():
            return path
        stem, suffix = path.stem, path.suffix
        i = 1
        while True:
            cand = path.with_name(f"{stem} ({i}){suffix}")
            if not cand.exists():
                return cand
            i += 1

    # ---- 生命周期 ---------------------------------------------------------
    def start(self, port: int) -> None:
        config = uvicorn.Config(
            self.app,
            host="0.0.0.0",
            port=port,
            log_level="warning",
            access_log=False,
            timeout_keep_alive=60,
            # 双击启动用的是无控制台的 pythonw，默认日志会去探测 stdout 然后直接退出。
            use_colors=False,
        )
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._server.run, daemon=True, name="http-server")
        self._thread.start()

    def stop(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
