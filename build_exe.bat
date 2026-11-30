@echo off
rem OpenOSC RAW Viewer v1.0 - build script
rem Made by Nikonist - 2026-11-30 - version v1.0
rem Builds "dist\OpenOSC RAW Viewer v1.0.exe" : one standalone exe, no Python needed on the PCs that run it.
rem Made for Python 3.8 64-bit (the last Python for Windows 7). The exe then runs on Windows 7 to 11.
setlocal
cd /d "%~dp0"

rem ---- find Python 3.8 (py launcher first, then python on PATH)
set PY=
py -3.8 -c "import sys" >nul 2>nul && set PY=py -3.8
if not defined PY (
  python -c "import sys" >nul 2>nul && set PY=python
)
if not defined PY (
  echo [ERROR] Python not found. Install Python 3.8.10 64-bit and tick "Add Python 3.8 to PATH".
  goto fail
)
echo Using: %PY%
%PY% -c "import sys,struct; print('Python', sys.version.split()[0], struct.calcsize('P')*8, 'bit')"
%PY% -c "import sys; sys.exit(0 if sys.version_info[:2]==(3,8) else 1)"
if errorlevel 1 echo [WARNING] This is not Python 3.8 - the pinned packages are chosen for 3.8.
%PY% -c "import tkinter" >nul 2>nul
if errorlevel 1 (
  echo [ERROR] This Python has no tkinter. Re-run the Python installer, choose Modify and tick "tcl/tk and IDLE".
  goto fail
)

rem ---- clean build environment (removed and recreated every time, avoids leftovers from failed attempts)
if exist .venv-build rmdir /s /q .venv-build
echo.
echo Creating build environment...
%PY% -m venv .venv-build
if errorlevel 1 goto fail
set VPY=.venv-build\Scripts\python.exe

echo.
echo Installing packages (needs internet, a few minutes)...
%VPY% -m pip install --upgrade "pip<25.1" "setuptools<70" wheel
%VPY% -m pip install --prefer-binary -r requirements-win7.txt
if errorlevel 1 (
  echo [ERROR] Package install failed - see the messages above.
  goto fail
)

echo.
echo Checking the app imports...
%VPY% -c "import numpy, matplotlib, tkinter; matplotlib.use('TkAgg'); from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg; print('numpy', numpy.__version__, 'matplotlib', matplotlib.__version__)"
if errorlevel 1 goto fail

echo.
echo Building the exe...
if exist build rmdir /s /q build
if exist dist rmdir /s /q dist
%VPY% -m PyInstaller --noconfirm --clean --onefile --windowed ^
  --name "OpenOSC RAW Viewer v1.0" ^
  --icon osc_raw_viewer.ico ^
  --version-file version_info.txt ^
  --add-data "osc_raw_viewer.ico;." ^
  --add-data "osc_raw_viewer.png;." ^
  --exclude-module PyQt5 --exclude-module PyQt6 --exclude-module PySide2 --exclude-module PySide6 ^
  --exclude-module IPython --exclude-module scipy --exclude-module pandas ^
  osc_raw_viewer.py
if errorlevel 1 goto fail
if not exist "dist\OpenOSC RAW Viewer v1.0.exe" goto fail

echo.
echo ============================================================
echo  Done:  %cd%\dist\OpenOSC RAW Viewer v1.0.exe
echo ============================================================
pause
exit /b 0

:fail
echo.
echo ============================================================
echo  BUILD FAILED. Please copy the last 20-30 lines above
echo  (right-click the title bar ^> Edit ^> Select All, then Enter)
echo  and paste them in the chat.
echo ============================================================
pause
exit /b 1
