@echo off
setlocal EnableDelayedExpansion
title ESP32 Daisy-Chain Bus Tester
cd /d "%~dp0"

echo =========================================================
echo       ESP32 Daisy-Chain Bus Tester & QA Suite
echo =========================================================
echo.

set "ENV_NAME=dispenser_check"
set "CONDA_CMD="
set "ENV_PYTHON="

:: ── 1. Check if an existing dispenser_check environment python can be found directly ──
for %%P in (
    "%CONDA_PREFIX%"
    "%USERPROFILE%\anaconda3\envs\%ENV_NAME%"
    "%USERPROFILE%\miniconda3\envs\%ENV_NAME%"
    "%USERPROFILE%\miniforge3\envs\%ENV_NAME%"
    "%USERPROFILE%\mambaforge\envs\%ENV_NAME%"
    "%USERPROFILE%\.conda\envs\%ENV_NAME%"
    "%LOCALAPPDATA%\anaconda3\envs\%ENV_NAME%"
    "%LOCALAPPDATA%\miniconda3\envs\%ENV_NAME%"
    "%LOCALAPPDATA%\miniforge3\envs\%ENV_NAME%"
    "%ProgramData%\anaconda3\envs\%ENV_NAME%"
    "%ProgramData%\miniconda3\envs\%ENV_NAME%"
    "C:\ProgramData\anaconda3\envs\%ENV_NAME%"
    "C:\ProgramData\miniconda3\envs\%ENV_NAME%"
    "C:\anaconda3\envs\%ENV_NAME%"
    "C:\miniconda3\envs\%ENV_NAME%"
    "C:\miniforge3\envs\%ENV_NAME%"
) do (
    if exist "%%~P\python.exe" (
        set "ENV_PYTHON=%%~P\python.exe"
        goto launch_gui
    )
)

:: ── 2. Locate Conda executable ──────────────────────────────────────────────
where conda >nul 2>nul
if %errorlevel% equ 0 (
    set "CONDA_CMD=conda"
    goto conda_ready
)

for %%P in (
    "%USERPROFILE%\anaconda3"
    "%USERPROFILE%\miniconda3"
    "%USERPROFILE%\miniforge3"
    "%USERPROFILE%\mambaforge"
    "%LOCALAPPDATA%\anaconda3"
    "%LOCALAPPDATA%\miniconda3"
    "%LOCALAPPDATA%\miniforge3"
    "%ProgramData%\anaconda3"
    "%ProgramData%\miniconda3"
    "C:\ProgramData\anaconda3"
    "C:\ProgramData\miniconda3"
    "C:\anaconda3"
    "C:\miniconda3"
    "C:\miniforge3"
) do (
    if exist "%%~P\condabin\conda.bat" (
        set "CONDA_CMD=%%~P\condabin\conda.bat"
        goto conda_ready
    )
    if exist "%%~P\Scripts\conda.exe" (
        set "CONDA_CMD=%%~P\Scripts\conda.exe"
        goto conda_ready
    )
)

:: ── 3. Fallback: Conda not found, check system Python in PATH ───────────────
echo [INFO] Conda was not found in PATH or standard installation locations.
echo [INFO] Checking for system Python...
where python >nul 2>nul
if %errorlevel% equ 0 (
    echo [INFO] Found system Python in PATH.
    echo [INFO] Verifying / installing dependencies from requirements.txt...
    python -m pip install -q -r "%~dp0requirements.txt"
    echo [INFO] Starting GUI...
    start "" python "%~dp0gui_app.py"
    exit /b 0
)

echo.
echo ======================================================================
echo [ERROR] Neither Conda nor Python was found on this computer.
echo.
echo Please install Anaconda/Miniconda or Python 3.11+ to run this app:
echo   - Miniconda: https://docs.conda.io/en/latest/miniconda.html
echo   - Python:    https://www.python.org/downloads/
echo.
echo If Conda is installed in a non-standard location, add its 'condabin'
echo folder to your system PATH and run this script again.
echo ======================================================================
echo.
pause
exit /b 1

:conda_ready
echo [INFO] Using Conda: "%CONDA_CMD%"

:: ── 4. Verify whether dispenser_check environment exists; create if missing ──
call "%CONDA_CMD%" env list | findstr /i /c:"%ENV_NAME%" >nul 2>nul
if %errorlevel% neq 0 (
    echo.
    echo ======================================================================
    echo [INFO] Conda environment '%ENV_NAME%' was not found.
    echo [INFO] Creating '%ENV_NAME%' from environment.yml...
    echo [INFO] This initial setup may take 2-5 minutes. Please wait...
    echo ======================================================================
    echo.
    call "%CONDA_CMD%" env create -f "%~dp0environment.yml"
    if !errorlevel! neq 0 (
        echo.
        echo [WARNING] 'conda env create' failed. Attempting fallback creation...
        call "%CONDA_CMD%" create -y -n %ENV_NAME% python=3.11 tk pip
        call "%CONDA_CMD%" run -n %ENV_NAME% pip install -r "%~dp0requirements.txt"
    )
)

:: ── 5. Detect Python path inside the environment ────────────────────────────
for /f "delims=" %%I in ('call "%CONDA_CMD%" run -n %ENV_NAME% python -c "import sys; print(sys.executable)" 2^>nul') do (
    set "ENV_PYTHON=%%I"
)

:launch_gui
if defined ENV_PYTHON (
    if exist "%ENV_PYTHON%" (
        echo [INFO] Starting GUI using:
        echo        "%ENV_PYTHON%"
        start "" "%ENV_PYTHON%" "%~dp0gui_app.py"
        exit /b 0
    )
)

echo [INFO] Starting GUI via conda run...
call "%CONDA_CMD%" run --no-capture-output -n %ENV_NAME% python "%~dp0gui_app.py"
if %errorlevel% neq 0 (
    echo.
    echo [ERROR] Failed to start GUI.
    pause
    exit /b 1
)
