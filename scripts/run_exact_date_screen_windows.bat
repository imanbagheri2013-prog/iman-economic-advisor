@echo off
chcp 65001 >nul
cd /d "%~dp0.."
python --version
if errorlevel 1 (
  echo Python 3.11+ is required. Install it from https://www.python.org/downloads/
  pause
  exit /b 1
)
python -m pip install --upgrade "tehran-stocks>=3.0.2,<4"
if errorlevel 1 (
  echo Package installation failed.
  pause
  exit /b 1
)
python scripts\screen_exact_date_return.py
pause
