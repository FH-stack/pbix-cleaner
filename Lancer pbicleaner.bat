@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Premiere installation de pbicleaner...
  py -m venv .venv 2>nul || python -m venv .venv
  ".venv\Scripts\python.exe" -m pip install -e . --quiet
)
".venv\Scripts\python.exe" -m pbicleaner ui
pause
