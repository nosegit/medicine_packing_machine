@echo off
title ESP32 Daisy-Chain Bus Tester
cd /d "%~dp0"

set "CONDA_PYTHON=C:\Users\nose\anaconda3\envs\dispenser_check\python.exe"

if exist "%CONDA_PYTHON%" (
    start "" "%CONDA_PYTHON%" "%~dp0gui_app.py"
) else (
    echo Conda environment python not found at:
    echo %CONDA_PYTHON%
    echo.
    echo Trying conda environment 'dispenser_check' via conda run...
    call conda run -n dispenser_check python "%~dp0gui_app.py"
    if errorlevel 1 (
        echo.
        echo [ERROR] Failed to start GUI.
        pause
    )
)
