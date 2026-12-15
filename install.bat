@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  echo 正在创建虚拟环境...
  python -m venv .venv || (echo 需要 Python 3.11+，请先安装 https://www.python.org & pause & exit /b 1)
)
.venv\Scripts\python.exe -m pip install -U pip >nul
.venv\Scripts\python.exe -m pip install -r requirements.txt || (pause & exit /b 1)
echo.
echo 安装完成。双击 Freefall.bat 启动；可选离线语音识别：.venv\Scripts\pip install faster-whisper
pause
