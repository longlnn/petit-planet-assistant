@echo off
setlocal EnableExtensions
cd /d "%~dp0"

set "PYTHONPATH=%~dp0src"

if exist ".venv\Scripts\pythonw.exe" goto launch_hidden_venv
if exist ".venv\Scripts\python.exe" goto launch_visible_venv

echo [CANH BAO] Chua thay moi truong .venv!
echo Hay chay 'setup_windows.bat' truoc de cai OpenCV va MSS.
echo.
pause
exit /b 1

:launch_hidden_venv
powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%~dp0.venv\Scripts\pythonw.exe' -ArgumentList '-m petit_assistant.main serve --open' -WorkingDirectory '%~dp0' -Verb RunAs"
exit /b 0

:launch_visible_venv
powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%~dp0.venv\Scripts\python.exe' -ArgumentList '-m petit_assistant.main serve --open' -WorkingDirectory '%~dp0' -Verb RunAs"
exit /b 0
