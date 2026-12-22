@echo off
chcp 65001 >nul
title 豆梓的学习通打卡项目 
cd /d "%~dp0"

set "VENV_PY=%~dp0venv\Scripts\python.exe"

if exist "%VENV_PY%" goto checklib

echo [INFO] No venv found, looking for Python...
set "BASEPY="
py -3.13 -c "import sys" >nul 2>&1 && set "BASEPY=py -3.13"
if not defined BASEPY py -3 -c "import sys" >nul 2>&1 && set "BASEPY=py -3"
if not defined BASEPY py -c "import sys" >nul 2>&1 && set "BASEPY=py"
if not defined BASEPY goto nopython

echo [INFO] Creating virtual environment...
%BASEPY% -m venv venv
if not exist "%VENV_PY%" goto venvfail

:checklib
echo [INFO] Checking dependencies...
if exist "requirements.txt" (
    "%VENV_PY%" -c "import requests, filetype, schedule, websocket" 2>nul || "%VENV_PY%" -m pip install -r requirements.txt
) else (
    "%VENV_PY%" -c "import requests" 2>nul || "%VENV_PY%" -m pip install requests
    "%VENV_PY%" -c "import filetype" 2>nul || "%VENV_PY%" -m pip install filetype
    "%VENV_PY%" -c "import schedule" 2>nul || "%VENV_PY%" -m pip install schedule
    "%VENV_PY%" -c "import websocket" 2>nul || "%VENV_PY%" -m pip install websocket-client
)

cls
echo ================================
echo   豆梓的学习通打卡项目 
echo   author: 豆梓   original: 十号 
echo ================================
echo.
echo [INFO] Environment ready.
echo.

"%VENV_PY%" "run.py"
set "EXITCODE=%errorlevel%"

if not "%EXITCODE%"=="0" (
    echo.
    echo [ERROR] Script exited with code %EXITCODE%
)

echo.
pause
exit /b 0

:nopython
echo [ERROR] Python not found. Please install Python 3.12 or newer.
echo Download: https://www.python.org/downloads/
pause
exit /b 1

:venvfail
echo [ERROR] Failed to create virtual environment.
pause
exit /b 1