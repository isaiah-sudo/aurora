[CmdletBinding()]
param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$AuroraArgs
)

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (-not (Test-Path ".venv\Scripts\python.exe")) {
    Write-Host "[Aurora] Creating Python virtual environment..."
    python -m venv .venv
    & ".\.venv\Scripts\pip.exe" install -e ".[dev]"
}

if (-not (Test-Path "widgets\node_modules") -and (Get-Command npm -ErrorAction SilentlyContinue)) {
    Write-Host "[Aurora] Installing Electron widget dependencies..."
    Push-Location widgets
    npm install
    Pop-Location
}

if (-not $AuroraArgs -or $AuroraArgs.Count -eq 0) {
    if (-not (Test-Path "state\snapshots\baseline\manifest.json")) {
        & ".\.venv\Scripts\aurora.exe" backup
    }
    & ".\.venv\Scripts\aurora.exe" start
} else {
    & ".\.venv\Scripts\aurora.exe" @AuroraArgs
}
exit $LASTEXITCODE
