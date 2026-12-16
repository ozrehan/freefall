@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0"
echo Freefall for Windows setup
echo This creates a .venv folder and installs Freefall into it.
echo Nothing is installed system-wide and no admin rights are needed.
echo.

rem Single-instance lock: a second setup window must not corrupt the first.
mkdir ".setup-lock" 2>nul
if errorlevel 1 (
    echo Setup is already running in another window.
    echo Wait for it to finish, then run this file again only if it failed.
    pause
    exit /b 1
)

call :find_python
if errorlevel 1 goto :fail

if not exist ".venv\Scripts\python.exe" (
    echo Creating virtual environment in .venv ...
    !PYEXE! -m venv .venv
    if errorlevel 1 goto :fail
)

echo Installing the Freefall brain with voice support ...
".venv\Scripts\python.exe" -m pip install -e ".[voice]"
if errorlevel 1 goto :fail

echo Installing the Windows app shell ...
".venv\Scripts\python.exe" -m pip install "PySide6-Essentials>=6.7" numpy
if errorlevel 1 goto :fail

echo.
echo Checking each package import separately ...
call :check_import freefall
if errorlevel 1 goto :fail
call :check_import mss
if errorlevel 1 goto :fail
call :check_import PIL
if errorlevel 1 goto :fail
call :check_import httpx
if errorlevel 1 goto :fail
call :check_import websockets
if errorlevel 1 goto :fail
call :check_import sounddevice
if errorlevel 1 goto :fail
call :check_import numpy
if errorlevel 1 goto :fail
call :check_import win32api
if errorlevel 1 goto :fail
call :check_import PySide6.QtWidgets
if errorlevel 1 goto :fail

echo.
echo Running freefall doctor ...
".venv\Scripts\freefall.exe" doctor

echo.
echo Creating desktop shortcut ...
powershell -NoProfile -Command "$s=(New-Object -ComObject WScript.Shell).CreateShortcut([Environment]::GetFolderPath('Desktop')+'\Freefall.lnk'); $s.TargetPath='%~dp0Freefall.bat'; $s.WorkingDirectory='%~dp0'; $s.Save()" 2>nul
if errorlevel 1 echo Shortcut creation skipped. You can still double-click Freefall.bat here.

rmdir ".setup-lock" 2>nul
echo.
echo Setup complete. Double-click Freefall.bat or the Freefall desktop shortcut.
echo First launch asks for your model and API key, then hold Ctrl+Space and talk.
pause
exit /b 0

:find_python
set "PYEXE="
py -3.12 --version >nul 2>&1
if not errorlevel 1 set "PYEXE=py -3.12"
if defined PYEXE exit /b 0
py -3.13 --version >nul 2>&1
if not errorlevel 1 set "PYEXE=py -3.13"
if defined PYEXE exit /b 0
py -3.11 --version >nul 2>&1
if not errorlevel 1 set "PYEXE=py -3.11"
if defined PYEXE exit /b 0
py -3 --version >nul 2>&1
if not errorlevel 1 set "PYEXE=py -3"
if defined PYEXE exit /b 0
python --version >nul 2>&1
if not errorlevel 1 set "PYEXE=python"
if defined PYEXE exit /b 0
echo ERROR: Python 3.11 or newer was not found.
echo Install Python from python.org and tick Add python.exe to PATH, then run this file again.
exit /b 1

:check_import
".venv\Scripts\python.exe" -c "import %~1; print('  ok: %~1')"
if errorlevel 1 (
    echo ERROR: import %~1 failed. The real error is printed above.
    exit /b 1
)
exit /b 0

:fail
rmdir ".setup-lock" 2>nul
echo.
echo Setup failed. Read the error above, fix it, and run SETUP_WINDOWS.bat again.
echo If a .venv folder was left half-installed, delete it and run setup once.
pause
exit /b 1
