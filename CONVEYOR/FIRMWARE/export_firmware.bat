@echo off
setlocal EnableExtensions
title Medicine Packing Machine - Export Conveyor + Dispenser Firmware

cd /d "%~dp0"

set "ENV_NAME=station_test_4_conveyor_dispenser"
set "BUILD_DIR=.pio\build\%ENV_NAME%"
set "HEX_SRC=%BUILD_DIR%\firmware.hex"
set "RELEASE_DIR=firmware_release"
set "HEX_DST=%RELEASE_DIR%\station_test_4_conveyor_dispenser.hex"

echo =========================================================
echo   Building and exporting: %ENV_NAME%
echo =========================================================
echo.

set "PIO_CMD="
where pio >nul 2>nul
if not errorlevel 1 set "PIO_CMD=pio"

if not defined PIO_CMD if exist "%USERPROFILE%\.platformio\penv\Scripts\pio.exe" (
    set "PIO_CMD=%USERPROFILE%\.platformio\penv\Scripts\pio.exe"
)

if not defined PIO_CMD (
    echo ERROR: PlatformIO CLI ^(pio^) was not found.
    echo Install PlatformIO Core or add pio.exe to PATH, then run this script again.
    exit /b 1
)

echo Using PlatformIO: %PIO_CMD%
echo.
"%PIO_CMD%" run -e %ENV_NAME%
if errorlevel 1 (
    echo.
    echo ERROR: Firmware build failed. HEX file was not copied.
    exit /b 1
)

if not exist "%HEX_SRC%" (
    echo.
    echo ERROR: Build finished but "%HEX_SRC%" was not found.
    exit /b 1
)

if not exist "%RELEASE_DIR%" mkdir "%RELEASE_DIR%"
copy /Y "%HEX_SRC%" "%HEX_DST%" >nul
if errorlevel 1 (
    echo.
    echo ERROR: Failed to copy "%HEX_SRC%" to "%HEX_DST%".
    exit /b 1
)

echo.
echo =========================================================
echo   HEX exported successfully:
echo   %CD%\%HEX_DST%
echo =========================================================
for %%F in ("%HEX_DST%") do echo   Size: %%~zF bytes   Modified: %%~tF
exit /b 0
