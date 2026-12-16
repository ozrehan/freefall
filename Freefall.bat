@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0"

if not exist ".venv\Scripts\pythonw.exe" (
    echo Freefall is not set up yet. Running SETUP_WINDOWS.bat first ...
    call SETUP_WINDOWS.bat
    if errorlevel 1 exit /b 1
)

set "PYTHONPATH=%~dp0src;%~dp0windows-app"
start "" ".venv\Scripts\pythonw.exe" -m freefall_win.app
exit /b 0
