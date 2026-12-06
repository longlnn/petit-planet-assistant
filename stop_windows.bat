@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title PP Companion - Stop All

echo Dang End Task toan bo ung dung, cua so app va HUD cua Petit Planet Assistant...

powershell -NoProfile -Command "try { Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:8765/api/system/shutdown' -TimeoutSec 2 | Out-Null } catch {}" >nul 2>nul

taskkill /IM PetitPlanetAssistant.exe /T /F >nul 2>nul

if not exist "logs\ui.pid" goto kill_backend_pid
set /p UI_PID=<"logs\ui.pid"
if not "%UI_PID%"=="" taskkill /PID %UI_PID% /T /F >nul 2>nul
del /f /q "logs\ui.pid" >nul 2>nul

:kill_backend_pid
if not exist "logs\assistant.pid" goto kill_by_cmd
set /p APP_PID=<"logs\assistant.pid"
if not "%APP_PID%"=="" taskkill /PID %APP_PID% /T /F >nul 2>nul
del /f /q "logs\assistant.pid" >nul 2>nul

:kill_by_cmd
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*petit_assistant*' -or $_.CommandLine -like '*pp_app_profile*' -or $_.Name -eq 'PetitPlanetAssistant.exe' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" >nul 2>nul

echo [HOAN TAT] Da End Task sach toan bo ung dung, cua so app va HUD!
timeout /t 2 >nul
exit /b 0
