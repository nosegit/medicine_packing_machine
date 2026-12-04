# PowerShell launcher for Dispenser Mobile Web Control Server
param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$ServerArgs
)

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

$env:PYTHONUNBUFFERED = "1"

if ($foundPython) {
    Write-Host "[INFO] Launching Dispenser Mobile Web Server via: $foundPython" -ForegroundColor Green
    & $foundPython -u "$scriptDir\src\web_server.py" @ServerArgs
    exit $LASTEXITCODE
}

$conda = Get-Command conda -ErrorAction SilentlyContinue
if ($conda) {
    Write-Host "[INFO] Launching Dispenser Mobile Web Server via conda run..." -ForegroundColor Green
    & conda run --no-capture-output -n $envName python -u "$scriptDir\src\web_server.py" @ServerArgs
    exit $LASTEXITCODE
}

$python = Get-Command python -ErrorAction SilentlyContinue
if ($python) {
    Write-Host "[INFO] Launching via system Python in PATH..." -ForegroundColor Yellow
    & python -u "$scriptDir\src\web_server.py" @ServerArgs
    exit $LASTEXITCODE
}

Write-Error "Neither Conda nor Python was found on this system. Please install Anaconda/Miniconda or Python 3.11+."
