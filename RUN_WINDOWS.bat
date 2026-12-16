@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0"

if not exist ".venv\Scripts\freefall.exe" (
    echo Freefall is not set up yet. Running SETUP_WINDOWS.bat first ...
    call SETUP_WINDOWS.bat
    if errorlevel 1 exit /b 1
)

if not "%~1"=="" (
    ".venv\Scripts\freefall.exe" %*
    exit /b !errorlevel!
)

echo Freefall safe dry run on Windows.
echo This uses the built-in demo model. No API key is needed.
echo It plans on your real screen and clicks nothing.
echo Press Esc twice at any time to stop a live run.
echo.
".venv\Scripts\freefall.exe" run --dry-run --provider fake:demo --decider local --text hi
echo.
echo Dry run finished. For a real task with your own model key, examples:
echo   RUN_WINDOWS.bat doctor
echo   RUN_WINDOWS.bat run --dry-run --text "open the Downloads folder"
echo   RUN_WINDOWS.bat run --live --text "open the Downloads folder"
echo Set your key first, for example:  set GEMINI_API_KEY=your-key-here
pause
exit /b 0
