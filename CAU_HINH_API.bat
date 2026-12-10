@echo off
setlocal
cd /d "%~dp0"
".venv\Scripts\python.exe" -m dem_bot.setup_api
pause
