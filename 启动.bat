@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

set "LAUNCH="
where pythonw >nul 2>&1 && set "LAUNCH=pythonw"
if not defined LAUNCH (
    where pyw >nul 2>&1 && set "LAUNCH=pyw"
)
if not defined LAUNCH (
    where py >nul 2>&1 && set "LAUNCH=py -w"
)
if not defined LAUNCH (
    echo [错误] 未找到 Python，请先安装 Python 3.8+ 并加入 PATH。
    echo 下载地址： https://www.python.org/downloads/windows/
    pause
    exit /b 1
)
start "" %LAUNCH% "ffmpeg_transcode_gui.py"
endlocal
