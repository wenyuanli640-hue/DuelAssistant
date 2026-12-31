@echo off
setlocal
cd /d "%~dp0app"
set "YGO_TOOL_HOME=%CD%"
set "PYTHONUTF8=1"
set "PYTHONDONTWRITEBYTECODE=1"
py -3.13 duel_launcher.py
if errorlevel 1 pause
