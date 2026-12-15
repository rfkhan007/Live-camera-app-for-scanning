@echo off
REM Builds "SDCO Camera Link.exe" (Windows). Needs Python 3.10+ from python.org
REM (tick "Add python.exe to PATH" during install). Double-click this file.
cd /d "%~dp0"
echo Installing build tools...
python -m pip install --upgrade pip
python -m pip install -r requirements.txt pyinstaller
if errorlevel 1 goto fail

echo Building executable...
python -m PyInstaller --noconfirm --clean --onefile --windowed ^
  --name "SDCO Camera Link" ^
  --icon app.ico --add-data "app.ico;." ^
  --collect-all customtkinter ^
  --hidden-import scanner ^
  camera_link_desktop.py
if errorlevel 1 goto fail

echo.
echo Done! Your app is in the "dist" folder: dist\SDCO Camera Link.exe
explorer dist
pause
exit /b 0

:fail
echo.
echo Build failed - see the messages above.
pause
exit /b 1
