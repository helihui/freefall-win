@echo off
cd /d "%~dp0"
.venv\Scripts\python.exe -m pip show pyinstaller >nul 2>&1 || .venv\Scripts\python.exe -m pip install pyinstaller >nul
.venv\Scripts\pyinstaller.exe --noconfirm --clean --windowed --name Freefall ^
  --workpath build_tmp --distpath dist ^
  --collect-submodules freefall_win ^
  --collect-submodules comtypes --hidden-import win32cred --hidden-import win32com.client --hidden-import websockets ^
  --add-data "browser_extension;browser_extension" ^
  --exclude-module PySide6.QtWebEngineCore --exclude-module PySide6.QtWebEngineWidgets --exclude-module PySide6.QtPdf ^
  freefall_win\__main__.py
if exist build_tmp rmdir /s /q build_tmp
echo 输出：dist\Freefall\Freefall.exe
pause
