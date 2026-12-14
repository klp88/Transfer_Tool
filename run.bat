@echo off
setlocal EnableExtensions
cd /d "%~dp0"
chcp 65001 >nul

set "ROOT=%~dp0"
set "VENV=%ROOT%.venv"
set "PY=%VENV%\Scripts\python.exe"
set "PYW=%VENV%\Scripts\pythonw.exe"

if exist "%PY%" goto deps
if exist "%VENV%" (
  echo 发现不适用本系统的运行环境，正在重建...
  rmdir /s /q "%VENV%"
)

echo 第一次启动，正在准备运行环境...
set "BOOT="
where py >nul 2>&1 && set "BOOT=py"
if not defined BOOT where python >nul 2>&1 && set "BOOT=python"
if not defined BOOT goto nopython

if /I "%BOOT%"=="py" (
  py -3 -c "import sys; raise SystemExit(0 if sys.version_info>=(3,9) else 1)"
) else (
  python -c "import sys; raise SystemExit(0 if sys.version_info>=(3,9) else 1)"
)
if errorlevel 1 goto oldpython

if /I "%BOOT%"=="py" (
  py -3 -m venv "%VENV%"
) else (
  python -m venv "%VENV%"
)
if errorlevel 1 goto venvfail

:deps
"%PY%" -c "import fastapi,uvicorn,requests,psutil,tkinter" >nul 2>&1
if errorlevel 1 (
  echo 正在安装依赖，请稍候...
  "%PY%" -m pip install -r "%ROOT%requirements.txt"
  if errorlevel 1 goto pipfail
)
"%PY%" -c "import tkinter" >nul 2>&1
if errorlevel 1 goto notk

if exist "%PYW%" (
  start "" /D "%ROOT%" "%PYW%" "%ROOT%app.py"
) else (
  start "" /D "%ROOT%" "%PY%" "%ROOT%app.py"
)
exit /b 0

:nopython
echo 未找到 Python。请安装 Python 3.9 或更高版本，并勾选 Add python.exe to PATH。
echo https://www.python.org/downloads/windows/
pause
exit /b 1

:oldpython
echo 需要 Python 3.9 或更高版本。
pause
exit /b 1

:venvfail
echo 创建运行环境失败。
pause
exit /b 1

:pipfail
echo 依赖安装失败。请检查网络后重新双击启动。
pause
exit /b 1

:notk
echo 这个 Python 没有图形组件 tkinter。请重新安装官方 Python，并勾选 tcl/tk and IDLE。
pause
exit /b 1
