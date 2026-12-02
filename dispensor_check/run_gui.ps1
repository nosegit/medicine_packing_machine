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

$env:PYTHONUNBUFFERED = "1"

$reqCheckScript = "import importlib.metadata as m, re, sys; reqs = [l.split('#',1)[0].strip() for l in open(sys.argv[1], encoding='utf-8') if l.split('#',1)[0].strip()]; [m.version(re.split(r'[<>=!~;\[]', r, maxsplit=1)[0].strip()) for r in reqs]; bad = [r for r in reqs if (g := re.search(r'>=\s*([0-9]+(?:\.[0-9]+)*)', r)) and tuple(int(x) for x in re.findall(r'\d+', m.version(re.split(r'[<>=!~;\[]', r, maxsplit=1)[0].strip()))[:len(g.group(1).split('.'))]) < tuple(int(x) for x in g.group(1).split('.'))]; sys.exit(1 if bad else 0)"

if ($foundPython) {
    & $foundPython -c $reqCheckScript "$scriptDir\requirements.txt" 2>$null
    if ($LASTEXITCODE -ne 0) {
        Write-Host "[INFO] Installing missing/outdated packages from requirements.txt..." -ForegroundColor Cyan
        & $foundPython -m pip install -r "$scriptDir\requirements.txt"
    }
    Write-Host "[INFO] Launching ESP32 Bus Tester GUI via: $foundPython" -ForegroundColor Green
    Write-Host "[INFO] Terminal output active. Close the GUI window to exit." -ForegroundColor Cyan
    & $foundPython -u "$scriptDir\src\gui_app.py"
    exit $LASTEXITCODE
}

# If not found directly, check if conda command exists
$conda = Get-Command conda -ErrorAction SilentlyContinue
if ($conda) {
    # Check if env exists
    $envList = & conda env list
    if ($envList -notmatch $envName) {
        Write-Host "[INFO] Creating Conda environment '$envName' from environment.yml..." -ForegroundColor Cyan
        & conda env create -f "$scriptDir\environment.yml"
    } else {
        & conda run -n $envName python -c $reqCheckScript "$scriptDir\requirements.txt" 2>$null
        if ($LASTEXITCODE -ne 0) {
            Write-Host "[INFO] Installing missing/outdated packages from requirements.txt..." -ForegroundColor Cyan
            & conda run --no-capture-output -n $envName python -m pip install -r "$scriptDir\requirements.txt"
        }
    }
    Write-Host "[INFO] Launching via conda run..." -ForegroundColor Green
    Write-Host "[INFO] Terminal output active. Close the GUI window to exit." -ForegroundColor Cyan
    & conda run --no-capture-output -n $envName python -u "$scriptDir\src\gui_app.py"
    exit $LASTEXITCODE
}

# Fallback to system python
$python = Get-Command python -ErrorAction SilentlyContinue
if ($python) {
    Write-Host "[INFO] Conda not found. Launching via system Python in PATH..." -ForegroundColor Yellow
    python -m pip install -q -r "$scriptDir\requirements.txt"
    Write-Host "[INFO] Terminal output active. Close the GUI window to exit." -ForegroundColor Cyan
    & python -u "$scriptDir\src\gui_app.py"
    exit $LASTEXITCODE
}

Write-Error "Neither Conda nor Python was found on this system. Please install Anaconda/Miniconda or Python 3.11+."
