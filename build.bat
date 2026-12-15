@echo off
cd /d "%~dp0"
.venv\Scripts\python.exe -m pip install pyinstaller >nul
.venv\Scripts\pyinstaller.exe --noconfirm --windowed --name Freefall ^
  --collect-submodules comtypes --hidden-import win32cred --hidden-import win32com.client ^
  --exclude-module PySide6.QtWebEngineCore --exclude-module PySide6.QtWebEngineWidgets --exclude-module PySide6.QtPdf ^
  freefall_win\__main__.py
echo 输出：dist\Freefall\Freefall.exe
pause
