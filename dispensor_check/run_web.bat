@echo off
setlocal
title Dispenser Mobile Web Control Server
cd /d "%~dp0"

echo =========================================================
echo   Dispenser Mobile Web Control Server - Launching
echo =========================================================
echo.

set "ENV_NAME=dispenser_check"
set "ENV_PYTHON="
set "CONDA_CMD="
set PYTHONUNBUFFERED=1

if defined CONDA_PREFIX if exist "%CONDA_PREFIX%\python.exe" (
    set "ENV_PYTHON=%CONDA_PREFIX%\python.exe"
    goto :launch_web
)

for %%P in (
    "%USERPROFILE%\anaconda3\envs\%ENV_NAME%\python.exe"
    "%USERPROFILE%\miniconda3\envs\%ENV_NAME%\python.exe"
    "%USERPROFILE%\miniforge3\envs\%ENV_NAME%\python.exe"
    "%USERPROFILE%\mambaforge\envs\%ENV_NAME%\python.exe"
    "%USERPROFILE%\.conda\envs\%ENV_NAME%\python.exe"
    "%LOCALAPPDATA%\anaconda3\envs\%ENV_NAME%\python.exe"
    "%LOCALAPPDATA%\miniconda3\envs\%ENV_NAME%\python.exe"
    "%LOCALAPPDATA%\miniforge3\envs\%ENV_NAME%\python.exe"
    "%ProgramData%\anaconda3\envs\%ENV_NAME%\python.exe"
    "%ProgramData%\miniconda3\envs\%ENV_NAME%\python.exe"
    "C:\ProgramData\anaconda3\envs\%ENV_NAME%\python.exe"
    "C:\ProgramData\miniconda3\envs\%ENV_NAME%\python.exe"
    "C:\anaconda3\envs\%ENV_NAME%\python.exe"
    "C:\miniconda3\envs\%ENV_NAME%\python.exe"
    "C:\miniforge3\envs\%ENV_NAME%\python.exe"
) do (
    if not defined ENV_PYTHON if exist "%%~P" set "ENV_PYTHON=%%~P"
)

if defined ENV_PYTHON goto :launch_web

where conda >nul 2>nul
if %errorlevel% equ 0 (
    set "CONDA_CMD=conda"
    goto :launch_conda
)

where python >nul 2>nul
if %errorlevel% equ 0 (
    echo [INFO] Starting Web Server using system Python...
    python -u "%~dp0src\web_server.py" %*
    if errorlevel 1 pause
    exit /b %errorlevel%
)

echo [ERROR] Neither Conda nor Python was found on this system.
pause
exit /b 1

:launch_conda
call "%CONDA_CMD%" run --no-capture-output -n %ENV_NAME% python -u "%~dp0src\web_server.py" %*
if errorlevel 1 pause
exit /b %errorlevel%

:launch_web
echo [INFO] Starting Web Server using "%ENV_PYTHON%"
"%ENV_PYTHON%" -u "%~dp0src\web_server.py" %*
if errorlevel 1 pause
exit /b %errorlevel%
