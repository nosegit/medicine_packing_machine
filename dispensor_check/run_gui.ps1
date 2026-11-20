# PowerShell launcher for ESP32 Daisy-Chain Bus Tester GUI
$ErrorActionPreference = "Stop"
$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $scriptDir

$envName = "dispenser_check"
$candidatePaths = @(
    $env:CONDA_PREFIX,
    "$env:USERPROFILE\anaconda3\envs\$envName",
    "$env:USERPROFILE\miniconda3\envs\$envName",
    "$env:USERPROFILE\miniforge3\envs\$envName",
    "$env:USERPROFILE\mambaforge\envs\$envName",
    "$env:USERPROFILE\.conda\envs\$envName",
    "$env:LOCALAPPDATA\anaconda3\envs\$envName",
    "$env:LOCALAPPDATA\miniconda3\envs\$envName",
    "$env:LOCALAPPDATA\miniforge3\envs\$envName",
    "$env:ProgramData\anaconda3\envs\$envName",
    "$env:ProgramData\miniconda3\envs\$envName",
    "C:\ProgramData\anaconda3\envs\$envName",
    "C:\ProgramData\miniconda3\envs\$envName",
    "C:\anaconda3\envs\$envName",
    "C:\miniconda3\envs\$envName",
    "C:\miniforge3\envs\$envName"
)

$foundPython = $null
foreach ($path in $candidatePaths) {
    if ($path -and (Test-Path "$path\python.exe")) {
        $foundPython = "$path\python.exe"
        break
    }
}

if ($foundPython) {
    Write-Host "[INFO] Launching ESP32 Bus Tester GUI via: $foundPython" -ForegroundColor Green
    Start-Process -FilePath $foundPython -ArgumentList "`"$scriptDir\gui_app.py`"" -WorkingDirectory $scriptDir
    exit 0
}

# If not found directly, check if conda command exists
$conda = Get-Command conda -ErrorAction SilentlyContinue
if ($conda) {
    # Check if env exists
    $envList = & conda env list
    if ($envList -notmatch $envName) {
        Write-Host "[INFO] Creating Conda environment '$envName' from environment.yml..." -ForegroundColor Cyan
        & conda env create -f "$scriptDir\environment.yml"
    }
    Write-Host "[INFO] Launching via conda run..." -ForegroundColor Green
    & conda run -n $envName python "$scriptDir\gui_app.py"
    exit 0
}

# Fallback to system python
$python = Get-Command python -ErrorAction SilentlyContinue
if ($python) {
    Write-Host "[INFO] Conda not found. Launching via system Python in PATH..." -ForegroundColor Yellow
    python -m pip install -q -r "$scriptDir\requirements.txt"
    Start-Process -FilePath "python" -ArgumentList "`"$scriptDir\gui_app.py`"" -WorkingDirectory $scriptDir
    exit 0
}

Write-Error "Neither Conda nor Python was found on this system. Please install Anaconda/Miniconda or Python 3.11+."
