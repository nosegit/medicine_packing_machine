@echo off
setlocal
title Kamoer Stepper RS485 Controller
cd /d "%~dp0"

echo =========================================================
echo      Kamoer Stepper RS485 Controller - Launching
echo =========================================================
echo.

set "ENV_NAME=kamoer_stepper"
set "ENV_PYTHON="
set "CONDA_CMD="
set PYTHONUNBUFFERED=1

REM 1. Check active conda environment if it matches ENV_NAME
if defined CONDA_DEFAULT_ENV if /i "%CONDA_DEFAULT_ENV%"=="%ENV_NAME%" if defined CONDA_PREFIX if exist "%CONDA_PREFIX%\python.exe" (
    set "ENV_PYTHON=%CONDA_PREFIX%\python.exe"
    goto :launch_gui
)

REM 2. Check existing kamoer_stepper conda environment in standard locations
for %%D in (
    "%USERPROFILE%\anaconda3"
    "%USERPROFILE%\miniconda3"
    "%USERPROFILE%\miniforge3"
    "%USERPROFILE%\mambaforge"
    "%USERPROFILE%\.conda"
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
    if exist "%%~D\envs\%ENV_NAME%\python.exe" (
        set "ENV_PYTHON=%%~D\envs\%ENV_NAME%\python.exe"
        goto :launch_gui
    )
)

REM 3. Locate conda.bat / conda.exe in standard locations first, then PATH
for %%D in (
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
    if exist "%%~D\condabin\conda.bat" (
        set "CONDA_CMD=%%~D\condabin\conda.bat"
        goto :conda_ready
    )
    if exist "%%~D\Scripts\conda.exe" (
        set "CONDA_CMD=%%~D\Scripts\conda.exe"
        goto :conda_ready
    )
)

for /f "delims=" %%C in ('where conda.bat 2^>nul') do (
    set "CONDA_CMD=%%C"
    goto :conda_ready
)
for /f "delims=" %%C in ('where conda.exe 2^>nul') do (
    set "CONDA_CMD=%%C"
    goto :conda_ready
)

goto :fallback_python

:conda_ready
echo [INFO] Using Conda: "%CONDA_CMD%"
call "%CONDA_CMD%" env list | findstr /i /c:"%ENV_NAME%" >nul 2>nul
if %errorlevel% neq 0 (
    echo [INFO] Creating Conda environment "%ENV_NAME%" from environment.yml...
    echo [INFO] This initial setup may take a few minutes. Please wait...
    call "%CONDA_CMD%" env create -f "%~dp0environment.yml"
    if errorlevel 1 (
        echo [WARNING] conda env create failed. Attempting minimal create...
        call "%CONDA_CMD%" create -y -n %ENV_NAME% python=3.11 tk pip
        if errorlevel 1 (
            echo [WARNING] Conda env creation failed. Falling back to system Python...
            goto :fallback_python
        )
        call "%CONDA_CMD%" run -n %ENV_NAME% pip install -r "%~dp0requirements.txt"
    )
)

for /f "delims=" %%I in ('call "%CONDA_CMD%" run -n %ENV_NAME% python -c "import sys; print(sys.executable)" 2^>nul') do (
    if exist "%%I" set "ENV_PYTHON=%%I"
)
if defined ENV_PYTHON goto :launch_gui

echo [INFO] Starting GUI via conda run...
call "%CONDA_CMD%" run --no-capture-output -n %ENV_NAME% python -u "%~dp0gui_app.py"
if %errorlevel% equ 0 exit /b 0
echo [WARNING] conda run failed. Falling back to system Python...

:fallback_python
where python >nul 2>nul
if %errorlevel% equ 0 (
    echo [INFO] Using system Python in PATH...
    python -c "import serial, tkinter" >nul 2>nul
    if errorlevel 1 (
        echo [INFO] Installing requirements.txt...
        python -m pip install -r "%~dp0requirements.txt"
    )
    echo [INFO] Starting GUI: python -u "%~dp0gui_app.py"
    python -u "%~dp0gui_app.py"
    if errorlevel 1 (
        echo.
        echo [ERROR] GUI exited with error code %errorlevel%.
        pause
    )
    exit /b %errorlevel%
)

echo.
echo [ERROR] Neither Conda nor Python was found on this computer.
echo Please install Miniconda/Anaconda or Python 3.11+ and retry.
pause
exit /b 1

:launch_gui
"%ENV_PYTHON%" -c "import serial, tkinter" >nul 2>nul
if errorlevel 1 (
    echo [INFO] Installing missing packages from requirements.txt...
    "%ENV_PYTHON%" -m pip install -r "%~dp0requirements.txt"
)
echo [INFO] Starting GUI: "%ENV_PYTHON%" -u "%~dp0gui_app.py"
"%ENV_PYTHON%" -u "%~dp0gui_app.py"
if errorlevel 1 (
    echo.
    echo [ERROR] GUI exited with error code %errorlevel%.
    pause
)
exit /b %errorlevel%
