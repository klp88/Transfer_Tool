"""局域网数据互传工具 —— tkinter 桌面客户端。

启动后通过 mDNS(Bonjour) 和 UDP 广播自动发现局域网内的其他设备，
并实时显示在线设备列表；选中设备即可向其发送文件或
文本或整个文件夹。文件分块并行传输，界面显示进度和速度；中断后再次发送
同一文件或文件夹会从断点继续。也支持手动输入 IP:端口 添加设备。收到的文件
保存在 received/
目录，收到的文本会弹窗提示并复制到剪贴板。
"""
from __future__ import annotations

import ipaddress
import os
import queue
import socket
import threading
import time
import uuid
import webbrowser
from datetime import datetime
from pathlib import Path

import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from config import RECEIVED_DIR
from discovery import free_port, local_ip
from launch_setup import clear_mac_quarantine
from server import Receiver
from transfer import Sender, list_folder_files


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.node_id = uuid.uuid4().hex
        self.name = socket.gethostname() or "我的设备"
        self.sender = Sender()
        self.receiver = Receiver(self.node_id, self.name)
        self.port = free_port()
        self.manual_peers: dict[str, dict] = {}  # id -> peer
        self.ui_queue: queue.Queue = queue.Queue()

        root.title("局域网数据互传工具")
        root.geometry("900x560")
        root.minsize(760, 460)
        self._sending = False
        self._speed_t0: float | None = None
        self._recv_batch: list[tuple[str, dict]] = []
        self._recv_after_id: str | None = None
        self._recv_showing = False

        self._build_ui()

        # 启动后台服务与设备发现
        self._log(f"本机：{self.name}  ({local_ip()}:{self.port})")
        mac_note = clear_mac_quarantine()
        if mac_note:
            self._log(mac_note)
        self.receiver.start(self.port)
        self.discovery = self._make_discovery()
        self._log("正在发现局域网设备……")

        # 接收提示和发送结果可能打开模态窗口，设备列表使用独立的定时器。
        self.root.after(500, self._poll_peers)
        self.root.after(500, self._tick)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    def _make_discovery(self):
        """启用 mDNS 和 UDP 广播，mDNS 启动失败时仅用 UDP 广播。"""
        try:
            from mdns import MdnsDiscovery

            d = MdnsDiscovery(self.node_id, self.name, self.port)
            d.start()
            self._log("设备发现方式：mDNS(Bonjour) 和 UDP 广播")
            return d
        except Exception as e:  # noqa: BLE001  # 含 ImportError 与启动失败
            from discovery import Discovery

            d = Discovery(self.node_id, self.name, self.port)
            d.start()
            self._log(f"mDNS 不可用（{e}），回退到 UDP 广播发现")
            return d

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        pad = {"padx": 8, "pady": 4}

        header = ttk.Label(
            self.root,
            text=f"{self.name}   ·   {local_ip()}:{self.port}",
            font=("Microsoft YaHei UI", 12, "bold"),
        )
        header.pack(fill="x", **pad)

        # 设备列表
        list_frame = ttk.LabelFrame(self.root, text="在线设备")
        list_frame.pack(fill="both", expand=True, **pad)

        cols = ("name", "ip", "port", "seen")
        self.tree = ttk.Treeview(list_frame, columns=cols, show="headings", selectmode="browse")
        self.tree.heading("name", text="设备名称")
        self.tree.heading("ip", text="IP 地址")
        self.tree.heading("port", text="端口")
        self.tree.heading("seen", text="最后在线")
        self.tree.column("name", width=240, anchor="w")
        self.tree.column("ip", width=160, anchor="w")
        self.tree.column("port", width=70, anchor="center")
        self.tree.column("seen", width=130, anchor="center")
        vsb = ttk.Scrollbar(list_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")
        self.tree.bind("<Double-1>", lambda e: self._on_send_files())

        # 按钮区
        btn = ttk.Frame(self.root)
        btn.pack(fill="x", **pad)
        row1 = ttk.Frame(btn)
        row1.pack(fill="x")
        row2 = ttk.Frame(btn)
        row2.pack(fill="x", pady=(4, 0))
        ttk.Button(row1, text="发送文件", command=self._on_send_files).pack(side="left", padx=4)
        ttk.Button(row1, text="发送文件夹", command=self._on_send_folder).pack(side="left", padx=4)
        ttk.Button(row1, text="发送文本", command=self._on_send_text).pack(side="left", padx=4)
        ttk.Button(row1, text="打开接收目录", command=self._on_open_received).pack(side="left", padx=4)
        ttk.Button(row2, text="手动添加", command=self._on_add_manual).pack(side="left", padx=4)
        ttk.Button(row2, text="删除选中", command=self._on_remove_selected).pack(side="left", padx=4)
        ttk.Button(row2, text="刷新", command=self._refresh_peers).pack(side="left", padx=4)
        ttk.Button(row2, text="重命名本机", command=self._on_rename).pack(side="left", padx=4)

        # 进度
        self.progress_label = ttk.Label(self.root, text="")
        self.progress_label.pack(fill="x", **pad)
        self.progress = ttk.Progressbar(self.root, mode="determinate", maximum=100)
        self.progress.pack(fill="x", padx=8, pady=(0, 4))

        # 日志
        log_frame = ttk.LabelFrame(self.root, text="日志")
        log_frame.pack(fill="both", expand=False, **pad)
        self.log_text = tk.Text(log_frame, height=8, wrap="word", state="disabled")
        log_sb = ttk.Scrollbar(log_frame, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=log_sb.set)
        self.log_text.pack(side="left", fill="both", expand=True, padx=4, pady=4)
        log_sb.pack(side="right", fill="y")

    # ------------------------------------------------------------------ 日志
    def _log(self, msg: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        self.log_text.configure(state="normal")
        self.log_text.insert("end", f"[{ts}] {msg}\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    # ------------------------------------------------------------------ 主循环
    def _poll_peers(self) -> None:
        try:
            self._refresh_peers()
        finally:
            self.root.after(1000, self._poll_peers)

    def _tick(self) -> None:
        self._drain_receiver()
        self._drain_ui_queue()
        self.root.after(1000, self._tick)

    def _all_peers(self) -> list[dict]:
        """合并自动发现与手动添加的设备，按 (ip, port) 去重，发现结果优先。"""
        by_addr: dict[tuple, dict] = {}
        for p in self.discovery.online_peers():
            by_addr[(p["ip"], p["port"])] = p
        for p in self.manual_peers.values():
            by_addr.setdefault((p["ip"], p["port"]), p)
        return list(by_addr.values())

    def _refresh_peers(self) -> None:
        selected = self._selected_id()
        current_ids = set(self.tree.get_children())
        peers = self._all_peers()

        wanted_ids = set()
        for p in peers:
            wanted_ids.add(p["id"])
            if p.get("manual"):
                seen = "手动"
            else:
                seen = datetime.fromtimestamp(p["last_seen"]).strftime("%H:%M:%S")
            values = (p["name"], p["ip"], str(p["port"]), seen)
            if p["id"] in current_ids:
                self.tree.item(p["id"], values=values)
            else:
                self.tree.insert("", "end", iid=p["id"], values=values)

        for pid in current_ids - wanted_ids:
            self.tree.delete(pid)

        if selected and selected in wanted_ids:
            self.tree.selection_set(selected)

    def _drain_receiver(self) -> None:
        incoming = False
        for ev in self.receiver.pop_events():
            if ev["type"] == "text":
                self._on_received_text(ev)
            elif ev["type"] == "files":
                for item in ev["files"]:
                    self._recv_batch.append((ev["from"], item))
                incoming = True
        # 同一批文件由接收端合成一条提示。这里再等一下，把紧挨着的几条收成一次。
        if incoming and not self._recv_showing:
            if self._recv_after_id is not None:
                self.root.after_cancel(self._recv_after_id)
            self._recv_after_id = self.root.after(400, self._flush_received_files)

    def _drain_ui_queue(self) -> None:
        try:
            while True:
                item = self.ui_queue.get_nowait()
                kind = item[0]
                if kind == "log":
                    self._log(item[1])
                elif kind == "notice":
                    self._sending = False
                    messagebox.showinfo("提示", item[1])
                elif kind == "error":
                    messagebox.showerror("发送失败", item[1])
                elif kind == "file-error":
                    self._sending = False
                    messagebox.showerror("发送失败", item[1])
                    self._reset_progress()
                elif kind == "done":
                    self._log(item[1])
                elif kind == "file-done":
                    self._sending = False
                    self._log(item[1])
                    self._reset_progress()
                elif kind == "progress":
                    _, done, total, name, fresh = item
                    pct = min(100.0, done * 100 / total) if total > 0 else 0.0
                    if self._speed_t0 is None:
                        self._speed_t0 = time.monotonic()
                    elapsed = time.monotonic() - self._speed_t0
                    extra = ""
                    if elapsed >= 0.4 and fresh > 0:
                        extra += "  ·  " + _fmt_rate(fresh / elapsed)
                    if done > fresh:
                        extra += "  ·  续传"
                    self.progress.configure(value=pct)
                    self.progress_label.configure(
                        text=f"正在发送 {name}：{pct:.0f}%（{_fmt_size(done)} / {_fmt_size(total)}）{extra}"
                    )
        except queue.Empty:
            pass

    def _reset_progress(self) -> None:
        self._speed_t0 = None
        self.progress.configure(value=0)
        self.progress_label.configure(text="")

    # ------------------------------------------------------------------ 选择与操作
    def _selected_id(self) -> str | None:
        sel = self.tree.selection()
        return sel[0] if sel else None

    def _selected_peer(self) -> dict | None:
        pid = self._selected_id()
        if not pid:
            messagebox.showinfo("提示", "请先在列表中选择一个在线设备。")
            return None
        for p in self._all_peers():
            if p["id"] == pid:
                return p
        messagebox.showinfo("提示", "该设备已离线，请重新选择。")
        return None

    def _on_send_files(self) -> None:
        if self._sending:
            messagebox.showinfo("提示", "正在发送，请等这一次完成。")
            return
        peer = self._selected_peer()
        if not peer:
            return
        paths = filedialog.askopenfilenames(title="选择要发送的文件")
        if not paths:
            return
        self._sending = True
        self._speed_t0 = None
        self._log(f"正在向 {peer['name']} 发送 {len(paths)} 个文件……")
        threading.Thread(
            target=self._send_files_worker,
            args=(peer, list(paths), None, None),
            daemon=True,
        ).start()

    def _on_send_folder(self) -> None:
        if self._sending:
            messagebox.showinfo("提示", "正在发送，请等这一次完成。")
            return
        peer = self._selected_peer()
        if not peer:
            return
        folder = filedialog.askdirectory(title="选择要发送的文件夹")
        if not folder:
            return
        self._sending = True
        self._speed_t0 = None
        self._log(f"正在读取文件夹 {Path(folder).name}……")
        threading.Thread(
            target=self._send_folder_worker,
            args=(peer, folder),
            daemon=True,
        ).start()

    def _send_folder_worker(self, peer: dict, folder: str) -> None:
        try:
            items, skipped = list_folder_files(folder)
        except OSError as e:
            self.ui_queue.put(("notice", f"无法读取这个文件夹：{e}"))
            return
        if not items:
            self.ui_queue.put(("notice", "这个文件夹里没有可发送的文件。"))
            return
        if skipped:
            self.ui_queue.put(("log", f"已跳过 {len(skipped)} 个无法读取的项目。"))
        paths = [path for path, _ in items]
        names = [name for _, name in items]
        total = sum(os.path.getsize(path) for path in paths)
        folder_name = Path(folder).name
        self.ui_queue.put((
            "log",
            f"正在向 {peer['name']} 发送文件夹 {folder_name}（{len(paths)} 个文件，{_fmt_size(total)}）……",
        ))
        self._send_files_worker(peer, paths, names, folder_name)

    def _on_send_text(self) -> None:
        peer = self._selected_peer()
        if not peer:
            return
        TextDialog(self.root, peer["name"], on_send=lambda text: self._send_text_async(peer, text))

    def _send_text_async(self, peer: dict, text: str) -> None:
        threading.Thread(target=self._send_text_worker, args=(peer, text), daemon=True).start()

    def _on_add_manual(self) -> None:
        ManualPeerDialog(self.root, on_add=self._add_manual_peer)

    def _add_manual_peer(self, ip: str, port: int, name: str) -> None:
        pid = f"manual-{ip}:{port}"
        self.manual_peers[pid] = {
            "id": pid,
            "name": name,
            "ip": ip,
            "port": port,
            "manual": True,
        }
        self._log(f"已手动添加设备：{name} ({ip}:{port})")
        self._refresh_peers()

    def _on_remove_selected(self) -> None:
        pid = self._selected_id()
        if not pid:
            messagebox.showinfo("提示", "请先选择要删除的设备。")
            return
        if pid in self.manual_peers:
            del self.manual_peers[pid]
            self._log("已删除手动添加的设备。")
            self._refresh_peers()
        else:
            messagebox.showinfo("提示", "只能删除手动添加的设备；自动发现的设备离线后会自动消失。")

    def _on_rename(self) -> None:
        new = simpledialog.askstring("重命名本机", "设备名称：", initialvalue=self.name)
        if new and new.strip():
            self.name = new.strip()
            if hasattr(self.discovery, "rename"):
                self.discovery.rename(self.name)
            else:
                self.discovery.name = self.name
            self.receiver.name = self.name
            self._log(f"本机已重命名为：{self.name}")

    def _on_open_received(self) -> None:
        d = Path(RECEIVED_DIR).resolve()
        d.mkdir(exist_ok=True)
        webbrowser.open(d.as_uri())

    # ------------------------------------------------------------------ 后台发送
    def _send_files_worker(
        self,
        peer: dict,
        paths: list[str],
        rel_names: list[str] | None = None,
        folder_name: str | None = None,
    ) -> None:
        def cb(done, total, name, fresh):
            self.ui_queue.put(("progress", done, total, name, fresh))

        started = time.perf_counter()
        try:
            res = self.sender.send_files(
                peer,
                paths,
                self.name,
                progress_cb=cb,
                log_cb=lambda msg: self.ui_queue.put(("log", msg)),
                rel_names=rel_names,
            )
            saved = res.get("saved", [])
            fresh = res.get("fresh") or 0
            elapsed = time.perf_counter() - started
            if folder_name:
                msg = f"已向 {peer['name']} 发送文件夹 {folder_name}（{len(saved)} 个文件）"
            else:
                msg = f"已向 {peer['name']} 发送 {len(saved)} 个文件"
            if fresh > 0 and elapsed > 0:
                msg += f"，平均 {_fmt_rate(fresh / elapsed)}。"
            else:
                msg += "。"
            self.ui_queue.put(("file-done", msg))
        except Exception as e:  # noqa: BLE001
            again = "再次发送同一文件夹会从上次完成的位置继续。" if folder_name else "再次发送同一文件会从上次完成的位置继续。"
            self.ui_queue.put((
                "file-error",
                f"向 {peer['name']} 发送失败：{e}\n\n{again}",
            ))

    def _send_text_worker(self, peer: dict, text: str) -> None:
        try:
            self.sender.send_text(peer, text, self.name)
            self.ui_queue.put(("done", f"已向 {peer['name']} 发送文本。"))
        except Exception as e:  # noqa: BLE001
            self.ui_queue.put(("error", f"向 {peer['name']} 发送文本失败：{e}"))

    # ------------------------------------------------------------------ 接收回调
    def _on_received_text(self, ev: dict) -> None:
        self._log(f"收到来自 {ev['from']} 的文本（{len(ev['text'])} 字符）。")
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(ev["text"])
            tip = "（已复制到剪贴板）"
        except tk.TclError:
            tip = "（复制剪贴板失败）"
        messagebox.showinfo("收到文本", f"来自 {ev['from']}：\n\n{ev['text'][:2000]}\n\n{tip}")

    def _flush_received_files(self) -> None:
        if self._recv_showing:
            return
        self._recv_after_id = None
        batch = self._recv_batch
        self._recv_batch = []
        if not batch:
            return
        groups: dict[str, list[dict]] = {}
        order: list[str] = []
        for frm, item in batch:
            if frm not in groups:
                order.append(frm)
                groups[frm] = []
            groups[frm].append(item)
        self._recv_showing = True
        try:
            for frm in order:
                self._show_received_files(frm, groups[frm])
        finally:
            self._recv_showing = False
            if self._recv_batch and self._recv_after_id is None:
                self._recv_after_id = self.root.after(400, self._flush_received_files)

    def _show_received_files(self, frm: str, files: list[dict]) -> None:
        single = len(files) == 1 and "/" not in files[0]["name"] and "\\" not in files[0]["name"]
        if single:
            item = files[0]
            text = f"{item['name']} ({item['size']} 字节)"
            self._log(f"收到来自 {frm} 的文件：{text}")
            messagebox.showinfo("收到文件", f"来自 {frm}，已保存到 received/ 目录：\n\n{text}")
            return
        folder = _common_parent([f["name"] for f in files])
        if folder:
            summary = f"收到来自 {frm} 的文件夹 {folder}（{len(files)} 个文件），已保存到 received/。"
        else:
            summary = f"收到来自 {frm} 的 {len(files)} 个文件，已保存到 received/。"
        self._log(summary)
        preview = "\n".join(f["name"] for f in files[:8])
        if len(files) > 8:
            preview += f"\n……另有 {len(files) - 8} 个文件"
        messagebox.showinfo("收到文件", f"{summary}\n\n{preview}")

    # ------------------------------------------------------------------ 退出
    def _on_close(self) -> None:
        try:
            if self._recv_after_id is not None:
                self.root.after_cancel(self._recv_after_id)
            self.discovery.stop()
            self.receiver.stop()
        finally:
            self.root.destroy()


class ManualPeerDialog:
    """手动输入 IP / 端口 / 名称来添加设备。"""

    def __init__(self, parent: tk.Tk, on_add):
        win = tk.Toplevel(parent)
        win.title("手动添加设备")
        win.transient(parent)
        win.grab_set()

        frm = ttk.Frame(win, padding=12)
        frm.pack(fill="both", expand=True)

        ttk.Label(frm, text="IP 地址：").grid(row=0, column=0, sticky="e", pady=4)
        ip_var = tk.StringVar()
        ttk.Entry(frm, textvariable=ip_var, width=22).grid(row=0, column=1, pady=4)

        ttk.Label(frm, text="端口：").grid(row=1, column=0, sticky="e", pady=4)
        port_var = tk.StringVar(value="8000")
        ttk.Entry(frm, textvariable=port_var, width=22).grid(row=1, column=1, pady=4)

        ttk.Label(frm, text="名称（可选）：").grid(row=2, column=0, sticky="e", pady=4)
        name_var = tk.StringVar()
        ttk.Entry(frm, textvariable=name_var, width=22).grid(row=2, column=1, pady=4)

        def confirm():
            ip = ip_var.get().strip()
            port_s = port_var.get().strip()
            name = name_var.get().strip() or ip
            try:
                a = ipaddress.ip_address(ip)
                if a.version != 4:
                    raise ValueError
                port = int(port_s)
                if not (1 <= port <= 65535):
                    raise ValueError
            except ValueError:
                messagebox.showerror("输入有误", "请输入合法的 IPv4 地址和 1–65535 之间的端口。")
                return
            win.destroy()
            on_add(ip, port, name)

        btns = ttk.Frame(frm)
        btns.grid(row=3, column=0, columnspan=2, pady=(12, 0))
        ttk.Button(btns, text="添加", command=confirm).pack(side="right", padx=4)
        ttk.Button(btns, text="取消", command=win.destroy).pack(side="right", padx=4)
        ip_var.focus_set()


class TextDialog:
    """发送文本的弹出窗口。"""

    def __init__(self, parent: tk.Tk, peer_name: str, on_send):
        win = tk.Toplevel(parent)
        win.title(f"发送文本给 {peer_name}")
        win.geometry("460x300")
        win.minsize(360, 220)
        win.transient(parent)
        win.grab_set()

        # 按钮先贴在底部，再让文本框占满剩余空间。顺序反了的话按钮会被挤出窗口。
        btns = ttk.Frame(win)
        btns.pack(side="bottom", fill="x", padx=8, pady=8)

        ttk.Label(win, text="要发送的内容：").pack(anchor="w", padx=8, pady=(8, 0))
        text = tk.Text(win, wrap="word", undo=True)
        text.pack(fill="both", expand=True, padx=8, pady=4)

        def do_send(_event=None):
            content = text.get("1.0", "end-1c").strip()
            if not content:
                messagebox.showinfo("提示", "内容为空。", parent=win)
                return "break"
            win.destroy()
            on_send(content)
            return "break"

        ttk.Label(btns, text="Ctrl+Enter 发送").pack(side="left")
        send_btn = ttk.Button(btns, text="发送", command=do_send)
        send_btn.pack(side="right", padx=4)
        ttk.Button(btns, text="取消", command=win.destroy).pack(side="right", padx=4)
        text.bind("<Control-Return>", do_send)
        text.focus_set()
        win.bind("<Escape>", lambda _e: win.destroy())


def _common_parent(names: list[str]) -> str | None:
    """多个相对路径共同的上级目录。散文件返回空。"""
    split = [name.replace("\\", "/").split("/")[:-1] for name in names]
    if not split or any(not parts for parts in split):
        return None
    prefix = split[0]
    for parts in split[1:]:
        length = 0
        while length < len(prefix) and length < len(parts) and prefix[length] == parts[length]:
            length += 1
        prefix = prefix[:length]
        if not prefix:
            return None
    return "/".join(prefix)


def _fmt_size(n: float) -> str:
    value = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            if unit == "B":
                return f"{int(value)} B"
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"


def _fmt_rate(bps: float) -> str:
    return _fmt_size(bps) + "/s"


def main() -> None:
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
