@echo off
setlocal
title ESP32 Daisy-Chain Bus Tester
cd /d "%~dp0"

echo =========================================================
echo       ESP32 Daisy-Chain Bus Tester - Launching
echo =========================================================
echo.

set "ENV_NAME=dispenser_check"
set "ENV_PYTHON="
set "CONDA_CMD="
set PYTHONUNBUFFERED=1

REM Check active conda environment
if defined CONDA_PREFIX if exist "%CONDA_PREFIX%\python.exe" (
    set "ENV_PYTHON=%CONDA_PREFIX%\python.exe"
    goto :launch_gui
)

REM Check common conda environment locations
if exist "%USERPROFILE%\anaconda3\envs\%ENV_NAME%\python.exe" (
    set "ENV_PYTHON=%USERPROFILE%\anaconda3\envs\%ENV_NAME%\python.exe"
    goto :launch_gui
)
if exist "%USERPROFILE%\miniconda3\envs\%ENV_NAME%\python.exe" (
    set "ENV_PYTHON=%USERPROFILE%\miniconda3\envs\%ENV_NAME%\python.exe"
    goto :launch_gui
)
if exist "%USERPROFILE%\miniforge3\envs\%ENV_NAME%\python.exe" (
    set "ENV_PYTHON=%USERPROFILE%\miniforge3\envs\%ENV_NAME%\python.exe"
    goto :launch_gui
)
if exist "%USERPROFILE%\mambaforge\envs\%ENV_NAME%\python.exe" (
    set "ENV_PYTHON=%USERPROFILE%\mambaforge\envs\%ENV_NAME%\python.exe"
    goto :launch_gui
)
if exist "%USERPROFILE%\.conda\envs\%ENV_NAME%\python.exe" (
    set "ENV_PYTHON=%USERPROFILE%\.conda\envs\%ENV_NAME%\python.exe"
    goto :launch_gui
)
if exist "%LOCALAPPDATA%\anaconda3\envs\%ENV_NAME%\python.exe" (
    set "ENV_PYTHON=%LOCALAPPDATA%\anaconda3\envs\%ENV_NAME%\python.exe"
    goto :launch_gui
)
if exist "%LOCALAPPDATA%\miniconda3\envs\%ENV_NAME%\python.exe" (
    set "ENV_PYTHON=%LOCALAPPDATA%\miniconda3\envs\%ENV_NAME%\python.exe"
    goto :launch_gui
)
if exist "%LOCALAPPDATA%\miniforge3\envs\%ENV_NAME%\python.exe" (
    set "ENV_PYTHON=%LOCALAPPDATA%\miniforge3\envs\%ENV_NAME%\python.exe"
    goto :launch_gui
)
if exist "%ProgramData%\anaconda3\envs\%ENV_NAME%\python.exe" (
    set "ENV_PYTHON=%ProgramData%\anaconda3\envs\%ENV_NAME%\python.exe"
    goto :launch_gui
)
if exist "%ProgramData%\miniconda3\envs\%ENV_NAME%\python.exe" (
    set "ENV_PYTHON=%ProgramData%\miniconda3\envs\%ENV_NAME%\python.exe"
    goto :launch_gui
)
if exist "C:\ProgramData\anaconda3\envs\%ENV_NAME%\python.exe" (
    set "ENV_PYTHON=C:\ProgramData\anaconda3\envs\%ENV_NAME%\python.exe"
    goto :launch_gui
)
if exist "C:\ProgramData\miniconda3\envs\%ENV_NAME%\python.exe" (
    set "ENV_PYTHON=C:\ProgramData\miniconda3\envs\%ENV_NAME%\python.exe"
    goto :launch_gui
)
if exist "C:\anaconda3\envs\%ENV_NAME%\python.exe" (
    set "ENV_PYTHON=C:\anaconda3\envs\%ENV_NAME%\python.exe"
    goto :launch_gui
)
if exist "C:\miniconda3\envs\%ENV_NAME%\python.exe" (
    set "ENV_PYTHON=C:\miniconda3\envs\%ENV_NAME%\python.exe"
    goto :launch_gui
)
if exist "C:\miniforge3\envs\%ENV_NAME%\python.exe" (
    set "ENV_PYTHON=C:\miniforge3\envs\%ENV_NAME%\python.exe"
    goto :launch_gui
)

