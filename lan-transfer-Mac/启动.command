#!/bin/bash
# 若双击被系统拦截，请改双击「启动.py」。本文件留给终端里执行。
cd "$(dirname "$0")" || exit 1
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
exec python3 "启动.py"
