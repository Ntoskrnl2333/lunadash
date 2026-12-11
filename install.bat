@echo off
setlocal
cd /d "%~dp0"
set "PY=python"
where py >nul 2>nul && set "PY=py -3"
where python >nul 2>nul || where py >nul 2>nul || (
    echo [x] Python 3.11+ not found in PATH.
    pause
    exit /b 1
)
%PY% install.py %*
set "RC=%ERRORLEVEL%"
if "%~1"=="" pause
exit /b %RC%
