@echo off
setlocal
cd /d "%~dp0" || exit /b 1
set "PYTHONUTF8=1"
where python.exe >nul 2>&1
if errorlevel 1 (
    py -3 server.py --open
) else (
    python.exe server.py --open
)
if errorlevel 1 pause
