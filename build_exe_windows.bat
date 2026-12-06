@echo off
setlocal
cd /d "%~dp0"

echo ============================================================
echo   Petit Planet Assistant - 1-Click Windows Portable Builder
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
echo [2/4] Installing runtime packages, RapidOCR, and PyInstaller...
"%PY%" -m pip install --upgrade pip
"%PY%" -m pip install -r requirements-windows.txt
if errorlevel 1 goto ERR_PIP
"%PY%" -m pip install rapidocr-onnxruntime pyinstaller
if errorlevel 1 goto ERR_PIP

echo [3/4] Building PetitPlanetAssistant portable folder (onedir)...
"%PY%" -m PyInstaller --clean --noconfirm PetitPlanetAssistant.spec
if errorlevel 1 goto ERR_BUILD

if not exist "dist\PetitPlanetAssistant\PetitPlanetAssistant.exe" goto ERR_BUILD
copy /Y "stop_windows.bat" "dist\PetitPlanetAssistant\stop_windows.bat" >nul
echo [4/4] Packaging dist\PetitPlanetAssistant-win-x64.zip...
powershell -NoProfile -Command "Compress-Archive -Path dist\PetitPlanetAssistant\* -DestinationPath dist\PetitPlanetAssistant-win-x64.zip -Force"
echo.
echo ============================================================
echo   BUILD SUCCESS!
echo   Folder : %~dp0dist\PetitPlanetAssistant\PetitPlanetAssistant.exe
echo   ZIP    : %~dp0dist\PetitPlanetAssistant-win-x64.zip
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
