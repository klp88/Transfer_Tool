@echo off
setlocal EnableExtensions
cd /d "%~dp0"
chcp 65001 >nul

set "ROOT=%~dp0"
set "VENV=%ROOT%.venv"
set "PY=%VENV%\Scripts\python.exe"
set "PYW=%VENV%\Scripts\pythonw.exe"

if exist "%PY%" call :venvok
if defined VENV_OK goto deps
if exist "%VENV%" (
  echo 现有运行环境是在另一台电脑上生成的，正在重建...
  rmdir /s /q "%VENV%"
  if exist "%VENV%" goto venvstuck
)

echo 第一次启动，正在准备运行环境...
set "PYFILE=%TEMP%\lan-transfer-python.txt"
if exist "%PYFILE%" del /f /q "%PYFILE%"
powershell -NoProfile -ExecutionPolicy Bypass -File "%ROOT%ensure_python.ps1" -OutFile "%PYFILE%"
if not exist "%PYFILE%" goto nopython
set /p PYBOOT=<"%PYFILE%"
if not defined PYBOOT goto nopython
echo 使用 Python：%PYBOOT%
"%PYBOOT%" -m venv "%VENV%"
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
echo.
echo 没能准备好 Python，上面是具体原因。
echo 连上网络后重新双击启动即可再试。
echo 也可以自己安装 Python 3.9 或更高版本，并勾选 Add python.exe to PATH。
echo https://www.python.org/downloads/windows/
pause
exit /b 1

:venvfail
echo 创建运行环境失败。
pause
exit /b 1

:pipfail
echo 依赖安装失败。请看上面的具体原因。
echo 若是网络中断，连上后重新双击启动即可。
pause
exit /b 1

:venvstuck
echo 无法删除旧的运行环境。请关掉本程序，手动删除 .venv 文件夹后再双击启动。
pause
exit /b 1

:venvok
"%PY%" -c "import sys" >nul 2>&1
if errorlevel 1 exit /b 0
set "VENV_OK=1"
exit /b 0

:notk
echo 这个 Python 没有图形组件 tkinter。请重新安装官方 Python，并勾选 tcl/tk and IDLE。
pause
exit /b 1
