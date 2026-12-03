# PowerShell launcher for RPi Dispenser Test UI (uses local .venv or parent .venv)
$ErrorActionPreference = "Stop"
$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $scriptDir

$localVenvPy = Join-Path $scriptDir ".venv\Scripts\python.exe"
$parentVenvPy = Join-Path (Split-Path -Parent $scriptDir) ".venv\Scripts\python.exe"

if (Test-Path $localVenvPy) {
    $venvPy = $localVenvPy
} elseif (Test-Path $parentVenvPy) {
    $venvPy = $parentVenvPy
} else {
    $venvDir = Join-Path $scriptDir ".venv"
    Write-Host "[INFO] Creating Python virtual environment at $venvDir..." -ForegroundColor Cyan
    $basePy = (Get-Command python.exe -CommandType Application | Where-Object { $_.Source -notmatch "WindowsApps" } | Select-Object -First 1).Source
    if (-not $basePy) {
        Write-Error "Python executable not found on PATH."
    }
    & $basePy -m venv $venvDir
    $venvPy = $localVenvPy
}

& $venvPy -c "import serial, gpiozero, tkinter" 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Host "[INFO] Installing dependencies from requirements.txt..." -ForegroundColor Cyan
    & $venvPy -m pip install -r (Join-Path $scriptDir "requirements.txt")
}

Write-Host "[INFO] Launching RPi Dispenser Test UI via $venvPy..." -ForegroundColor Green
& $venvPy -u (Join-Path $scriptDir "rpi_dispenser_ui.py") @args
exit $LASTEXITCODE
