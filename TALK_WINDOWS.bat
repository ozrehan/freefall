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

if not defined GEMINI_API_KEY (
    echo No GEMINI_API_KEY found in .env or .env.example.
    echo Voice mode needs it. Add the key, then run this file again.
    pause
    exit /b 1
)

echo Freefall voice mode on Windows.
echo Speak your task after it starts listening. Example: open Chrome and search meaning of hi
echo This is LIVE. It will move your mouse and type. Esc twice stops everything.
echo Do not touch the mouse or keyboard while it works.
echo.
".venv\Scripts\freefall.exe" run --live --yes-live --no-confirm --voice --stt gemini:gemini-3.1-flash-lite --provider gemini:gemini-3.1-flash-lite --decider local
pause
exit /b 0
