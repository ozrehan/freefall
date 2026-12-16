@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0"

if not exist ".venv\Scripts\freefall.exe" (
    echo Freefall is not set up yet. Running SETUP_WINDOWS.bat first ...
    call SETUP_WINDOWS.bat
    if errorlevel 1 exit /b 1
)

rem Load keys from .env if present. Freefall itself does not read .env.
set "FF_ENVFILE="
if exist ".env" set "FF_ENVFILE=.env"
if not defined FF_ENVFILE if exist ".env.example" set "FF_ENVFILE=.env.example"
if defined FF_ENVFILE (
    for /f "usebackq tokens=1,* delims==" %%A in ("!FF_ENVFILE!") do (
        set "FF_LINE=%%A"
        if not "!FF_LINE!"=="" if not "!FF_LINE:~0,1!"=="#" set "%%A=%%B"
    )
)

if not "%~1"=="" (
    ".venv\Scripts\freefall.exe" %*
    exit /b !errorlevel!
)

if defined GEMINI_API_KEY goto :real_task
if defined OPENROUTER_API_KEY goto :real_task

echo Freefall safe dry run on Windows.
echo No API key found in .env, so this uses the built-in demo model.
echo It plans on your real screen and clicks nothing.
echo.
".venv\Scripts\freefall.exe" run --dry-run --provider fake:demo --decider local --text hi
echo.
echo To use your real key, put GEMINI_API_KEY=your-key in a .env file
echo in this folder, then double-click RUN_WINDOWS.bat again.
pause
exit /b 0

:real_task
echo Freefall on Windows. Your API key was loaded from .env.
echo First run is always a dry run. It plans and clicks nothing.
echo Press Esc twice at any time to stop a live run.
echo.
set "FF_TASK="
set /p "FF_TASK=Type your task and press Enter: "
if "!FF_TASK!"=="" (
    echo No task typed. Nothing run.
    pause
    exit /b 0
)
if defined GEMINI_API_KEY (
    set "FF_PROVIDER=gemini:gemini-3.1-flash-lite"
) else (
    set "FF_PROVIDER=openrouter:openrouter/free"
)
echo.
echo Dry run with !FF_PROVIDER! ...
".venv\Scripts\freefall.exe" run --dry-run --provider !FF_PROVIDER! --decider local --text "!FF_TASK!"
echo.
set "FF_GO="
set /p "FF_GO=Type L and press Enter to run it LIVE, anything else to stop: "
if /i not "!FF_GO!"=="L" (
    echo Stopped. Nothing was clicked.
    pause
    exit /b 0
)
echo.
echo LIVE run. Esc twice stops everything.
".venv\Scripts\freefall.exe" run --live --yes-live --no-confirm --provider !FF_PROVIDER! --decider local --text "!FF_TASK!"
pause
exit /b 0
