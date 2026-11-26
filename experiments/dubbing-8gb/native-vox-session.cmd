@echo off
setlocal
"%~dp0..\..\.venv\Scripts\python.exe" -X utf8 -u "%~dp0native.py" --resume
