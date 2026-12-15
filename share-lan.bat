@echo off
rem Share this screen with a friend on the same Wi-Fi.
rem Extra options pass through, e.g.:  share-lan.bat --view-only   or   share-lan.bat --fps 60
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Virtual environment not found. Run first:
  echo   python -m venv .venv
  echo   .venv\Scripts\pip install -r requirements.txt
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -m screenlink share %*
pause
