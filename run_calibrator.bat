@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title PP Companion - Calibrator

set "PYTHONPATH=%~dp0src"

if exist ".venv\Scripts\python.exe" goto run_cal

echo [LOI] Chua thay .venv. Hay chay setup_windows.bat truoc de cai OpenCV!
echo.
pause
exit /b 1

:run_cal
".venv\Scripts\python.exe" -m petit_assistant.main calibrate
echo.
pause
exit /b 0
