@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title PP Companion Debug Console

set "PYTHONPATH=%~dp0src"

if exist ".venv\Scripts\python.exe" goto run_venv

echo [LOI] Chua thay .venv. Hay chay setup_windows.bat truoc!
echo.
pause
exit /b 1

:run_venv
".venv\Scripts\python.exe" -m petit_assistant.main serve --open %*
echo.
pause
exit /b 0
