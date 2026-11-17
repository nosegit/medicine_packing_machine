# PowerShell launcher for ESP32 Daisy-Chain Bus Tester GUI
$ErrorActionPreference = "Stop"
$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $scriptDir

$condaPython = "C:\Users\nose\anaconda3\envs\dispenser_check\python.exe"

if (Test-Path $condaPython) {
    Write-Host "Launching ESP32 Bus Tester GUI via conda env 'dispenser_check'..." -ForegroundColor Green
    Start-Process -FilePath $condaPython -ArgumentList "`"$scriptDir\gui_app.py`"" -WorkingDirectory $scriptDir
} else {
    Write-Host "Conda environment not found at default location. Falling back to python in PATH..." -ForegroundColor Yellow
    Start-Process -FilePath "python" -ArgumentList "`"$scriptDir\gui_app.py`"" -WorkingDirectory $scriptDir
}
