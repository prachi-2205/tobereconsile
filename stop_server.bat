@echo off
title GST Reconciliation – Stop Server

echo.
echo  Stopping all running Python processes...
powershell -Command "Get-Process python -ErrorAction SilentlyContinue | Stop-Process -Force"
timeout /t 1 /nobreak >nul

echo  Verifying port 5000 is free...
powershell -Command "$r = netstat -ano | Select-String ':5000.*LISTENING'; if ($r) { Write-Host '  WARNING: Port 5000 still in use' } else { Write-Host '  Port 5000 is free' }"

echo.
echo  Done. All Python server processes stopped.
pause