REM Check conda in PATH
where conda >nul 2>nul
if %errorlevel% equ 0 (
    set "CONDA_CMD=conda"
    goto :conda_ready
)

REM Check conda in standard installation locations
if exist "%USERPROFILE%\anaconda3\condabin\conda.bat" (
    set "CONDA_CMD=%USERPROFILE%\anaconda3\condabin\conda.bat"
    goto :conda_ready
)
if exist "%USERPROFILE%\miniconda3\condabin\conda.bat" (
    set "CONDA_CMD=%USERPROFILE%\miniconda3\condabin\conda.bat"
    goto :conda_ready
)
if exist "%USERPROFILE%\miniforge3\condabin\conda.bat" (
    set "CONDA_CMD=%USERPROFILE%\miniforge3\condabin\conda.bat"
    goto :conda_ready
)
if exist "%USERPROFILE%\mambaforge\condabin\conda.bat" (
    set "CONDA_CMD=%USERPROFILE%\mambaforge\condabin\conda.bat"
    goto :conda_ready
)
if exist "%LOCALAPPDATA%\anaconda3\condabin\conda.bat" (
    set "CONDA_CMD=%LOCALAPPDATA%\anaconda3\condabin\conda.bat"
    goto :conda_ready
)
if exist "%LOCALAPPDATA%\miniconda3\condabin\conda.bat" (
    set "CONDA_CMD=%LOCALAPPDATA%\miniconda3\condabin\conda.bat"
    goto :conda_ready
)
if exist "%LOCALAPPDATA%\miniforge3\condabin\conda.bat" (
    set "CONDA_CMD=%LOCALAPPDATA%\miniforge3\condabin\conda.bat"
    goto :conda_ready
)
if exist "%ProgramData%\anaconda3\condabin\conda.bat" (
    set "CONDA_CMD=%ProgramData%\anaconda3\condabin\conda.bat"
    goto :conda_ready
)
if exist "%ProgramData%\miniconda3\condabin\conda.bat" (
    set "CONDA_CMD=%ProgramData%\miniconda3\condabin\conda.bat"
    goto :conda_ready
)
if exist "C:\ProgramData\anaconda3\condabin\conda.bat" (
    set "CONDA_CMD=C:\ProgramData\anaconda3\condabin\conda.bat"
    goto :conda_ready
)
if exist "C:\ProgramData\miniconda3\condabin\conda.bat" (
    set "CONDA_CMD=C:\ProgramData\miniconda3\condabin\conda.bat"
    goto :conda_ready
)
if exist "C:\anaconda3\condabin\conda.bat" (
    set "CONDA_CMD=C:\anaconda3\condabin\conda.bat"
    goto :conda_ready
)
if exist "C:\miniconda3\condabin\conda.bat" (
    set "CONDA_CMD=C:\miniconda3\condabin\conda.bat"
    goto :conda_ready
)
if exist "C:\miniforge3\condabin\conda.bat" (
    set "CONDA_CMD=C:\miniforge3\condabin\conda.bat"
    goto :conda_ready
)

REM Fallback: Conda not found, check system Python in PATH
echo [INFO] Conda was not found in PATH or standard installation locations.
echo [INFO] Checking for system Python...
where python >nul 2>nul
if %errorlevel% equ 0 (
    echo [INFO] Found system Python in PATH.
    echo [INFO] Verifying dependencies from requirements.txt...
    python -m pip install -q -r "%~dp0requirements.txt"
    echo [INFO] Starting GUI using system Python...
    echo [INFO] Live terminal logging active:
    echo ---------------------------------------------------------
    python -u "%~dp0src\gui_app.py"
    if errorlevel 1 (
        echo.
        echo [ERROR] GUI exited with error code %errorlevel%.
        pause
    )
    exit /b %errorlevel%
)

echo.
echo ======================================================================
echo [ERROR] Neither Conda nor Python was found on this computer.
echo.
echo Please install Anaconda/Miniconda or Python 3.11+ to run this app:
echo   - Miniconda: https://docs.conda.io/en/latest/miniconda.html
echo   - Python:    https://www.python.org/downloads/
echo ======================================================================
echo.
pause
exit /b 1

