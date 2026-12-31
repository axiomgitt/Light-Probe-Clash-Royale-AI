@echo off
setlocal
cd /d "%~dp0"
echo === Light AI installation ===

if exist ".venv\Scripts\python.exe" goto deps

rem every package of requirements.txt is made for Python 3.12
set "PY="
py -3.12 -c "import sys" >nul 2>&1
if not errorlevel 1 set "PY=py -3.12"
if not defined PY (
    python -c "import sys; sys.exit(sys.version_info[:2] != (3, 12))" >nul 2>&1
    if not errorlevel 1 set "PY=python"
)
if not defined PY (
    echo.
    echo ERROR: Python 3.12 was not found.
    echo Install Python 3.12 64-bit from https://www.python.org/downloads/windows/
    echo and tick "Add python.exe to PATH", then run install.bat again.
    goto fail
)

echo Creating the Python environment...
%PY% -m venv .venv
if errorlevel 1 (
    echo.
    echo ERROR: the Python environment could not be created.
    goto fail
)

:deps
echo Installing the packages, this can take several minutes...
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt pywebview==6.2.1
if errorlevel 1 (
    echo.
    echo ERROR: some packages were not installed. Check your Internet connection
    echo and your free disk space, about 2 GB, then run install.bat again.
    goto fail
)

".venv\Scripts\python.exe" -c "import torch, numpy, yaml, onnxruntime, orjson, PIL, zstandard, webview"
if errorlevel 1 (
    echo.
    echo ERROR: the installation is not usable. Delete the .venv folder and run install.bat again.
    goto fail
)

echo.
echo Installation complete. Start Light AI with:  .venv\Scripts\python.exe agent\light_app.py
if not defined LIGHT_NO_PAUSE pause
exit /b 0

:fail
echo.
if not defined LIGHT_NO_PAUSE pause
exit /b 1
