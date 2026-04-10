@echo off
title GST Reconciliation – Restart Server

echo.
echo  Stopping all running Python processes...
powershell -Command "Get-Process python -ErrorAction SilentlyContinue | Stop-Process -Force"
timeout /t 1 /nobreak >nul

echo  Starting fresh server...
start "" /B venv\Scripts\python.exe app.py

echo  Waiting for server to start...
timeout /t 3 /nobreak >nul

echo  Opening browser...
start http://127.0.0.1:5000

echo.
echo  Server running at http://127.0.0.1:5000
echo  Close this window to stop the server, or run stop_server.bat
echo.
venv\Scripts\python.exe app.py