:conda_ready
echo [INFO] Using Conda: "%CONDA_CMD%"

REM Verify whether dispenser_check environment exists; create if missing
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
    if errorlevel 1 (
        echo.
        echo [WARNING] conda env create failed. Attempting fallback creation...
        call "%CONDA_CMD%" create -y -n %ENV_NAME% python=3.11 tk pip
        call "%CONDA_CMD%" run -n %ENV_NAME% pip install -r "%~dp0requirements.txt"
    )
)

REM Detect Python path inside the environment
for /f "delims=" %%I in ('call "%CONDA_CMD%" run -n %ENV_NAME% python -c "import sys; print(sys.executable)" 2^>nul') do (
    set "ENV_PYTHON=%%I"
)

:launch_gui
if defined ENV_PYTHON if exist "%ENV_PYTHON%" (
    echo [INFO] Verifying Python packages from requirements.txt...
    "%ENV_PYTHON%" -c "import importlib.metadata as m, re, sys; reqs = [l.split('#',1)[0].strip() for l in open(sys.argv[1], encoding='utf-8') if l.split('#',1)[0].strip()]; [m.version(re.split(r'[<>=!~;\[]', r, maxsplit=1)[0].strip()) for r in reqs]; bad = [r for r in reqs if (g := re.search(r'>=\s*([0-9]+(?:\.[0-9]+)*)', r)) and tuple(int(x) for x in re.findall(r'\d+', m.version(re.split(r'[<>=!~;\[]', r, maxsplit=1)[0].strip()))[:len(g.group(1).split('.'))]) < tuple(int(x) for x in g.group(1).split('.'))]; sys.exit(1 if bad else 0)" "%~dp0requirements.txt" >nul 2>nul
    if errorlevel 1 (
        echo [INFO] Missing or outdated packages detected. Installing from requirements.txt...
        "%ENV_PYTHON%" -m pip install -r "%~dp0requirements.txt"
        if errorlevel 1 (
            echo [ERROR] Failed to install packages from requirements.txt.
            pause
            exit /b 1
        )
    )
    echo [INFO] Starting GUI using:
    echo        "%ENV_PYTHON%"
    echo [INFO] Live terminal logging active:
    echo ---------------------------------------------------------
    echo.
    "%ENV_PYTHON%" -u "%~dp0src\gui_app.py"
    if errorlevel 1 (
        echo.
        echo [ERROR] GUI exited with error code %errorlevel%.
        pause
    )
    exit /b %errorlevel%
)

echo [INFO] Verifying Python packages from requirements.txt via conda run...
call "%CONDA_CMD%" run -n %ENV_NAME% python -c "import importlib.metadata as m, re, sys; reqs = [l.split('#',1)[0].strip() for l in open(sys.argv[1], encoding='utf-8') if l.split('#',1)[0].strip()]; [m.version(re.split(r'[<>=!~;\[]', r, maxsplit=1)[0].strip()) for r in reqs]; bad = [r for r in reqs if (g := re.search(r'>=\s*([0-9]+(?:\.[0-9]+)*)', r)) and tuple(int(x) for x in re.findall(r'\d+', m.version(re.split(r'[<>=!~;\[]', r, maxsplit=1)[0].strip()))[:len(g.group(1).split('.'))]) < tuple(int(x) for x in g.group(1).split('.'))]; sys.exit(1 if bad else 0)" "%~dp0requirements.txt" >nul 2>nul
if errorlevel 1 (
    echo [INFO] Missing or outdated packages detected. Installing from requirements.txt...
    call "%CONDA_CMD%" run --no-capture-output -n %ENV_NAME% python -m pip install -r "%~dp0requirements.txt"
    if errorlevel 1 (
        echo [ERROR] Failed to install packages from requirements.txt.
        pause
        exit /b 1
    )
)
echo [INFO] Starting GUI via conda run...
echo [INFO] Live terminal logging active:
echo ---------------------------------------------------------
echo.
call "%CONDA_CMD%" run --no-capture-output -n %ENV_NAME% python -u "%~dp0src\gui_app.py"
if errorlevel 1 (
    echo.
    echo [ERROR] Failed to start GUI (exit code %errorlevel%).
    pause
    exit /b 1
)
exit /b 0
