@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title PP Companion - Setup

echo ========================================================
echo   Cai dat moi truong Petit Planet Assistant - Windows
echo ========================================================
echo.

set "PY_CMD="

py -3 -c "import sys" >nul 2>nul
if not errorlevel 1 goto found_py_launcher

python -c "import sys" >nul 2>nul
if not errorlevel 1 goto found_python

python3 -c "import sys" >nul 2>nul
if not errorlevel 1 goto found_python3

echo [LOI] Khong tim thay Python tren may!
echo.
echo Huong dan khac phuc:
echo   1. Tai Python 3.10 - 3.12 tai https://www.python.org/downloads/
echo   2. Khi cai dat, nho tick o "Add python.exe to PATH".
echo   3. Khoi dong lai may hoac mo lai setup_windows.bat.
echo.
pause
exit /b 1

:found_py_launcher
set "PY_CMD=py -3"
goto python_ready

:found_python
set "PY_CMD=python"
goto python_ready

:found_python3
set "PY_CMD=python3"
goto python_ready

:python_ready
echo [OK] Tim thay Python:
%PY_CMD% --version
echo.

if exist ".venv\Scripts\python.exe" goto venv_exists
echo [1/4] Dang tao moi truong ao .venv ...
%PY_CMD% -m venv .venv
if errorlevel 1 goto err_venv
goto venv_ready

:venv_exists
echo [1/4] Da co san .venv, bo qua buoc tao moi.

:venv_ready
echo.
echo [2/4] Dang nang cap pip ...
".venv\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 echo [CANH BAO] Khong nang cap duoc pip, van tiep tuc cai thu vien...

echo.
echo [3/4] Dang cai thu vien loi: OpenCV, NumPy, MSS, Pillow ...
".venv\Scripts\python.exe" -m pip install -r requirements-windows.txt
if errorlevel 1 goto err_deps

echo.
echo [4/4] Dang cai thu vien OCR tuy chon: rapidocr-onnxruntime ...
".venv\Scripts\python.exe" -m pip install rapidocr-onnxruntime
if errorlevel 1 echo [LUU Y] Bo qua RapidOCR - khong bat buoc, OpenCV van hoat dong day du.

echo.
echo ========================================================
echo   [HOAN TAT] Cai dat thanh cong!
echo   Hay nhay dup 'run_windows.bat' de mo Tro ly.
echo ========================================================
echo.
pause
exit /b 0

:err_venv
echo.
echo [LOI] Khong tao duoc .venv. Hay thu chay bang quyen Administrator hoac cai lai Python tu python.org.
echo.
pause
exit /b 1

:err_deps
echo.
echo [LOI] Cai dat thu vien that bai. Hay kiem tra ket noi mang hoac dung Python 3.10 - 3.12.
echo.
pause
exit /b 1
