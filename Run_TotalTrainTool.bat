@echo off
setlocal
title TotalTrainTool - Passive DCC Monitor

REM Switch to the directory where this .bat file is located
cd /d "%~dp0"

echo ============================================================
echo   TotalTrainTool 3.x - Passive DCC Monitor and Diagnostics
echo ============================================================
echo.

REM Locate a real Python 3 executable (bypassing the Microsoft Store stub)
set "PYTHON_EXE="

REM 1. Try the official Python Launcher for Windows
for /f "delims=" %%I in ('py -3 -c "import sys; print(sys.executable)" 2^>nul') do (
    if exist "%%I" set "PYTHON_EXE=%%I"
)

REM 2. Try python on PATH (verifying it actually executes)
if not defined PYTHON_EXE (
    for /f "delims=" %%I in ('python -c "import sys; print(sys.executable)" 2^>nul') do (
        if exist "%%I" set "PYTHON_EXE=%%I"
    )
)

REM 3. Scan common Windows Python installation directories
if not defined PYTHON_EXE (
    for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python3*" "%ProgramFiles%\Python3*" "C:\Python3*") do (
        if exist "%%D\python.exe" set "PYTHON_EXE=%%D\python.exe"
    )
)

REM 4. Check common Miniconda / Anaconda locations
if not defined PYTHON_EXE (
    for %%P in ("%USERPROFILE%\miniconda3\python.exe" "%USERPROFILE%\anaconda3\python.exe" "%LOCALAPPDATA%\miniconda3\python.exe" "%LOCALAPPDATA%\anaconda3\python.exe") do (
        if exist %%P set "PYTHON_EXE=%%~P"
    )
)

if not defined PYTHON_EXE goto :no_python

echo Using Python: %PYTHON_EXE%
echo.

REM Use existing local .venv if present; otherwise store venv in %LOCALAPPDATA%
REM so Google Drive does not have to sync thousands of virtual environment files.
if exist ".venv\Scripts\python.exe" (
    set "VENV_DIR=.venv"
) else (
    set "VENV_DIR=%LOCALAPPDATA%\TotalTrainTool\venv"
)

if exist "%VENV_DIR%\Scripts\python.exe" goto :venv_ready

echo [1/3] Creating Python virtual environment in:
echo       %VENV_DIR%
"%PYTHON_EXE%" -m venv "%VENV_DIR%"
if errorlevel 1 goto :venv_error

:venv_ready
set "VENV_PY=%VENV_DIR%\Scripts\python.exe"

REM Install/verify dependencies if any required package is missing (includes the tray icon packages)
"%VENV_PY%" -c "import nicegui, serial, pystray, PIL" >nul 2>&1
if not errorlevel 1 (
    echo [2/3] Dependencies already installed.
    goto :run_app
)

echo [2/3] Installing required packages from requirements.txt...
"%VENV_PY%" -m pip install --upgrade pip
"%VENV_PY%" -m pip install -r requirements.txt
if errorlevel 1 goto :pip_error

:run_app
echo [3/3] Starting TotalTrainTool server...
echo       Open http://localhost:8080 in your browser if it does not open automatically.
echo       Press Ctrl+C in this window to stop the server.
echo.

"%VENV_PY%" app.py

echo.
echo TotalTrainTool has stopped.
pause
endlocal
exit /b 0

:no_python
echo [ERROR] Could not locate a working Python 3 installation.
echo.
echo If Python is installed in a custom folder, add it to your Windows PATH
echo or disable the Microsoft Store stub under:
echo   Settings ^> Apps ^> Advanced app settings ^> App execution aliases
echo   Turn OFF python.exe and python3.exe
echo.
pause
endlocal
exit /b 1

:venv_error
echo [ERROR] Failed to create virtual environment.
pause
endlocal
exit /b 1

:pip_error
echo [ERROR] Failed to install dependencies.
echo Make sure this PC has Internet access for the first-time install.
pause
endlocal
exit /b 1
