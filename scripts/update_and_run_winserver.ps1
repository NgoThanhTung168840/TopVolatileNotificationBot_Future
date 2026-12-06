[CmdletBinding()]
param(
    [string]$SmokeSymbol = "SOLUSDT",
    [switch]$SkipPull,
    [switch]$SkipSmoke
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$projectRoot = Split-Path -Parent $PSScriptRoot
$pythonExe = Join-Path $projectRoot ".venv\Scripts\python.exe"

Set-Location $projectRoot

if (-not (Test-Path -LiteralPath $pythonExe -PathType Leaf)) {
    throw "Virtual environment was not found at: $pythonExe"
}

if (-not $SkipPull) {
    Write-Host "[1/5] Pulling origin/main..."
    git pull origin main
    if ($LASTEXITCODE -ne 0) {
        throw "git pull failed with exit code $LASTEXITCODE"
    }
}

Write-Host "[2/5] Installing the current project version..."
& $pythonExe -m pip install --force-reinstall --no-deps .
if ($LASTEXITCODE -ne 0) {
    throw "Project installation failed with exit code $LASTEXITCODE"
}

if (-not $SkipSmoke) {
    Write-Host "[3/5] Running release smoke test..."
    & $pythonExe scripts\release_smoke.py
    if ($LASTEXITCODE -ne 0) {
        throw "Release smoke test failed with exit code $LASTEXITCODE"
    }

    Write-Host "[4/5] Running read-only trend smoke test for $SmokeSymbol..."
    & $pythonExe scripts\trend_live_smoke.py --symbol $SmokeSymbol
    if ($LASTEXITCODE -ne 0) {
        throw "Trend smoke test failed with exit code $LASTEXITCODE"
    }
}
else {
    Write-Host "[3/5] Release smoke test skipped."
    Write-Host "[4/5] Trend smoke test skipped."
}

Write-Host "[5/5] Starting Top Futures Notification Bot..."
& $pythonExe -m top_futures_notification_bot
exit $LASTEXITCODE
