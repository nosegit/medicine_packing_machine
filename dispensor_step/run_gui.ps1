# PowerShell launcher for Kamoer Stepper RS485 Controller GUI (Conda)
$ErrorActionPreference = "Stop"
$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $scriptDir

$envName = "kamoer_stepper"
$env:PYTHONUNBUFFERED = "1"

$candidateRoots = @(
    "$env:USERPROFILE\anaconda3",
    "$env:USERPROFILE\miniconda3",
    "$env:USERPROFILE\miniforge3",
    "$env:USERPROFILE\mambaforge",
    "$env:USERPROFILE\.conda",
    "$env:LOCALAPPDATA\anaconda3",
    "$env:LOCALAPPDATA\miniconda3",
    "$env:LOCALAPPDATA\miniforge3",
    "$env:ProgramData\anaconda3",
    "$env:ProgramData\miniconda3",
    "C:\ProgramData\anaconda3",
    "C:\ProgramData\miniconda3",
    "C:\anaconda3",
    "C:\miniconda3",
    "C:\miniforge3"
)

function Test-PythonGuiReady([string]$PythonExe) {
    if (-not $PythonExe -or -not (Test-Path $PythonExe)) { return $false }
    & $PythonExe -c "import serial, tkinter" 2>$null
    return ($LASTEXITCODE -eq 0)
}

function Invoke-Gui([string]$PythonExe) {
    if (-not (Test-PythonGuiReady $PythonExe)) {
        Write-Host "[INFO] Installing packages from requirements.txt into $PythonExe..." -ForegroundColor Cyan
        & $PythonExe -m pip install -r "$scriptDir\requirements.txt"
    }
    Write-Host "[INFO] Launching Kamoer Stepper GUI via: $PythonExe" -ForegroundColor Green
    & $PythonExe -u "$scriptDir\gui_app.py"
    exit $LASTEXITCODE
}

# 1. Check active conda env if it matches $envName
if ($env:CONDA_DEFAULT_ENV -eq $envName -and $env:CONDA_PREFIX -and (Test-Path "$env:CONDA_PREFIX\python.exe")) {
    Invoke-Gui "$env:CONDA_PREFIX\python.exe"
}

# 2. Check existing $envName conda environment in standard locations
foreach ($root in $candidateRoots) {
    $candidate = "$root\envs\$envName\python.exe"
    if (Test-Path $candidate) {
        Invoke-Gui $candidate
    }
}

# 3. Locate conda executable/batch file (ignore PowerShell 'conda' wrapper function!)
$condaCmd = $null
foreach ($root in $candidateRoots) {
    foreach ($rel in @("condabin\conda.bat", "Scripts\conda.exe", "Library\bin\conda.bat")) {
        $p = Join-Path $root $rel
        if (Test-Path $p) {
            $condaCmd = $p
            break
        }
    }
    if ($condaCmd) { break }
}
if (-not $condaCmd) {
    $appConda = Get-Command conda.exe, conda.bat -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($appConda) { $condaCmd = $appConda.Source }
}

if ($condaCmd) {
    Write-Host "[INFO] Using Conda: $condaCmd" -ForegroundColor Cyan
    $envList = & $condaCmd env list 2>$null
    if ($LASTEXITCODE -eq 0 -and ($envList -notmatch "\b$envName\b")) {
        Write-Host "[INFO] Creating Conda environment '$envName' from environment.yml..." -ForegroundColor Cyan
        & $condaCmd env create -f "$scriptDir\environment.yml"
        if ($LASTEXITCODE -ne 0) {
            Write-Host "[WARN] conda env create failed; attempting minimal create..." -ForegroundColor Yellow
            & $condaCmd create -y -n $envName python=3.11 tk pip
            if ($LASTEXITCODE -eq 0) {
                & $condaCmd run -n $envName pip install -r "$scriptDir\requirements.txt"
            }
        }
    }

    # Re-check env python after creation
    foreach ($root in $candidateRoots) {
        $candidate = "$root\envs\$envName\python.exe"
        if (Test-Path $candidate) {
            Invoke-Gui $candidate
        }
    }

    $pyPath = (& $condaCmd run -n $envName python -c "import sys; print(sys.executable)" 2>$null | Select-Object -Last 1)
    if ($pyPath -and (Test-Path $pyPath.Trim())) {
        Invoke-Gui $pyPath.Trim()
    }
    Write-Host "[WARN] Could not launch via Conda env '$envName'; checking fallback Python..." -ForegroundColor Yellow
}

# 4. Fallback to system Python (ignoring Windows Store alias unless real)
$pyApps = Get-Command python.exe -CommandType Application -ErrorAction SilentlyContinue
foreach ($py in $pyApps) {
    if ($py.Source -notmatch "WindowsApps") {
        Invoke-Gui $py.Source
    }
}

Write-Error "Failed to launch GUI: neither a working Conda environment nor Python with Tkinter/pyserial was found."
