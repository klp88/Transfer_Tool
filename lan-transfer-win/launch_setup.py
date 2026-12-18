"""准备运行环境，并在 Mac 上解除系统对这个文件夹的双击拦截。"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VENV = ROOT / ".venv"
REQUIREMENTS = ROOT / "requirements.txt"
_LAUNCHERS = ("启动.py", "启动.command")


def _venv_python() -> Path:
    if sys.platform == "win32":
        return VENV / "Scripts" / "python.exe"
    return VENV / "bin" / "python"


def _has_quarantine(path: Path) -> bool:
    result = subprocess.run(
        ["xattr", "-p", "com.apple.quarantine", str(path)],
        capture_output=True,
    )
    return result.returncode == 0


def clear_mac_quarantine() -> str | None:
    """去掉隔离标记，让以后可以直接双击启动。没有标记时什么也不做。"""
    if sys.platform != "darwin":
        return None
    had = _has_quarantine(ROOT)
    for child in ROOT.iterdir():
        if child.name == ".venv":
            continue
        if _has_quarantine(child):
            had = True
        if child.is_dir():
            subprocess.run(["xattr", "-dr", "com.apple.quarantine", str(child)], check=False)
        else:
            subprocess.run(["xattr", "-d", "com.apple.quarantine", str(child)], check=False)
    subprocess.run(["xattr", "-d", "com.apple.quarantine", str(ROOT)], check=False)
    for name in _LAUNCHERS:
        path = ROOT / name
        if path.is_file():
            path.chmod(path.stat().st_mode | 0o755)
    if not had:
        return None
    return "已解除 macOS 对这个文件夹的拦截。之后直接双击「启动.py」即可。"


def _base_python() -> str:
    if sys.version_info < (3, 9):
        raise RuntimeError("需要 Python 3.9 或更高版本。")
    try:
        subprocess.run([sys.executable, "-c", "import tkinter"], check=True, capture_output=True)
    except (subprocess.CalledProcessError, OSError) as exc:
        raise RuntimeError(
            "当前 Python 没有图形界面组件 tkinter。Mac 上可执行：brew install python-tk"
        ) from exc
    return sys.executable


def _venv_runs(py: Path) -> bool:
    """拷来的 .venv 会写死原来那台电脑的 Python 路径，文件在但实际跑不起来。"""
    if not py.is_file():
        return False
    try:
        result = subprocess.run([str(py), "-c", "import sys"], capture_output=True)
    except OSError:
        return False
    return result.returncode == 0


def ensure_venv_python() -> Path:
    """返回装好依赖的解释器。换了电脑或操作系统的旧 .venv 会删掉重建。"""
    py = _venv_python()
    if VENV.exists() and not _venv_runs(py):
        print("现有运行环境是在另一台电脑上生成的，正在重建……", flush=True)
        shutil.rmtree(VENV)
    if not py.is_file():
        print("第一次启动，正在准备运行环境……", flush=True)
        subprocess.run([_base_python(), "-m", "venv", str(VENV)], check=True)
    check = [str(py), "-c", "import fastapi,uvicorn,requests,psutil,tkinter"]
    if subprocess.run(check, capture_output=True).returncode != 0:
        print("正在安装依赖，请稍候……", flush=True)
        subprocess.run([str(py), "-m", "pip", "install", "-r", str(REQUIREMENTS)], check=True)
    return py


def reexec_app() -> None:
    """用准备好的解释器启动主程序，并替换当前进程。"""
    os.chdir(ROOT)
    py = ensure_venv_python()
    app = str(ROOT / "app.py")
    os.execv(str(py), [str(py), app])
