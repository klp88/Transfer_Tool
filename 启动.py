#!/usr/bin/env python3
"""Mac 上双击本文件启动。

系统会拦截未签名的「启动.command」，但双击 .py 会交给已安装的 Python 打开。
启动时会自动去掉文件夹上的隔离标记。
"""
from __future__ import annotations

import sys

from launch_setup import clear_mac_quarantine, reexec_app


def main() -> None:
    note = clear_mac_quarantine()
    if note:
        print(note, flush=True)
    reexec_app()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # noqa: BLE001
        print(f"启动失败：{exc}", flush=True)
        try:
            input("按回车关闭……")
        except EOFError:
            pass
        sys.exit(1)
