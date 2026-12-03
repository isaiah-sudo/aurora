@echo off
setlocal
cd /d "%~dp0"

if "%~1"=="" (
    if exist "dist\win-unpacked\Aurora.exe" (
        start "" "dist\win-unpacked\Aurora.exe"
        exit /b 0
    )
    if exist "widgets\node_modules\electron\dist\electron.exe" (
        start "" "widgets\node_modules\electron\dist\electron.exe" "widgets"
        exit /b 0
    )
)

if not exist ".venv\Scripts\python.exe" (
    echo [Aurora] Creating Python virtual environment...
    python -m venv .venv
    if errorlevel 1 exit /b %errorlevel%
    ".venv\Scripts\pip.exe" install -e ".[dev]"
    if errorlevel 1 exit /b %errorlevel%
)

if not exist "widgets\node_modules" (
    where npm >nul 2>nul
    if not errorlevel 1 (
        echo [Aurora] Installing Electron widget dependencies...
        pushd widgets
        call npm install
        popd
    )
)

if "%~1"=="" (
    start "" "widgets\node_modules\electron\dist\electron.exe" "widgets"
    exit /b 0
)

".venv\Scripts\aurora.exe" %*
exit /b %errorlevel%
