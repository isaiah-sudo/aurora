@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\aurora.exe" (
    echo [Aurora] Virtual environment not found. Nothing to revert.
    pause
    exit /b 1
)

if "%~1"=="" (
    ".venv\Scripts\aurora.exe" revert --baseline
    set "RC=%errorlevel%"
    echo.
    if "%RC%"=="0" (
        echo [Aurora] Original baseline restored and verified.
    ) else (
        echo [Aurora] Revert failed with exit code %RC%.
    )
    pause
    exit /b %RC%
)

".venv\Scripts\aurora.exe" revert %*
exit /b %errorlevel%
