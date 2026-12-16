@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0"
echo Freefall Windows setup
echo This creates a .venv folder and installs Freefall into it.
echo Nothing is installed system-wide and no admin rights are needed.
echo.

call :find_python
if errorlevel 1 goto :fail

if not exist ".venv\Scripts\python.exe" (
    echo Creating virtual environment in .venv ...
    "!PYEXE!" -m venv .venv
    if errorlevel 1 goto :fail
)

echo Upgrading pip inside .venv ...
".venv\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 goto :fail

echo Installing Freefall with voice support ...
".venv\Scripts\python.exe" -m pip install -e ".[voice]"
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
call :check_import win32api
if errorlevel 1 goto :fail

echo.
echo Running freefall doctor ...
".venv\Scripts\freefall.exe" doctor

echo.
echo Setup complete. Next double-click RUN_WINDOWS.bat for a safe dry run.
pause
exit /b 0

:find_python
set "PYEXE="
py -3.12 --version >nul 2>&1
if not errorlevel 1 set "PYEXE=py -3.12"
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
echo.
echo Setup failed. Read the error above, fix it, and run SETUP_WINDOWS.bat again.
pause
exit /b 1
