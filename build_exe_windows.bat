@echo off
setlocal
cd /d "%~dp0"

echo ============================================================
echo   Petit Planet Assistant - 1-Click Windows EXE Builder
echo ============================================================
echo.

if exist ".venv\Scripts\python.exe" goto USE_VENV
echo [1/4] Creating .venv environment...
py -3 -m venv .venv
if errorlevel 1 goto TRY_PYTHON
goto USE_VENV

:TRY_PYTHON
python -m venv .venv
if errorlevel 1 goto ERR_NO_PYTHON

:USE_VENV
set "PY=.venv\Scripts\python.exe"
echo [2/4] Installing runtime packages and PyInstaller...
"%PY%" -m pip install --upgrade pip
"%PY%" -m pip install -r requirements-windows.txt
if errorlevel 1 goto ERR_PIP
"%PY%" -m pip install pyinstaller
if errorlevel 1 goto ERR_PIP

echo [3/4] Building standalone PetitPlanetAssistant.exe (no console window)...
"%PY%" -m PyInstaller --clean --noconfirm PetitPlanetAssistant.spec
if errorlevel 1 goto ERR_BUILD

if not exist "dist\PetitPlanetAssistant.exe" goto ERR_BUILD
echo [4/4] Copying PetitPlanetAssistant.exe to root folder...
copy /Y "dist\PetitPlanetAssistant.exe" "PetitPlanetAssistant.exe" >nul
echo.
echo ============================================================
echo   BUILD SUCCESS!
echo   File ready: %~dp0PetitPlanetAssistant.exe
echo   Double-click PetitPlanetAssistant.exe (or Run as admin)
echo   to start without Python or CMD window!
echo ============================================================
echo.
pause
exit /b 0

:ERR_NO_PYTHON
echo ERROR: Python 3.10+ not found. Please install Python from python.org first.
pause
exit /b 1

:ERR_PIP
echo ERROR: Failed to install dependencies or PyInstaller.
pause
exit /b 1

:ERR_BUILD
echo ERROR: PyInstaller build failed. Check the messages above.
pause
exit /b 1
