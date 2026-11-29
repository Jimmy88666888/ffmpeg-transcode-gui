@echo off
chcp 65001 >nul
cd /d "%~dp0"

set "PY="
where python >nul 2>&1 && set "PY=python"
if not defined PY (
    where py >nul 2>&1 && set "PY=py"
)
if not defined PY (
    echo [错误] 未找到 Python，请先安装 Python 3.8+ 并加入 PATH。
    pause
    exit /b 1
)
"%PY%" "ffmpeg_transcode_gui.py"
echo.
echo 退出码：%errorlevel%
echo 若上方有报错，请复制内容反馈。
pause
