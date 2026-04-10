@echo off
title GST Reconciliation App

:: ─────────────────────────────────────────────────────────────────────────────
::  GST Reconciliation – Windows Launcher
::  Double-click this file to start the application.
:: ─────────────────────────────────────────────────────────────────────────────

cd /d "%~dp0"

:: Check Python
where python >nul 2>nul
if %ERRORLEVEL% NEQ 0 (
    echo.
    echo  ERROR: Python not found in PATH.
    echo.
    echo  Please install Python 3.10+ from https://www.python.org/downloads/
    echo  Make sure to check "Add Python to PATH" during installation.
    echo.
    pause
    exit /b 1
)

:: Check if venv exists, create if not
if not exist "venv\Scripts\activate.bat" (
    echo  Creating virtual environment…
    python -m venv venv
    if %ERRORLEVEL% NEQ 0 (
        echo  ERROR: Could not create virtual environment.
        pause
        exit /b 1
    )
)

:: Activate venv
call venv\Scripts\activate.bat

:: Install / upgrade dependencies
echo  Checking dependencies…
pip install -q -r requirements.txt
if %ERRORLEVEL% NEQ 0 (
    echo  WARNING: Some packages may not have installed correctly.
)

echo.
echo  ╔══════════════════════════════════════════════════════════╗
echo  ║     GST Reconciliation – Starting Web Application       ║
echo  ║                                                          ║
echo  ║  Open your browser at:  http://127.0.0.1:5000           ║
echo  ║  Press Ctrl+C to stop                                    ║
echo  ╚══════════════════════════════════════════════════════════╝
echo.

python app.py

pause
