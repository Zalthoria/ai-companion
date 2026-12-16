@echo off
rem Starts the companion server. Asks for your passphrase in this window
rem (or press Enter and unlock from the web page instead).
cd /d "%~dp0"
if not exist .venv (
  echo Creating virtual environment...
  py -3 -m venv .venv || goto :err
  .venv\Scripts\python -m pip install --upgrade pip
  .venv\Scripts\python -m pip install -r requirements.txt || goto :err
)
.venv\Scripts\python -m app
pause
exit /b
:err
echo Setup failed. Is Python 3.11+ installed (python.org, tick "Add to PATH")?
pause
