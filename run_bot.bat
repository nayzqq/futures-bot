@echo off
setlocal
cd /d "%~dp0"

if not exist ".env" (
    copy ".env.example" ".env" >nul
    echo Created .env. Set TELEGRAM_BOT_TOKEN, save the file, then run this script again.
    notepad ".env"
    pause
    exit /b 1
)

if not exist "venv\Scripts\python.exe" (
    py -m venv venv
    if errorlevel 1 exit /b 1
)

venv\Scripts\python.exe -m pip install -r requirements.txt
if errorlevel 1 exit /b 1

venv\Scripts\python.exe -c "import config,sys; sys.exit(0 if config.TELEGRAM_BOT_TOKEN else 1)"
if errorlevel 1 (
    echo TELEGRAM_BOT_TOKEN is missing from .env.
    notepad ".env"
    pause
    exit /b 1
)

venv\Scripts\python.exe main.py
endlocal
