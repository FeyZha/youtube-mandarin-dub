@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Set up the Windows environment first. See docs\INSTALL.md.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -X utf8 "experiments\dubbing-8gb\browser_profile.py"
if errorlevel 1 (
  pause
  exit /b 1
)
pause
