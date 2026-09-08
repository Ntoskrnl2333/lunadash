@echo off
REM lunadash - Windows launcher
REM Creates .venv on first run, installs requirements, then starts the panel.
setlocal
cd /d "%~dp0.."

set "PY=python"
where py >nul 2>nul && set "PY=py -3"

if not exist ".venv\Scripts\python.exe" (
    echo [lunadash] creating virtualenv ...
    %PY% -m venv .venv
    if errorlevel 1 goto :err
    echo [lunadash] installing requirements ...
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt --quiet
    if errorlevel 1 goto :err
)

echo [lunadash] downloading frontend vendor assets (first run / offline refresh) ...
".venv\Scripts\python.exe" scripts\download_vendor.py

echo [lunadash] starting on http://127.0.0.1:8818
".venv\Scripts\python.exe" -m uvicorn app.main:app --host 127.0.0.1 --port 8818
goto :eof

:err
echo [lunadash] failed to bootstrap. Ensure Python 3.11+ is installed.
exit /b 1
