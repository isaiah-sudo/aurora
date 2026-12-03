[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

Write-Host "[1/3] Generating Aurora app icons..."
& ".\.venv\Scripts\python.exe" "scripts\generate_icons.py"

Write-Host "[2/3] Bundling Python backend with PyInstaller..."
if (Test-Path "build\py") { Remove-Item -Recurse -Force "build\py" }
& ".\.venv\Scripts\pyinstaller.exe" `
    --noconfirm `
    --clean `
    --onedir `
    --noconsole `
    --name aurora-backend `
    --distpath "build\py" `
    --workpath "build\py_work" `
    --icon "assets\aurora.ico" `
    --add-data "aurora\templates;aurora\templates" `
    --add-data "config.example.toml;." `
    --collect-submodules pystray `
    "aurora\cli.py"

if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed with exit code $LASTEXITCODE" }

Write-Host "[3/3] Building Aurora.exe and Windows NSIS installer..."
$env:CSC_IDENTITY_AUTO_DISCOVERY = "false"
Push-Location "widgets"
try {
    npx electron-builder --win nsis
    if ($LASTEXITCODE -ne 0) { throw "electron-builder failed with exit code $LASTEXITCODE" }
} finally {
    Pop-Location
}

Write-Host ""
Write-Host "Build complete:"
Get-ChildItem "dist" -File | Select-Object Name, Length
