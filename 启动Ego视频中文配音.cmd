@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
"%~dp0.venv\Scripts\python.exe" -X utf8 "%~dp0scripts\youtube_player\ego_native.py" --register
if errorlevel 1 goto failed
"%~dp0.venv\Scripts\python.exe" -X utf8 -u "%~dp0scripts\youtube_player\ego_companion.py" %*
if not errorlevel 1 exit /b 0
:failed
if errorlevel 1 pause
